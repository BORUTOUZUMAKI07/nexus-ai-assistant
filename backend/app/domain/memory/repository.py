"""Tenant-scoped persistence for the canonical memory tiers.

Every read and write takes ``user_id`` as a required argument. The old
mem0-id lookups were not user-scoped, which was tolerable only while mem0 ids
were assumed globally unique; a canonical store cannot carry that assumption
into a public API. There is deliberately no method here that fetches a memory
by id alone.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from backend.app.domain.memory.models import (
    MemoryAuditLog,
    MemoryEdge,
    MemoryEpisode,
    MemoryItem,
    MemoryProcedure,
    MemoryWorkingSet,
    MemoryWriteOutbox,
)
from backend.app.services.memory.policy import (
    decay_confidence,
    is_expired,
    naive_utc_now,
)
from sqlalchemy import delete, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

logger = structlog.get_logger(__name__)


class MemoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def stage(self, *rows: Any) -> None:
        """Add rows without committing, so a write and its outbox/audit land together."""
        for row in rows:
            self.session.add(row)

    async def commit(self) -> None:
        await self.session.commit()

    # ── semantic items ────────────────────────────────────────────────────────
    async def get_item_by_key(self, user_id: UUID, idempotency_key: str) -> MemoryItem | None:
        result = await self.session.exec(
            select(MemoryItem).where(
                MemoryItem.user_id == user_id,
                MemoryItem.idempotency_key == idempotency_key,
            )
        )
        return result.first()

    async def get_item(self, user_id: UUID, item_id: UUID) -> MemoryItem | None:
        result = await self.session.exec(
            select(MemoryItem).where(
                MemoryItem.user_id == user_id,
                MemoryItem.id == item_id,
            )
        )
        return result.first()

    async def list_items(
        self, user_id: UUID, *, limit: int = 50, offset: int = 0, include_archived: bool = False
    ) -> list[MemoryItem]:
        statement = select(MemoryItem).where(MemoryItem.user_id == user_id)
        if not include_archived:
            statement = statement.where(MemoryItem.status == "active")
        statement = statement.order_by(MemoryItem.created_at.desc()).offset(offset).limit(limit)
        result = await self.session.exec(statement)
        return list(result.all())

    async def create_item(self, item: MemoryItem) -> MemoryItem:
        self.session.add(item)
        await self.session.commit()
        await self.session.refresh(item)
        return item

    async def update_item(self, item: MemoryItem) -> MemoryItem:
        self.session.add(item)
        await self.session.commit()
        await self.session.refresh(item)
        return item

    # ── episodes ──────────────────────────────────────────────────────────────
    async def get_episode_by_key(
        self, user_id: UUID, idempotency_key: str
    ) -> MemoryEpisode | None:
        result = await self.session.exec(
            select(MemoryEpisode).where(
                MemoryEpisode.user_id == user_id,
                MemoryEpisode.idempotency_key == idempotency_key,
            )
        )
        return result.first()

    async def get_episode(self, user_id: UUID, episode_id: UUID) -> MemoryEpisode | None:
        result = await self.session.exec(
            select(MemoryEpisode).where(
                MemoryEpisode.user_id == user_id,
                MemoryEpisode.id == episode_id,
            )
        )
        return result.first()

    async def list_episodes(
        self,
        user_id: UUID,
        *,
        conversation_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[MemoryEpisode]:
        statement = select(MemoryEpisode).where(MemoryEpisode.user_id == user_id)
        if conversation_id is not None:
            statement = statement.where(MemoryEpisode.conversation_id == conversation_id)
        if not include_archived:
            statement = statement.where(MemoryEpisode.status == "active")
        statement = statement.order_by(MemoryEpisode.created_at.desc()).offset(offset).limit(limit)
        result = await self.session.exec(statement)
        return list(result.all())

    async def create_episode(self, episode: MemoryEpisode) -> MemoryEpisode:
        self.session.add(episode)
        await self.session.commit()
        await self.session.refresh(episode)
        return episode

    async def update_episode(self, episode: MemoryEpisode) -> MemoryEpisode:
        self.session.add(episode)
        await self.session.commit()
        await self.session.refresh(episode)
        return episode

    # ── procedures ────────────────────────────────────────────────────────────
    async def get_procedure_by_key(
        self, user_id: UUID, idempotency_key: str
    ) -> MemoryProcedure | None:
        result = await self.session.exec(
            select(MemoryProcedure).where(
                MemoryProcedure.user_id == user_id,
                MemoryProcedure.idempotency_key == idempotency_key,
            )
        )
        return result.first()

    async def get_procedure_by_name(self, user_id: UUID, name: str) -> MemoryProcedure | None:
        result = await self.session.exec(
            select(MemoryProcedure).where(
                MemoryProcedure.user_id == user_id,
                MemoryProcedure.name == name,
            )
        )
        return result.first()

    async def get_procedure(self, user_id: UUID, procedure_id: UUID) -> MemoryProcedure | None:
        result = await self.session.exec(
            select(MemoryProcedure).where(
                MemoryProcedure.user_id == user_id,
                MemoryProcedure.id == procedure_id,
            )
        )
        return result.first()

    async def list_procedures(
        self, user_id: UUID, *, limit: int = 50, offset: int = 0, include_archived: bool = False
    ) -> list[MemoryProcedure]:
        statement = select(MemoryProcedure).where(MemoryProcedure.user_id == user_id)
        if not include_archived:
            statement = statement.where(MemoryProcedure.status == "active")
        statement = statement.order_by(MemoryProcedure.updated_at.desc()).offset(offset).limit(limit)
        result = await self.session.exec(statement)
        return list(result.all())

    async def create_procedure(self, procedure: MemoryProcedure) -> MemoryProcedure:
        self.session.add(procedure)
        await self.session.commit()
        await self.session.refresh(procedure)
        return procedure

    async def update_procedure(self, procedure: MemoryProcedure) -> MemoryProcedure:
        self.session.add(procedure)
        await self.session.commit()
        await self.session.refresh(procedure)
        return procedure

    # ── working memory ────────────────────────────────────────────────────────
    async def get_working_set(
        self, user_id: UUID, conversation_id: UUID
    ) -> MemoryWorkingSet | None:
        result = await self.session.exec(
            select(MemoryWorkingSet).where(
                MemoryWorkingSet.user_id == user_id,
                MemoryWorkingSet.conversation_id == conversation_id,
            )
        )
        return result.first()

    async def list_working_sets(
        self,
        user_id: UUID,
        *,
        conversation_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[MemoryWorkingSet]:
        statement = select(MemoryWorkingSet).where(MemoryWorkingSet.user_id == user_id)
        if conversation_id is not None:
            statement = statement.where(MemoryWorkingSet.conversation_id == conversation_id)
        if not include_archived:
            statement = statement.where(MemoryWorkingSet.status == "active")
        statement = statement.order_by(MemoryWorkingSet.updated_at.desc()).offset(offset).limit(limit)
        result = await self.session.exec(statement)
        return list(result.all())

    async def create_working_set(self, working: MemoryWorkingSet) -> MemoryWorkingSet:
        self.session.add(working)
        await self.session.commit()
        await self.session.refresh(working)
        return working

    async def update_working_set(self, working: MemoryWorkingSet) -> MemoryWorkingSet:
        self.session.add(working)
        await self.session.commit()
        await self.session.refresh(working)
        return working

    # ── edges ─────────────────────────────────────────────────────────────────
    async def upsert_edge(
        self,
        user_id: UUID,
        *,
        from_kind: str,
        from_id: UUID,
        to_kind: str,
        to_id: UUID,
        relation: str,
        weight: float = 1.0,
    ) -> MemoryEdge:
        result = await self.session.exec(
            select(MemoryEdge).where(
                MemoryEdge.user_id == user_id,
                MemoryEdge.from_kind == from_kind,
                MemoryEdge.from_id == from_id,
                MemoryEdge.to_kind == to_kind,
                MemoryEdge.to_id == to_id,
                MemoryEdge.relation == relation,
            )
        )
        existing = result.first()
        if existing is not None:
            existing.weight = max(existing.weight, weight)
            self.session.add(existing)
            await self.session.commit()
            return existing
        edge = MemoryEdge(
            user_id=user_id,
            from_kind=from_kind,
            from_id=from_id,
            to_kind=to_kind,
            to_id=to_id,
            relation=relation,
            weight=weight,
        )
        self.session.add(edge)
        await self.session.commit()
        await self.session.refresh(edge)
        return edge

    # ── outbox + audit ────────────────────────────────────────────────────────
    async def get_outbox_by_key(
        self, user_id: UUID, idempotency_key: str
    ) -> MemoryWriteOutbox | None:
        result = await self.session.exec(
            select(MemoryWriteOutbox).where(
                MemoryWriteOutbox.user_id == user_id,
                MemoryWriteOutbox.idempotency_key == idempotency_key,
            )
        )
        return result.first()

    async def enqueue_outbox(self, row: MemoryWriteOutbox) -> MemoryWriteOutbox:
        existing = await self.get_outbox_by_key(row.user_id, row.idempotency_key)
        if existing is not None:
            return existing
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return row

    async def list_pending_outbox(self, *, limit: int = 50) -> list[MemoryWriteOutbox]:
        now = naive_utc_now()
        statement = (
            select(MemoryWriteOutbox)
            .where(
                MemoryWriteOutbox.status == "pending",
                MemoryWriteOutbox.available_at <= now,
            )
            .order_by(MemoryWriteOutbox.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self.session.exec(statement)
        return list(result.all())

    async def update_outbox(self, row: MemoryWriteOutbox) -> MemoryWriteOutbox:
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return row

    async def append_audit(
        self,
        *,
        user_id: UUID,
        action: str,
        target_kind: str,
        target_id: UUID | None,
        actor: str = "system",
        trace_id: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
    ) -> MemoryAuditLog:
        row = MemoryAuditLog(
            user_id=user_id,
            action=action,
            target_kind=target_kind,
            target_id=target_id,
            actor=actor,
            trace_id=trace_id,
            before=before or {},
            after=after or {},
            details=details or {},
        )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return row

    async def list_audit(
        self, user_id: UUID, *, limit: int = 50, offset: int = 0
    ) -> list[MemoryAuditLog]:
        statement = (
            select(MemoryAuditLog)
            .where(MemoryAuditLog.user_id == user_id)
            .order_by(MemoryAuditLog.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.exec(statement)
        return list(result.all())

    # ── lifecycle ─────────────────────────────────────────────────────────────
    async def decay_and_archive(self, *, batch_limit: int = 500) -> int:
        """Decay trust and archive expired rows without deleting evidence."""
        now = naive_utc_now()
        changed = 0
        models: tuple[type[Any], ...] = (MemoryItem, MemoryEpisode, MemoryProcedure)
        for model in models:
            statement = (
                select(model)
                .where(model.status == "active")
                .order_by(model.updated_at.asc())
                .limit(batch_limit)
            )
            result = await self.session.exec(statement)
            for row in result.all():
                if is_expired(row.status, row.expires_at, now=now):
                    row.status = "archived"
                    row.updated_at = now
                    self.session.add(row)
                    changed += 1
                    continue
                decayed = decay_confidence(
                    row.confidence,
                    last_used_at=getattr(row, "last_used_at", None),
                    updated_at=row.updated_at,
                    now=now,
                )
                if abs(decayed - row.confidence) > 1e-9:
                    row.confidence = decayed
                    row.updated_at = now
                    self.session.add(row)
                    changed += 1
        # Working memory is short-lived by design; expire it rather than decay.
        statement = (
            select(MemoryWorkingSet)
            .where(MemoryWorkingSet.status == "active")
            .order_by(MemoryWorkingSet.updated_at.asc())
            .limit(batch_limit)
        )
        result = await self.session.exec(statement)
        for row in result.all():
            if is_expired(row.status, row.expires_at, now=now):
                row.status = "archived"
                row.updated_at = now
                self.session.add(row)
                changed += 1
        if changed:
            await self.session.commit()
        return changed

    async def archive(self, user_id: UUID, kind: str, memory_id: UUID) -> bool:
        model = _MODEL_BY_KIND.get(kind)
        if model is None:
            return False
        result = await self.session.exec(
            select(model).where(model.user_id == user_id, model.id == memory_id)
        )
        row = result.first()
        if row is None:
            return False
        row.status = "archived"
        row.updated_at = datetime.now(UTC).replace(tzinfo=None)
        self.session.add(row)
        await self.session.commit()
        return True

    async def delete(self, user_id: UUID, kind: str, memory_id: UUID) -> bool:
        model = _MODEL_BY_KIND.get(kind)
        if model is None:
            return False
        result = await self.session.exec(
            select(model).where(model.user_id == user_id, model.id == memory_id)
        )
        row = result.first()
        if row is None:
            return False
        await self.session.delete(row)
        await self.session.commit()
        return True

    async def erase_user(self, user_id: UUID) -> int:
        """Hard-delete every canonical memory row for GDPR erasure."""
        deleted = 0
        for model in (
            MemoryEdge,
            MemoryAuditLog,
            MemoryWriteOutbox,
            MemoryWorkingSet,
            MemoryProcedure,
            MemoryEpisode,
            MemoryItem,
        ):
            count = (
                await self.session.exec(
                    select(func.count()).select_from(model).where(model.user_id == user_id)
                )
            ).one()
            await self.session.exec(delete(model).where(model.user_id == user_id))
            deleted += int(count or 0)
        await self.session.commit()
        return deleted


_MODEL_BY_KIND = {
    "item": MemoryItem,
    "semantic": MemoryItem,
    "episode": MemoryEpisode,
    "episodic": MemoryEpisode,
    "procedure": MemoryProcedure,
    "procedural": MemoryProcedure,
    "working_set": MemoryWorkingSet,
    "working": MemoryWorkingSet,
}
