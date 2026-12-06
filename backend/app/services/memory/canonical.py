"""Canonical memory service: the one write/read path for every tier.

The old system had four rails that did not meet: mem0, ``user_memories``,
transient compaction summaries, and tool output that was never learned from.
This service makes them one data product. Each write carries provenance and an
idempotency key, commits an outbox/audit row beside the canonical row, and each
read is tenant-scoped and rendered inside an explicit untrusted-data boundary.

All public methods are fail-open except explicit user-facing deletes/archive,
where the caller needs a truthful boolean. A memory outage must never take down
a chat turn.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import structlog
from backend.app.domain.memory.models import (
    MemoryAuditLog,
    MemoryEpisode,
    MemoryItem,
    MemoryProcedure,
    MemoryWorkingSet,
    MemoryWriteOutbox,
)
from backend.app.domain.memory.repository import MemoryRepository
from backend.app.services.memory.contracts import (
    EPISODIC_SLOT_MAX_CHARS,
    PROCEDURAL_SLOT_MAX_CHARS,
    SEMANTIC_SLOT_MAX_CHARS,
    TOTAL_MEMORY_SLOT_MAX_CHARS,
    WORKING_SLOT_MAX_CHARS,
    MemoryKind,
    MemoryProvenance,
    MemoryRecord,
    MemoryStatus,
    render_memory_slot,
    sanitize_memory_text,
)
from backend.app.services.memory.policy import (
    CONFIDENCE_FLOOR,
    INITIAL_CONFIDENCE,
    build_idempotency_key,
    episode_expires_at,
    naive_utc_now,
    procedure_expires_at,
    reinforce_confidence,
    working_expires_at,
)
from backend.app.services.observability.metrics import metrics_collector
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

logger = structlog.get_logger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "to",
        "of",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "in",
        "on",
        "for",
        "with",
        "my",
        "me",
        "i",
        "you",
        "it",
        "this",
        "that",
        "what",
        "how",
    }
)


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(str(text).lower()) if len(t) > 2 and t not in _STOPWORDS}


def _relevance(query: str, text: str, confidence: float) -> float:
    q = _tokens(query)
    t = _tokens(text)
    if not q or not t:
        return confidence * 0.1
    overlap = len(q & t) / max(1, len(q))
    return overlap * 0.75 + max(0.0, min(1.0, confidence)) * 0.25


def _as_record_item(item: MemoryItem) -> MemoryRecord:
    return MemoryRecord(
        kind="semantic",
        id=item.id,
        user_id=item.user_id,
        content=item.content,
        provenance=MemoryProvenance.from_json(item.provenance),
        confidence=item.confidence,
        importance=item.importance,
        status=cast(MemoryStatus, item.status),
        version=item.version,
        expires_at=item.expires_at,
        created_at=item.created_at,
        metadata={"category": item.category, "scope": item.scope},
    )


def _as_record_episode(episode: MemoryEpisode) -> MemoryRecord:
    return MemoryRecord(
        kind="episodic",
        id=episode.id,
        user_id=episode.user_id,
        content=episode.summary,
        provenance=MemoryProvenance.from_json(episode.provenance),
        confidence=episode.confidence,
        importance=episode.importance,
        status=cast(MemoryStatus, episode.status),
        version=episode.version,
        expires_at=episode.expires_at,
        created_at=episode.created_at,
        metadata={"carried_state": episode.carried_state or {}},
    )


def _as_record_procedure(procedure: MemoryProcedure) -> MemoryRecord:
    return MemoryRecord(
        kind="procedural",
        id=procedure.id,
        user_id=procedure.user_id,
        content=procedure.trigger or procedure.name,
        provenance=MemoryProvenance.from_json(procedure.provenance),
        confidence=procedure.confidence,
        importance=procedure.importance,
        status=cast(MemoryStatus, procedure.status),
        version=procedure.version,
        expires_at=procedure.expires_at,
        created_at=procedure.created_at,
        metadata={
            "name": procedure.name,
            "steps": procedure.steps or [],
            "success_count": procedure.success_count,
            "failure_count": procedure.failure_count,
        },
    )


def _as_record_working(working: MemoryWorkingSet) -> MemoryRecord:
    return MemoryRecord(
        kind="working",
        id=working.id,
        user_id=working.user_id,
        content=working.goal or "Current working state",
        provenance=MemoryProvenance.from_json(working.provenance),
        confidence=0.9,
        importance=0.9,
        status=cast(MemoryStatus, working.status),
        version=working.version,
        expires_at=working.expires_at,
        created_at=working.created_at,
        metadata={
            "snapshot": working.snapshot or {},
            "open_questions": working.open_questions or [],
            "artifacts": working.artifacts or [],
        },
    )


class CanonicalMemoryService:
    def __init__(
        self,
        session: AsyncSession | None = None,
        session_factory: Any | None = None,
    ) -> None:
        self._session = session
        self._session_factory = session_factory

    @asynccontextmanager
    async def _session_ctx(self) -> AsyncIterator[AsyncSession]:
        if self._session is not None:
            yield self._session
            return
        factory = self._session_factory
        if factory is None:
            from backend.app.infrastructure.database.session import async_session_factory

            factory = async_session_factory
        async with factory() as session:
            yield session

    # ── writes ────────────────────────────────────────────────────────────────
    async def write(self, user_id: UUID, record: MemoryRecord) -> MemoryRecord | None:
        """Dispatch a typed record to its tier-specific write method."""
        if record.kind == "semantic":
            return await self.write_item(
                user_id,
                content=record.content,
                category=str(record.metadata.get("category") or "fact"),
                scope=str(record.metadata.get("scope") or "user"),
                provenance=record.provenance,
                confidence=record.confidence,
                importance=record.importance,
                mem0_id=str(record.metadata["mem0_id"]) if record.metadata.get("mem0_id") else None,
            )
        if record.kind == "episodic":
            return await self.write_episode(
                user_id,
                summary=record.content,
                conversation_id=record.provenance.conversation_id,
                carried_state=record.metadata.get("carried_state") or {},
                provenance=record.provenance,
                confidence=record.confidence,
                importance=record.importance,
            )
        if record.kind == "procedural":
            return await self.write_procedure(
                user_id,
                name=str(record.metadata.get("name") or record.content),
                trigger=record.content,
                steps=[str(step) for step in (record.metadata.get("steps") or [])],
                provenance=record.provenance,
                confidence=record.confidence,
                importance=record.importance,
            )
        if record.kind == "working" and record.provenance.conversation_id is not None:
            return await self.write_working_set(
                user_id,
                conversation_id=record.provenance.conversation_id,
                snapshot=record.metadata.get("snapshot") or {},
                goal=record.content or None,
                open_questions=[str(q) for q in (record.metadata.get("open_questions") or [])],
                artifacts=[str(a) for a in (record.metadata.get("artifacts") or [])],
                provenance=record.provenance,
            )
        return None

    async def write_item(
        self,
        user_id: UUID,
        *,
        content: str,
        category: str = "fact",
        provenance: MemoryProvenance | None = None,
        confidence: float = INITIAL_CONFIDENCE,
        importance: float = 0.5,
        scope: str = "user",
        mem0_id: str | None = None,
        ttl_days: int | None = None,
    ) -> MemoryRecord | None:
        text = str(content or "").strip()
        if not text:
            return None
        provenance = provenance or MemoryProvenance(source="manual")
        key = build_idempotency_key(
            "semantic",
            user_id=user_id,
            conversation_id=provenance.conversation_id,
            message_ids=provenance.message_ids,
            content=text,
        )
        try:
            async with self._session_ctx() as session:
                repo = MemoryRepository(session)
                existing = await repo.get_item_by_key(user_id, key)
                if existing is not None:
                    metrics_collector.increment("memory.write.deduplicated", 1, {"kind": "semantic"})
                    return _as_record_item(existing)
                now = naive_utc_now()
                item = MemoryItem(
                    user_id=user_id,
                    content=text[:10000],
                    category=category or "fact",
                    provenance=provenance.to_json(),
                    confidence=confidence,
                    importance=importance,
                    scope=scope,
                    source_conversation_id=provenance.conversation_id,
                    mem0_id=mem0_id,
                    idempotency_key=key,
                    expires_at=now + timedelta(days=ttl_days) if ttl_days else None,
                    valid_from=now,
                    valid_to=None,
                    source_type=provenance.source or "user",
                    observed_at=now,
                )
                outbox = MemoryWriteOutbox(
                    user_id=user_id,
                    operation="upsert",
                    target_kind="item",
                    target_id=item.id,
                    payload={
                        "kind": "semantic",
                        "conversation_id": str(provenance.conversation_id)
                        if provenance.conversation_id
                        else None,
                        "content": text[:500],
                    },
                    idempotency_key=key,
                )
                audit = MemoryAuditLog(
                    user_id=user_id,
                    action="memory.item.created",
                    target_kind="item",
                    target_id=item.id,
                    actor=provenance.actor,
                    trace_id=provenance.trace_id,
                    after={"content": text[:500], "category": category},
                    details={"provenance": provenance.to_json()},
                )
                repo.stage(item, outbox, audit)
                await repo.commit()
                await session.refresh(item)
                metrics_collector.increment("memory.write.created", 1, {"kind": "semantic"})
                return _as_record_item(item)
        except Exception as exc:
            logger.warning("memory_item_write_failed", user_id=str(user_id), error=str(exc))
            metrics_collector.increment("memory.write.failed", 1, {"kind": "semantic"})
            return None

    async def write_episode(
        self,
        user_id: UUID,
        *,
        summary: str,
        conversation_id: UUID | None,
        carried_state: dict[str, Any] | None = None,
        source_message_ids: Iterable[UUID] = (),
        span_start: Any = None,
        span_end: Any = None,
        provenance: MemoryProvenance | None = None,
        confidence: float = 0.7,
        importance: float = 0.6,
        ttl_days: int | None = None,
    ) -> MemoryRecord | None:
        text = str(summary or "").strip()
        if not text:
            return None
        message_ids = tuple(str(m) for m in source_message_ids)
        provenance = provenance or MemoryProvenance(
            source="compaction",
            conversation_id=conversation_id,
            message_ids=tuple(UUID(m) for m in message_ids if _is_uuid(m)),
        )
        key = build_idempotency_key(
            "episodic",
            user_id=user_id,
            conversation_id=conversation_id,
            message_ids=message_ids,
            summary=text,
        )
        try:
            async with self._session_ctx() as session:
                repo = MemoryRepository(session)
                existing = await repo.get_episode_by_key(user_id, key)
                if existing is not None:
                    metrics_collector.increment("memory.write.deduplicated", 1, {"kind": "episodic"})
                    return _as_record_episode(existing)
                now = naive_utc_now()
                episode = MemoryEpisode(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    summary=text[:20000],
                    carried_state=carried_state or {},
                    source_message_ids=message_ids,
                    span_start=span_start,
                    span_end=span_end,
                    provenance=provenance.to_json(),
                    confidence=confidence,
                    importance=importance,
                    idempotency_key=key,
                    expires_at=episode_expires_at(ttl_days=ttl_days or 90),
                    valid_from=now,
                    valid_to=None,
                    source_type=provenance.source or "system",
                    observed_at=now,
                )
                outbox = MemoryWriteOutbox(
                    user_id=user_id,
                    operation="upsert",
                    target_kind="episode",
                    target_id=episode.id,
                    payload={
                        "kind": "episodic",
                        "conversation_id": str(conversation_id) if conversation_id else None,
                        "content": text[:500],
                    },
                    idempotency_key=key,
                )
                audit = MemoryAuditLog(
                    user_id=user_id,
                    action="memory.episode.created",
                    target_kind="episode",
                    target_id=episode.id,
                    actor=provenance.actor,
                    trace_id=provenance.trace_id,
                    after={"summary": text[:500], "message_count": len(message_ids)},
                    details={"provenance": provenance.to_json()},
                )
                repo.stage(episode, outbox, audit)
                await repo.commit()
                await session.refresh(episode)
                metrics_collector.increment("memory.write.created", 1, {"kind": "episodic"})
                return _as_record_episode(episode)
        except Exception as exc:
            logger.warning("memory_episode_write_failed", user_id=str(user_id), error=str(exc))
            metrics_collector.increment("memory.write.failed", 1, {"kind": "episodic"})
            return None

    async def write_procedure(
        self,
        user_id: UUID,
        *,
        name: str,
        trigger: str,
        steps: list[str],
        provenance: MemoryProvenance | None = None,
        confidence: float = 0.6,
        importance: float = 0.6,
        ttl_days: int | None = None,
    ) -> MemoryRecord | None:
        clean_name = _procedure_name(name)
        if not clean_name:
            return None
        clean_steps = [sanitize_memory_text(step, max_chars=500) for step in steps if step]
        clean_steps = [step for step in clean_steps if step]
        if not clean_steps:
            return None
        provenance = provenance or MemoryProvenance(source="tool")
        key = build_idempotency_key(
            "procedural",
            user_id=user_id,
            name=clean_name,
            trigger=trigger,
            steps=clean_steps,
        )
        try:
            async with self._session_ctx() as session:
                repo = MemoryRepository(session)
                existing = await repo.get_procedure_by_name(user_id, clean_name)
                if existing is not None:
                    if existing.idempotency_key == key:
                        metrics_collector.increment(
                            "memory.write.deduplicated", 1, {"kind": "procedural"}
                        )
                        return _as_record_procedure(existing)
                    existing.trigger = str(trigger or "")[:2000]
                    existing.steps = clean_steps[:20]
                    existing.provenance = provenance.to_json()
                    existing.confidence = max(existing.confidence, confidence)
                    existing.version += 1
                    existing.status = "active"
                    existing.idempotency_key = key
                    existing.expires_at = procedure_expires_at(ttl_days=ttl_days or 180)
                    existing.updated_at = naive_utc_now()
                    outbox = MemoryWriteOutbox(
                        user_id=user_id,
                        operation="upsert",
                        target_kind="procedure",
                        target_id=existing.id,
                        payload={"kind": "procedural", "name": clean_name},
                        idempotency_key=key,
                    )
                    audit = MemoryAuditLog(
                        user_id=user_id,
                        action="memory.procedure.updated",
                        target_kind="procedure",
                        target_id=existing.id,
                        actor=provenance.actor,
                        trace_id=provenance.trace_id,
                        after={"name": clean_name, "steps": clean_steps[:20]},
                        details={"provenance": provenance.to_json()},
                    )
                    repo.stage(existing, outbox, audit)
                    await repo.commit()
                    await session.refresh(existing)
                    metrics_collector.increment("memory.write.updated", 1, {"kind": "procedural"})
                    return _as_record_procedure(existing)
                now = naive_utc_now()
                procedure = MemoryProcedure(
                    user_id=user_id,
                    name=clean_name,
                    trigger=str(trigger or "")[:2000],
                    steps=clean_steps[:20],
                    provenance=provenance.to_json(),
                    confidence=confidence,
                    importance=importance,
                    idempotency_key=key,
                    expires_at=procedure_expires_at(ttl_days=ttl_days or 180),
                    valid_from=now,
                    valid_to=None,
                    source_type=provenance.source or "system",
                    observed_at=now,
                )
                outbox = MemoryWriteOutbox(
                    user_id=user_id,
                    operation="upsert",
                    target_kind="procedure",
                    target_id=procedure.id,
                    payload={"kind": "procedural", "name": clean_name},
                    idempotency_key=key,
                )
                audit = MemoryAuditLog(
                    user_id=user_id,
                    action="memory.procedure.created",
                    target_kind="procedure",
                    target_id=procedure.id,
                    actor=provenance.actor,
                    trace_id=provenance.trace_id,
                    after={"name": clean_name, "steps": clean_steps[:20]},
                    details={"provenance": provenance.to_json()},
                )
                repo.stage(procedure, outbox, audit)
                await repo.commit()
                await session.refresh(procedure)
                metrics_collector.increment("memory.write.created", 1, {"kind": "procedural"})
                return _as_record_procedure(procedure)
        except Exception as exc:
            logger.warning("memory_procedure_write_failed", user_id=str(user_id), error=str(exc))
            metrics_collector.increment("memory.write.failed", 1, {"kind": "procedural"})
            return None

    async def record_procedure_outcome(
        self, user_id: UUID, *, name: str, success: bool
    ) -> bool:
        clean_name = _procedure_name(name)
        if not clean_name:
            return False
        try:
            async with self._session_ctx() as session:
                repo = MemoryRepository(session)
                procedure = await repo.get_procedure_by_name(user_id, clean_name)
                if procedure is None:
                    return False
                if success:
                    procedure.success_count += 1
                    procedure.confidence = reinforce_confidence(procedure.confidence)
                else:
                    procedure.failure_count += 1
                    procedure.confidence = max(CONFIDENCE_FLOOR, procedure.confidence - 0.1)
                procedure.updated_at = naive_utc_now()
                await repo.update_procedure(procedure)
                return True
        except Exception as exc:
            logger.warning("memory_procedure_outcome_failed", user_id=str(user_id), error=str(exc))
            return False

    async def write_working_set(
        self,
        user_id: UUID,
        *,
        conversation_id: UUID,
        snapshot: dict[str, Any],
        goal: str | None = None,
        open_questions: list[str] | None = None,
        artifacts: list[str] | None = None,
        provenance: MemoryProvenance | None = None,
        ttl_minutes: int | None = None,
    ) -> MemoryRecord | None:
        provenance = provenance or MemoryProvenance(
            source="turn", conversation_id=conversation_id
        )
        key = build_idempotency_key(
            "working",
            user_id=user_id,
            conversation_id=conversation_id,
            snapshot=snapshot,
            goal=goal,
            open_questions=open_questions or [],
            artifacts=artifacts or [],
        )
        try:
            async with self._session_ctx() as session:
                repo = MemoryRepository(session)
                existing = await repo.get_working_set(user_id, conversation_id)
                if existing is not None and existing.idempotency_key == key:
                    metrics_collector.increment("memory.write.deduplicated", 1, {"kind": "working"})
                    return _as_record_working(existing)
                now = naive_utc_now()
                if existing is None:
                    working = MemoryWorkingSet(
                        user_id=user_id,
                        conversation_id=conversation_id,
                        snapshot=snapshot,
                        goal=goal,
                        open_questions=open_questions or [],
                        artifacts=artifacts or [],
                        provenance=provenance.to_json(),
                        idempotency_key=key,
                        expires_at=working_expires_at(ttl_minutes=ttl_minutes or 120),
                        valid_from=now,
                        valid_to=None,
                        source_type=provenance.source or "system",
                        observed_at=now,
                    )
                    action = "memory.working.created"
                else:
                    working = existing
                    working.snapshot = snapshot
                    working.goal = goal
                    working.open_questions = open_questions or []
                    working.artifacts = artifacts or []
                    working.provenance = provenance.to_json()
                    working.version += 1
                    working.status = "active"
                    working.idempotency_key = key
                    working.expires_at = working_expires_at(ttl_minutes=ttl_minutes or 120)
                    working.updated_at = now
                    working.valid_from = working.valid_from or now
                    working.valid_to = None
                    working.source_type = provenance.source or working.source_type or "system"
                    working.observed_at = now
                    action = "memory.working.updated"
                outbox = MemoryWriteOutbox(
                    user_id=user_id,
                    operation="upsert",
                    target_kind="working_set",
                    target_id=working.id,
                    payload={
                        "kind": "working",
                        "conversation_id": str(conversation_id),
                        "goal": (goal or "")[:500],
                    },
                    idempotency_key=key,
                )
                audit = MemoryAuditLog(
                    user_id=user_id,
                    action=action,
                    target_kind="working_set",
                    target_id=working.id,
                    actor=provenance.actor,
                    trace_id=provenance.trace_id,
                    after={
                        "goal": (goal or "")[:500],
                        "open_questions": (open_questions or [])[:10],
                    },
                    details={"provenance": provenance.to_json()},
                )
                repo.stage(working, outbox, audit)
                await repo.commit()
                await session.refresh(working)
                metrics_collector.increment("memory.write.updated", 1, {"kind": "working"})
                return _as_record_working(working)
        except Exception as exc:
            logger.warning("memory_working_write_failed", user_id=str(user_id), error=str(exc))
            metrics_collector.increment("memory.write.failed", 1, {"kind": "working"})
            return None

    # ── reads ─────────────────────────────────────────────────────────────────
    async def recall(
        self,
        user_id: UUID,
        query: str,
        *,
        conversation_id: UUID | None = None,
        kinds: tuple[MemoryKind, ...] = ("semantic", "episodic", "procedural", "working"),
        per_kind_limit: int = 5,
    ) -> list[MemoryRecord]:
        records: list[MemoryRecord] = []
        try:
            async with self._session_ctx() as session:
                repo = MemoryRepository(session)
                now = naive_utc_now()
                def _is_current(obj: Any) -> bool:
                    if getattr(obj, "status", "active") != "active":
                        return False
                    valid_from = getattr(obj, "valid_from", None)
                    valid_to = getattr(obj, "valid_to", None)
                    if valid_from is not None and valid_from > now:
                        return False
                    if valid_to is not None and valid_to < now:
                        return False
                    return True

                if "semantic" in kinds:
                    items = await repo.list_items(user_id, limit=50)
                    records.extend(
                        sorted(
                            (_as_record_item(i) for i in items if _is_current(i)),
                            key=lambda r: _relevance(query, r.content, r.confidence),
                            reverse=True,
                        )[:per_kind_limit]
                    )
                if "episodic" in kinds:
                    episodes = await repo.list_episodes(user_id, limit=30)
                    records.extend(
                        sorted(
                            (_as_record_episode(e) for e in episodes if _is_current(e)),
                            key=lambda r: _relevance(query, r.content, r.confidence),
                            reverse=True,
                        )[:per_kind_limit]
                    )
                if "procedural" in kinds:
                    procedures = await repo.list_procedures(user_id, limit=30)
                    records.extend(
                        sorted(
                            (_as_record_procedure(p) for p in procedures if _is_current(p)),
                            key=lambda r: _relevance(query, r.content, r.confidence),
                            reverse=True,
                        )[:per_kind_limit]
                    )
                if "working" in kinds and conversation_id is not None:
                    working = await repo.get_working_set(user_id, conversation_id)
                    if working is not None and _is_current(working):
                        records.append(_as_record_working(working))
            metrics_collector.increment(
                "memory.recall", len(records), {"kinds": ",".join(kinds)}
            )
            return records
        except Exception as exc:
            logger.warning("memory_recall_failed", user_id=str(user_id), error=str(exc))
            metrics_collector.increment("memory.recall.failed", 1)
            return []

    async def build_prompt_slots(
        self,
        user_id: UUID,
        query: str,
        *,
        conversation_id: UUID | None = None,
        kinds: tuple[MemoryKind, ...] = ("semantic", "episodic", "procedural", "working"),
    ) -> dict[str, str]:
        records = await self.recall(
            user_id, query, conversation_id=conversation_id, kinds=kinds
        )
        slots: dict[str, str] = {}
        semantic = [
            f"[{r.metadata.get('category', 'fact')}] {r.content}"
            for r in records
            if r.kind == "semantic"
        ]
        episodic = [
            f"[{r.created_at.date().isoformat() if r.created_at else 'earlier'}] {r.content}"
            for r in records
            if r.kind == "episodic"
        ]
        procedural = []
        for r in records:
            if r.kind != "procedural":
                continue
            steps = r.metadata.get("steps") or []
            step_text = " -> ".join(str(s) for s in steps[:8])
            procedural.append(
                f"{r.metadata.get('name', 'procedure')}: {r.content} | steps: {step_text}"
            )
        working = []
        for r in records:
            if r.kind != "working":
                continue
            if r.content:
                working.append(f"goal: {r.content}")
            questions = r.metadata.get("open_questions") or []
            if questions:
                working.append(f"open questions: {'; '.join(str(q) for q in questions[:5])}")
            artifacts = r.metadata.get("artifacts") or []
            if artifacts:
                working.append(f"artifacts: {', '.join(str(a) for a in artifacts[:8])}")

        if semantic:
            slots["semantic"] = render_memory_slot(
                "Relevant User Context",
                semantic,
                max_chars=SEMANTIC_SLOT_MAX_CHARS,
                source="semantic",
            )
        if episodic:
            slots["episodic"] = render_memory_slot(
                "Relevant Past Episodes",
                episodic,
                max_chars=EPISODIC_SLOT_MAX_CHARS,
                source="episodic",
            )
        if procedural:
            slots["procedural"] = render_memory_slot(
                "Learned Procedures",
                procedural,
                max_chars=PROCEDURAL_SLOT_MAX_CHARS,
                source="procedural",
            )
        if working:
            slots["working"] = render_memory_slot(
                "Current Working State",
                working,
                max_chars=WORKING_SLOT_MAX_CHARS,
                source="working",
            )
        slots["block"] = _bounded_block(slots)
        return slots

    # ── management reads ──────────────────────────────────────────────────────
    # The settings API needs the full row shape (provenance, counters, expiry),
    # not a prompt-sized MemoryRecord. These stay fail-open like recall: a read
    # outage should render an empty list, not break the settings page.
    async def list_items(
        self,
        user_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[MemoryItem]:
        try:
            async with self._session_ctx() as session:
                return await MemoryRepository(session).list_items(
                    user_id,
                    limit=limit,
                    offset=offset,
                    include_archived=include_archived,
                )
        except Exception as exc:
            logger.warning("memory_list_items_failed", user_id=str(user_id), error=str(exc))
            return []

    async def list_episodes(
        self,
        user_id: UUID,
        *,
        conversation_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[MemoryEpisode]:
        try:
            async with self._session_ctx() as session:
                return await MemoryRepository(session).list_episodes(
                    user_id,
                    conversation_id=conversation_id,
                    limit=limit,
                    offset=offset,
                    include_archived=include_archived,
                )
        except Exception as exc:
            logger.warning("memory_list_episodes_failed", user_id=str(user_id), error=str(exc))
            return []

    async def list_procedures(
        self,
        user_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[MemoryProcedure]:
        try:
            async with self._session_ctx() as session:
                return await MemoryRepository(session).list_procedures(
                    user_id,
                    limit=limit,
                    offset=offset,
                    include_archived=include_archived,
                )
        except Exception as exc:
            logger.warning("memory_list_procedures_failed", user_id=str(user_id), error=str(exc))
            return []

    async def list_working_sets(
        self,
        user_id: UUID,
        *,
        conversation_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[MemoryWorkingSet]:
        try:
            async with self._session_ctx() as session:
                return await MemoryRepository(session).list_working_sets(
                    user_id,
                    conversation_id=conversation_id,
                    limit=limit,
                    offset=offset,
                    include_archived=include_archived,
                )
        except Exception as exc:
            logger.warning(
                "memory_list_working_sets_failed", user_id=str(user_id), error=str(exc)
            )
            return []

    async def list_audit(
        self, user_id: UUID, *, limit: int = 50, offset: int = 0
    ) -> list[MemoryAuditLog]:
        try:
            async with self._session_ctx() as session:
                return await MemoryRepository(session).list_audit(
                    user_id, limit=limit, offset=offset
                )
        except Exception as exc:
            logger.warning("memory_list_audit_failed", user_id=str(user_id), error=str(exc))
            return []

    # ── lifecycle / operations ────────────────────────────────────────────────
    async def archive(self, user_id: UUID, kind: MemoryKind, memory_id: UUID) -> bool:
        async with self._session_ctx() as session:
            repo = MemoryRepository(session)
            ok = await repo.archive(user_id, kind, memory_id)
            if ok:
                await repo.append_audit(
                    user_id=user_id,
                    action="memory.archived",
                    target_kind=kind,
                    target_id=memory_id,
                    actor="user",
                )
                metrics_collector.increment("memory.archive", 1, {"kind": kind})
            return ok

    async def delete(self, user_id: UUID, kind: MemoryKind, memory_id: UUID) -> bool:
        async with self._session_ctx() as session:
            repo = MemoryRepository(session)
            ok = await repo.delete(user_id, kind, memory_id)
            if ok:
                await repo.append_audit(
                    user_id=user_id,
                    action="memory.deleted",
                    target_kind=kind,
                    target_id=memory_id,
                    actor="user",
                )
                metrics_collector.increment("memory.delete", 1, {"kind": kind})
            return ok

    async def erase_user(self, user_id: UUID) -> int:
        try:
            async with self._session_ctx() as session:
                deleted = await MemoryRepository(session).erase_user(user_id)
            metrics_collector.increment("memory.erase_user", 1)
            return deleted
        except Exception as exc:
            logger.warning("memory_erase_user_failed", user_id=str(user_id), error=str(exc))
            return 0

    async def process_pending_outbox(self, *, limit: int = 50) -> int:
        processed = 0
        async with self._session_ctx() as session:
            repo = MemoryRepository(session)
            rows = await repo.list_pending_outbox(limit=limit)
            for row in rows:
                try:
                    await self._project_outbox_row(repo, row)
                    row.status = "processed"
                    row.finished_at = naive_utc_now()
                    row.last_error = None
                    await repo.update_outbox(row)
                    processed += 1
                    metrics_collector.increment(
                        "memory.outbox.processed", 1, {"target_kind": row.target_kind}
                    )
                except Exception as exc:
                    row.attempts += 1
                    row.last_error = str(exc)[:1000]
                    now = naive_utc_now()
                    if row.attempts >= row.max_attempts:
                        row.status = "dead_letter"
                        row.finished_at = now
                        metrics_collector.increment("memory.outbox.dead_letter", 1)
                    else:
                        row.status = "pending"
                        row.available_at = now + timedelta(seconds=min(300, 5 * (2 ** row.attempts)))
                        metrics_collector.increment("memory.outbox.retried", 1)
                    await repo.update_outbox(row)
                    logger.warning(
                        "memory_outbox_projection_failed",
                        outbox_id=str(row.id),
                        target_kind=row.target_kind,
                        error=str(exc),
                    )
        return processed

    async def _project_outbox_row(
        self, repo: MemoryRepository, row: MemoryWriteOutbox
    ) -> None:
        """Turn a mutation event into derived edges. Audit is written inline."""
        payload = row.payload or {}
        conversation_id = payload.get("conversation_id")
        if conversation_id and row.target_id:
            try:
                conv_uuid = UUID(str(conversation_id))
            except (ValueError, TypeError, AttributeError):
                return
            await repo.upsert_edge(
                row.user_id,
                from_kind=row.target_kind,
                from_id=row.target_id,
                to_kind="conversation",
                to_id=conv_uuid,
                relation="observed_in",
            )

    async def reconcile_user(self, user_id: UUID) -> int:
        """Backfill canonical items from the legacy ``user_memories`` mirror."""
        count = 0
        try:
            async with self._session_ctx() as session:
                from backend.app.domain.user.models import UserMemory

                rows = (
                    await session.exec(
                        select(UserMemory).where(
                            UserMemory.user_id == user_id,
                            UserMemory.is_active.is_(True),
                        )
                    )
                ).all()
                for row in rows:
                    record = await self.write_item(
                        user_id,
                        content=row.content,
                        category=row.category,
                        confidence=row.confidence,
                        provenance=MemoryProvenance(
                            source="legacy_mirror",
                            conversation_id=row.source_conversation_id,
                        ),
                        mem0_id=row.mem0_id,
                    )
                    if record is not None:
                        count += 1
        except Exception as exc:
            logger.warning("memory_reconcile_failed", user_id=str(user_id), error=str(exc))
        return count


def _is_uuid(value: str) -> bool:
    try:
        UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _procedure_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug[:80]


def _bounded_block(slots: dict[str, str]) -> str:
    """Concatenate slots by priority and never split a closing boundary."""
    ordered = ("semantic", "episodic", "procedural", "working")
    parts: list[str] = []
    used = 0
    for key in ordered:
        block = slots.get(key, "")
        if not block:
            continue
        if used + len(block) > TOTAL_MEMORY_SLOT_MAX_CHARS:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts)
