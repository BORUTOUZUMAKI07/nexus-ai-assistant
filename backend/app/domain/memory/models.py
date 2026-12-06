"""Canonical tables for the four memory tiers and their write pipeline.

``user_memories`` stays as the compatibility read model for the existing
settings UI. These tables are the system of record for new writes: each tier
stores its own shape, every row carries provenance and an idempotency key, and
all mutations are recorded in the outbox/audit pair so a projection can be
rebuilt without guessing what happened.

All user-owned tables carry a live FK to ``users.id``. Account erasure deletes
them before the user row (see services/auth/account.py); leaving one behind is
a hard FK failure, not a soft privacy leak.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel


def _utc_now() -> datetime:
    from datetime import UTC

    return datetime.now(UTC).replace(tzinfo=None)


class MemoryItem(SQLModel, table=True):
    """Canonical semantic fact. Mirrors mem0 and ``user_memories``."""

    __tablename__ = "memory_items"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_memory_items_idempotency"),
        {"extend_existing": True},
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    content: str = Field(sa_type=Text)
    category: str = Field(default="fact", index=True)
    provenance: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    confidence: float = Field(default=0.7)
    importance: float = Field(default=0.5)
    status: str = Field(default="active", index=True)
    version: int = Field(default=1)
    scope: str = Field(default="user", index=True)
    source_conversation_id: uuid.UUID | None = Field(default=None, index=True)
    mem0_id: str | None = Field(default=None, index=True)
    idempotency_key: str = Field(index=True)
    superseded_by: uuid.UUID | None = Field(default=None)
    expires_at: datetime | None = Field(default=None)
    # Bitemporal-lite validity window / source metadata.
    valid_from: datetime | None = Field(default=None, index=True)
    valid_to: datetime | None = Field(default=None, index=True)
    source_type: str = Field(default="user", index=True)
    observed_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class MemoryEpisode(SQLModel, table=True):
    """A durable episode: what happened, when, and what state was carried."""

    __tablename__ = "memory_episodes"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_memory_episodes_idempotency"),
        {"extend_existing": True},
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    conversation_id: uuid.UUID | None = Field(default=None, index=True)
    summary: str = Field(sa_type=Text)
    carried_state: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    source_message_ids: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=True))
    span_start: datetime | None = Field(default=None)
    span_end: datetime | None = Field(default=None)
    provenance: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    confidence: float = Field(default=0.7)
    importance: float = Field(default=0.5)
    status: str = Field(default="active", index=True)
    version: int = Field(default=1)
    idempotency_key: str = Field(index=True)
    expires_at: datetime | None = Field(default=None)
    # Bitemporal-lite validity window / source metadata.
    valid_from: datetime | None = Field(default=None, index=True)
    valid_to: datetime | None = Field(default=None, index=True)
    source_type: str = Field(default="system", index=True)
    observed_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class MemoryProcedure(SQLModel, table=True):
    """A learned, versioned workflow. ``steps`` is an ordered JSON list."""

    __tablename__ = "memory_procedures"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_memory_procedures_idempotency"),
        UniqueConstraint("user_id", "name", name="uq_memory_procedures_user_name"),
        {"extend_existing": True},
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    name: str = Field(index=True)
    trigger: str = Field(default="", sa_type=Text)
    steps: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=True))
    provenance: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    confidence: float = Field(default=0.7)
    importance: float = Field(default=0.5)
    success_count: int = Field(default=0)
    failure_count: int = Field(default=0)
    status: str = Field(default="active", index=True)
    version: int = Field(default=1)
    idempotency_key: str = Field(index=True)
    expires_at: datetime | None = Field(default=None)
    # Bitemporal-lite validity window / source metadata.
    valid_from: datetime | None = Field(default=None, index=True)
    valid_to: datetime | None = Field(default=None, index=True)
    source_type: str = Field(default="system", index=True)
    observed_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class MemoryWorkingSet(SQLModel, table=True):
    """Explicit durable working memory for one conversation thread.

    LangGraph's checkpointer already stores the raw transcript. This table is
    the *compiled* state — goal, constraints, open questions, artifacts — that
    the next turn needs without replaying and re-summarising the whole thread.
    """

    __tablename__ = "memory_working_sets"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "conversation_id", name="uq_memory_working_sets_user_conversation"
        ),
        {"extend_existing": True},
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    conversation_id: uuid.UUID = Field(index=True, nullable=False)
    snapshot: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    goal: str | None = Field(default=None, sa_type=Text)
    open_questions: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=True))
    artifacts: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=True))
    provenance: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    status: str = Field(default="active", index=True)
    version: int = Field(default=1)
    idempotency_key: str = Field(default="", index=True)
    expires_at: datetime | None = Field(default=None)
    # Bitemporal-lite validity window / source metadata.
    valid_from: datetime | None = Field(default=None, index=True)
    valid_to: datetime | None = Field(default=None, index=True)
    source_type: str = Field(default="system", index=True)
    observed_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class MemoryEdge(SQLModel, table=True):
    """Typed relationship between two memory records, or a memory and a thread."""

    __tablename__ = "memory_edges"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "from_kind",
            "from_id",
            "to_kind",
            "to_id",
            "relation",
            name="uq_memory_edges_identity",
        ),
        {"extend_existing": True},
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    from_kind: str = Field(index=True)
    from_id: uuid.UUID = Field(index=True)
    to_kind: str = Field(index=True)
    to_id: uuid.UUID = Field(index=True)
    relation: str = Field(index=True)
    weight: float = Field(default=1.0)
    created_at: datetime = Field(default_factory=_utc_now)


class MemoryWriteOutbox(SQLModel, table=True):
    """Durable record of every canonical memory mutation.

    The canonical row and this row commit together. A worker later turns the
    event into an audit entry and derived edges; a retry cannot duplicate either
    because ``idempotency_key`` is unique per user.
    """

    __tablename__ = "memory_write_outbox"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_memory_write_outbox_idempotency"),
        {"extend_existing": True},
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    operation: str = Field(index=True)
    target_kind: str = Field(index=True)
    target_id: uuid.UUID | None = Field(default=None, index=True)
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    idempotency_key: str = Field(index=True)
    status: str = Field(default="pending", index=True)
    attempts: int = Field(default=0)
    max_attempts: int = Field(default=5)
    available_at: datetime = Field(default_factory=_utc_now, index=True)
    locked_at: datetime | None = Field(default=None)
    last_error: str | None = Field(default=None, sa_type=Text)
    created_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = Field(default=None)


class MemoryAuditLog(SQLModel, table=True):
    """Immutable before/after record for a memory mutation."""

    __tablename__ = "memory_audit_log"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    action: str = Field(index=True)
    target_kind: str = Field(index=True)
    target_id: uuid.UUID | None = Field(default=None, index=True)
    actor: str = Field(default="system")
    trace_id: str | None = Field(default=None, index=True)
    before: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    after: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    details: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=True))
    created_at: datetime = Field(default_factory=_utc_now, index=True)
