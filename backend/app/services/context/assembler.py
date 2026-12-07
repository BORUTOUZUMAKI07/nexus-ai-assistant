"""Deterministic context assembler.

Builds a fixed-layout prompt context from heterogeneous sources (system, memory,
RAG, history, web/tool evidence). The goal is to make prompt composition
auditable: every included/excluded item carries status/source metadata and the
assembler records a bounded trace.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.app.infrastructure.ai.litellm_client import ai_client

SECTION_ORDER = [
    "system",
    "user_request",
    "current_facts",
    "recent_conversation",
    "historical_evidence",
    "tool_results",
]

STATUS_PRIORITY = {
    "current": 400,
    "quoted": 300,
    "historical": 200,
    "unverified": 100,
    "superseded": 0,
}

SOURCE_TRUST = {
    "user_correction": 100,
    "user": 95,
    "tool_result": 80,
    "rag": 75,
    "web_search": 70,
    "memory": 60,
    "canonical_memory": 60,
    "summary": 40,
    "assistant": 30,
    "unknown": 10,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _norm_text(text: str) -> str:
    return " ".join((text or "").split()).strip()


def _content_hash(text: str) -> str:
    return hashlib.sha256(_norm_text(text).lower().encode("utf-8")).hexdigest()


def _estimate_tokens(text: str, model: str) -> int:
    try:
        return int(ai_client.count_tokens(text or "", model))
    except Exception:
        return max(1, len(text or "") // 4)


@dataclass
class ContextItem:
    section: str
    source: str
    content: str
    status: str = "current"  # current|historical|unverified|quoted|superseded
    trust: int | None = None
    created_at: str | None = None
    item_id: str | None = None
    conflict_key: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    token_estimate: int = 0

    def normalized(self, model: str) -> "ContextItem":
        content = (self.content or "").strip()
        trust = self.trust if self.trust is not None else SOURCE_TRUST.get(self.source, SOURCE_TRUST["unknown"])
        token_estimate = self.token_estimate or _estimate_tokens(content, model)
        item_id = self.item_id or _content_hash(f"{self.section}|{self.source}|{content}")[:16]
        return ContextItem(
            section=self.section,
            source=self.source,
            content=content,
            status=self.status,
            trust=trust,
            created_at=self.created_at,
            item_id=item_id,
            conflict_key=self.conflict_key,
            metadata=dict(self.metadata),
            token_estimate=token_estimate,
        )


@dataclass
class AssembledContext:
    messages: list[dict[str, Any]]
    sections: dict[str, list[dict[str, Any]]]
    trace: dict[str, Any]
    prompt_snapshot: dict[str, Any]


class ContextAssembler:
    def __init__(self, *, model: str, max_tokens: int, reserve_tokens: int = 1024):
        self.model = model
        self.max_tokens = max(512, int(max_tokens))
        self.reserve_tokens = max(0, int(reserve_tokens))
        self.budget = max(256, self.max_tokens - self.reserve_tokens)

    def assemble(
        self,
        items: Iterable[ContextItem],
        *,
        system_prompt: str = "",
        user_request: str = "",
    ) -> AssembledContext:
        normalized = [i.normalized(self.model) for i in items if (i.content or "").strip()]
        selected: list[ContextItem] = []
        dropped: list[dict[str, Any]] = []
        seen_hashes: set[str] = set()
        conflicts: list[dict[str, Any]] = []

        # Group by conflict key; choose winner by status/trust/recency.
        by_key: dict[str, list[ContextItem]] = {}
        no_key: list[ContextItem] = []
        for item in normalized:
            if item.status == "superseded":
                dropped.append(self._drop(item, "superseded"))
                continue
            if item.conflict_key:
                by_key.setdefault(item.conflict_key, []).append(item)
            else:
                no_key.append(item)

        resolved: list[ContextItem] = []
        for key, group in by_key.items():
            ranked = sorted(group, key=self._rank_key, reverse=True)
            winner = ranked[0]
            resolved.append(winner)
            for loser in ranked[1:]:
                # Keep loser as labeled historical evidence when it differs.
                if _norm_text(loser.content).lower() == _norm_text(winner.content).lower():
                    dropped.append(self._drop(loser, "duplicate_conflict"))
                else:
                    loser.status = "historical" if loser.status == "current" else loser.status
                    loser.metadata = {**loser.metadata, "conflict_key": key, "superseded_by": winner.item_id}
                    resolved.append(loser)
                    conflicts.append(
                        {
                            "conflict_key": key,
                            "winner_id": winner.item_id,
                            "demoted_id": loser.item_id,
                            "winner_source": winner.source,
                            "demoted_source": loser.source,
                        }
                    )

        resolved.extend(no_key)

        # Dedupe exact/normalized content globally.
        deduped: list[ContextItem] = []
        for item in sorted(resolved, key=self._section_then_rank):
            chash = _content_hash(item.content)
            if chash in seen_hashes:
                dropped.append(self._drop(item, "duplicate"))
                continue
            seen_hashes.add(chash)
            deduped.append(item)

        # Budget. System/user are mandatory; others by section order then rank.
        used = 0
        mandatory: list[ContextItem] = []
        optional: list[ContextItem] = []
        for item in deduped:
            if item.section in {"system", "user_request"}:
                mandatory.append(item)
            else:
                optional.append(item)

        for item in mandatory:
            used += item.token_estimate
            selected.append(item)

        for section in SECTION_ORDER:
            section_items = [i for i in optional if i.section == section]
            for item in sorted(section_items, key=self._rank_key, reverse=True):
                if used + item.token_estimate > self.budget:
                    dropped.append(self._drop(item, "token_budget"))
                    continue
                used += item.token_estimate
                selected.append(item)

        sections: dict[str, list[dict[str, Any]]] = {s: [] for s in SECTION_ORDER}
        for item in selected:
            sections.setdefault(item.section, []).append(self._item_dict(item))

        messages = self._build_messages(sections, system_prompt=system_prompt, user_request=user_request)
        trace = {
            "created_at": _utc_now_iso(),
            "model": self.model,
            "budget_tokens": self.budget,
            "used_tokens": used,
            "selected_count": len(selected),
            "dropped_count": len(dropped),
            "conflicts": conflicts[:50],
            "sections": {k: len(v) for k, v in sections.items() if v},
            "selected": [self._trace_item(i) for i in selected[:120]],
            "dropped": dropped[:120],
        }
        prompt_snapshot = {
            "model": self.model,
            "message_count": len(messages),
            "total_chars": sum(len(str(m.get("content") or "")) for m in messages),
            "truncated": any(d.get("reason") == "token_budget" for d in dropped),
            "system_chars": len(system_prompt or ""),
            "system_sha256": hashlib.sha256((system_prompt or "").encode("utf-8")).hexdigest(),
            "messages": messages[-20:],
            "assembly_trace": trace,
        }
        return AssembledContext(messages=messages, sections=sections, trace=trace, prompt_snapshot=prompt_snapshot)

    def _build_messages(
        self, sections: dict[str, list[dict[str, Any]]], *, system_prompt: str, user_request: str
    ) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = []
        system_parts = [system_prompt.strip()] if system_prompt.strip() else []
        # Items sectioned as "system" are also part of the system message.
        # Omitting them here silently dropped a compiled system prompt for any
        # caller that handed the assembler the full message list instead of
        # passing it via `system_prompt`.
        for item in sections.get("system", []):
            content = str(item.get("content") or "")
            if content.strip():
                system_parts.append(content)
        for section in ["current_facts", "historical_evidence", "tool_results"]:
            rendered = self._render_section(section, sections.get(section, []))
            if rendered:
                system_parts.append(rendered)
        if system_parts:
            msgs.append({"role": "system", "content": "\n\n".join(system_parts)})

        for msg in sections.get("recent_conversation", []):
            role = msg.get("metadata", {}).get("role", "user")
            content = msg.get("content", "")
            if content:
                msgs.append({"role": role, "content": content})

        if user_request.strip():
            msgs.append({"role": "user", "content": user_request.strip()})
        return msgs

    def _render_section(self, section: str, items: list[dict[str, Any]]) -> str:
        if not items:
            return ""
        labels = {
            "current_facts": "Current verified facts",
            "historical_evidence": "Historical/quoted evidence (may be outdated)",
            "tool_results": "Tool/reference results",
        }
        lines = [f"## {labels.get(section, section)}"]
        for item in items:
            meta = item.get("metadata", {})
            label = item.get("source", "source")
            status = item.get("status", "current")
            ref = meta.get("ref") or item.get("item_id")
            created = item.get("created_at") or ""
            prefix = f"- [{status}] ({label}"
            if ref:
                prefix += f", ref={ref}"
            if created:
                prefix += f", at={created}"
            prefix += ") "
            content = item.get("content", "")
            if status == "historical" and meta.get("superseded_by"):
                prefix += f"[superseded_by={meta['superseded_by']}] "
            lines.append(prefix + content)
        return "\n".join(lines)

    def _rank_key(self, item: ContextItem) -> tuple[int, int, str]:
        status_score = STATUS_PRIORITY.get(item.status, 0)
        trust = int(item.trust or 0)
        created = item.created_at or ""
        return (status_score, trust, created)

    def _section_then_rank(self, item: ContextItem) -> tuple[int, int, int, str]:
        sec_idx = SECTION_ORDER.index(item.section) if item.section in SECTION_ORDER else len(SECTION_ORDER)
        status_score, trust, created = self._rank_key(item)
        # lower sec_idx first, then higher rank first
        return (sec_idx, -status_score, -trust, created)

    def _item_dict(self, item: ContextItem) -> dict[str, Any]:
        return {
            "item_id": item.item_id,
            "section": item.section,
            "source": item.source,
            "status": item.status,
            "trust": item.trust,
            "created_at": item.created_at,
            "token_estimate": item.token_estimate,
            "content": item.content,
            "metadata": item.metadata,
        }

    def _trace_item(self, item: ContextItem) -> dict[str, Any]:
        return {
            "item_id": item.item_id,
            "section": item.section,
            "source": item.source,
            "status": item.status,
            "trust": item.trust,
            "tokens": item.token_estimate,
            "conflict_key": item.conflict_key,
        }

    def _drop(self, item: ContextItem, reason: str) -> dict[str, Any]:
        return {
            "item_id": item.item_id,
            "section": item.section,
            "source": item.source,
            "status": item.status,
            "reason": reason,
            "tokens": item.token_estimate,
            "conflict_key": item.conflict_key,
        }
