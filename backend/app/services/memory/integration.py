"""Fail-open glue between the request/graph layers and canonical memory.

The graph nodes and the direct ``/messages`` routes already had their own copies
of "recall mem0, mirror facts, write memories". Episodic, procedural and working
memory were never persisted because that logic lived inline and only knew about
semantic facts. This module is the single seam those callers use so every tier
is written the same way:

* writes are best-effort and never raise into a chat turn;
* recall returns an already-rendered, bounded, untrusted-data block;
* a disabled memory layer costs one boolean check, not a DB connection.

Semantic recall deliberately stays on mem0 for prompts. Canonical semantic rows
mirror the same facts for durability, export and the settings API, but injecting
both copies would duplicate context. If mem0 returns nothing the caller may ask
for the canonical semantic slot as a fallback.
"""
from __future__ import annotations

from typing import Any, Iterable
from uuid import UUID

import structlog
from backend.app.core.config import settings
from backend.app.services.memory.canonical import CanonicalMemoryService
from backend.app.services.memory.contracts import MemoryKind, MemoryProvenance
from backend.app.services.observability.fallbacks import count_fallback
from backend.app.services.observability.tracing import trace_span

logger = structlog.get_logger(__name__)

#: Tiers that have no other delivery path, so they are always recalled.
CANONICAL_PROMPT_KINDS: tuple[MemoryKind, ...] = ("episodic", "procedural", "working")


def layer_enabled() -> bool:
    """True when the canonical memory layer should run for this process."""
    return bool(getattr(settings, "MEMORY_LAYER_ENABLED", True))


def as_uuid(value: Any) -> UUID | None:
    """Coerce graph-state ids (often strings) without raising on bad input."""
    if isinstance(value, UUID):
        return value
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _service(session: Any | None = None) -> CanonicalMemoryService:
    return CanonicalMemoryService(session=session)


async def recall_block(
    user_id: Any,
    query: str,
    *,
    conversation_id: Any = None,
    include_semantic: bool = False,
    session: Any | None = None,
) -> str:
    """Return a bounded untrusted-memory block for prompt injection.

    ``include_semantic`` is off by default because mem0 already supplies the
    semantic slot. Callers pass ``True`` when mem0 produced no block, so a mem0
    outage still personalises from the durable mirror instead of losing all
    context.
    """
    if not layer_enabled() or not query:
        return ""
    user_uuid = as_uuid(user_id)
    if user_uuid is None:
        return ""
    if include_semantic:
        kinds: tuple[MemoryKind, ...] = ("semantic", "episodic", "procedural", "working")
    else:
        kinds = CANONICAL_PROMPT_KINDS
    try:
        async with trace_span(
            "canonical_memory_recall",
            {"user_id": str(user_uuid), "kinds": ",".join(kinds)},
        ):
            slots = await _service(session).build_prompt_slots(
                user_uuid,
                query,
                conversation_id=as_uuid(conversation_id),
                kinds=kinds,
            )
        return slots.get("block", "")
    except Exception as exc:
        logger.warning("canonical_memory_recall_failed", error=str(exc))
        count_fallback("canonical_memory_recall")
        return ""


def merge_blocks(*blocks: str | None) -> str:
    """Join non-empty prompt blocks with the same spacing the compiler uses.

    A single block is returned untouched: callers (and their tests) already
    depend on the exact bytes mem0 produced, and stripping it here would
    change the cache variant digest for an answer that gained no new context.
    """
    present = [block for block in blocks if block and block.strip()]
    if not present:
        return ""
    if len(present) == 1:
        return present[0]
    return "\n\n".join(present)


async def write_items_from_facts(
    user_id: Any,
    facts: Iterable[dict[str, Any]],
    *,
    conversation_id: Any = None,
    session: Any | None = None,
    source: str = "mem0",
) -> int:
    """Mirror extracted semantic facts into the canonical table.

    mem0 remains the extraction/dedupe owner; this call exists so the canonical
    tier is the system of record for new writes and survives a mem0 outage.
    """
    if not layer_enabled():
        return 0
    user_uuid = as_uuid(user_id)
    if user_uuid is None:
        return 0
    conv_uuid = as_uuid(conversation_id)
    written = 0
    service = _service(session)
    async with trace_span(
        "canonical_memory_write",
        {"user_id": str(user_uuid), "kind": "semantic"},
    ):
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            content = str(fact.get("memory") or fact.get("text") or "").strip()
            if not content:
                continue
            provenance = MemoryProvenance(
                source=source,
                conversation_id=conv_uuid,
                metadata={"mem0_id": fact.get("id")},
            )
            record = await service.write_item(
                user_uuid,
                content=content,
                category=str(fact.get("category") or "fact"),
                provenance=provenance,
                mem0_id=fact.get("id"),
            )
            if record is not None:
                written += 1
    if written:
        logger.info("canonical_semantic_facts_written", count=written, source=source)
    return written


async def write_episode(
    user_id: Any,
    summary: str,
    *,
    conversation_id: Any = None,
    source_message_ids: Iterable[Any] = (),
    carried_state: dict[str, Any] | None = None,
    trace_id: str | None = None,
    model: str | None = None,
    session: Any | None = None,
) -> bool:
    """Persist one compaction summary as a durable episodic memory."""
    if not layer_enabled() or not summary.strip():
        return False
    user_uuid = as_uuid(user_id)
    if user_uuid is None:
        return False
    message_ids = tuple(m for m in (as_uuid(mid) for mid in source_message_ids) if m)
    provenance = MemoryProvenance(
        source="compaction",
        conversation_id=as_uuid(conversation_id),
        message_ids=message_ids,
        trace_id=trace_id,
        model=model,
    )
    try:
        async with trace_span(
            "canonical_memory_write",
            {"user_id": str(user_uuid), "kind": "episodic"},
        ):
            record = await _service(session).write_episode(
                user_uuid,
                summary=summary,
                conversation_id=as_uuid(conversation_id),
                carried_state=carried_state or {},
                source_message_ids=message_ids,
                provenance=provenance,
            )
        return record is not None
    except Exception as exc:
        logger.warning("canonical_episode_write_failed", error=str(exc))
        count_fallback("canonical_episode_write")
        return False


async def write_working_set(
    user_id: Any,
    *,
    conversation_id: Any,
    snapshot: dict[str, Any],
    goal: str | None = None,
    open_questions: list[str] | None = None,
    artifacts: list[str] | None = None,
    trace_id: str | None = None,
    model: str | None = None,
    session: Any | None = None,
) -> bool:
    """Persist the compiled working state for this conversation turn."""
    if not layer_enabled():
        return False
    user_uuid = as_uuid(user_id)
    conv_uuid = as_uuid(conversation_id)
    if user_uuid is None or conv_uuid is None:
        return False
    provenance = MemoryProvenance(
        source="turn",
        conversation_id=conv_uuid,
        trace_id=trace_id,
        model=model,
    )
    try:
        async with trace_span(
            "canonical_memory_write",
            {"user_id": str(user_uuid), "kind": "working"},
        ):
            record = await _service(session).write_working_set(
                user_uuid,
                conversation_id=conv_uuid,
                snapshot=snapshot,
                goal=goal,
                open_questions=open_questions or [],
                artifacts=artifacts or [],
                provenance=provenance,
            )
        return record is not None
    except Exception as exc:
        logger.warning("canonical_working_write_failed", error=str(exc))
        count_fallback("canonical_working_write")
        return False


async def learn_procedure_from_tools(
    user_id: Any,
    *,
    conversation_id: Any,
    task_type: str | None,
    user_text: str | None,
    tool_results: Iterable[dict[str, Any]],
    trace_id: str | None = None,
    session: Any | None = None,
) -> bool:
    """Learn or update a multi-tool workflow from this turn's tool results.

    A single tool call is not a procedure; it is the ordinary case and would
    flood the table with noise. Two or more distinct tools in one turn is the
    signal that a reusable workflow existed. Successes write/refresh the recipe
    and bump its success counter; failures only update an existing recipe so a
    bad run cannot invent procedural memory.
    """
    if not layer_enabled():
        return False
    user_uuid = as_uuid(user_id)
    if user_uuid is None:
        return False
    results = [r for r in tool_results if isinstance(r, dict)]
    names = [str(r.get("tool_name") or "").strip() for r in results]
    distinct = list(dict.fromkeys(name for name in names if name))
    if len(distinct) < 2:
        return False
    conv_uuid = as_uuid(conversation_id)
    success = bool(results) and all(
        str(r.get("status") or "success") not in {"error", "denied", "requires_approval"}
        for r in results
    )
    name = _procedure_name(task_type or "general", distinct)
    provenance = MemoryProvenance(
        source="tool",
        conversation_id=conv_uuid,
        trace_id=trace_id,
        metadata={"task_type": task_type or "general"},
    )
    try:
        async with trace_span(
            "canonical_memory_write",
            {"user_id": str(user_uuid), "kind": "procedural"},
        ):
            service = _service(session)
            if success:
                record = await service.write_procedure(
                    user_uuid,
                    name=name,
                    trigger=(user_text or "")[:2000],
                    steps=[f"{index + 1}. {tool}" for index, tool in enumerate(distinct)],
                    provenance=provenance,
                )
                if record is None:
                    return False
            return await service.record_procedure_outcome(
                user_uuid, name=name, success=success
            )
    except Exception as exc:
        logger.warning("canonical_procedure_write_failed", error=str(exc))
        count_fallback("canonical_procedure_write")
        return False


def _procedure_name(task_type: str, tools: list[str]) -> str:
    import re

    raw = f"{task_type}-{'-'.join(tools)}"
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return slug[:80] or "tool-workflow"
