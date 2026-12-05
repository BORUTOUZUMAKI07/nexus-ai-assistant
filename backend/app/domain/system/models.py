"""
Domain models for System Configuration and Compliance Audit Logs.
"""
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel


def _utcnow() -> datetime:
    """Naive UTC, matching every TIMESTAMP WITHOUT TIME ZONE in this schema."""
    return datetime.now(UTC).replace(tzinfo=None)


class SystemConfig(SQLModel, table=True):
    __tablename__ = "system_configs"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    key: str = Field(unique=True, index=True)
    value_json: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB))
    category: str = Field(default="general", index=True)
    description: str | None = Field(default=None)
    is_secret: bool = Field(default=False)
    updated_by: UUID | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(tzinfo=None))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(tzinfo=None))


class AuditLog(SQLModel, table=True):
    __tablename__ = "audit_logs"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    user_id: UUID | None = Field(default=None, index=True)
    action: str = Field(index=True)  # tool_execution, model_inference, file_upload, role_change, hitl_approval
    resource_type: str = Field(index=True)  # tool, file, conversation, user, config
    resource_id: str | None = Field(default=None, index=True)
    ip_address: str | None = Field(default=None)
    user_agent: str | None = Field(default=None)
    status: str = Field(default="success")  # success, denied, failed
    details: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB))
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(tzinfo=None), index=True)


class ErasurePurgeTask(SQLModel, table=True):
    """Durable record of a cross-store deletion owed by a DB erasure.

    Deleting the database rows is the authoritative part of GDPR erasure; the
    vector index, object storage and Mem0 are separate stores that cannot join
    that transaction. They used to be purged inline *before* the DB commit, and
    a later rollback then left the stores erased for an account that still
    existed. Purges now run *after* the commit, which means a crash between the
    two leaves data behind with nothing that remembers to remove it.

    This table is that memory. One row is one idempotent purge (by user, by
    file, by storage path, or Mem0). Rows are written in the same transaction as
    the DB erasure, so they either both survive or neither does, and a periodic
    sweep retries the ones the post-commit attempt did not finish.

    ``user_id`` deliberately has **no** foreign key: the row must outlive the
    user, file and conversation rows it refers to. A cascade would delete the
    very record that owes the purge.
    """

    __tablename__ = "erasure_purge_tasks"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key", name="uq_erasure_purge_tasks_idempotency"
        ),
        {"extend_existing": True},
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    user_id: UUID = Field(index=True, nullable=False)
    # vector_user | vector_file | storage | mem0
    kind: str = Field(nullable=False, index=True)
    # File id for vector_file, storage path for storage, NULL for user-wide kinds.
    target: str | None = Field(default=None, index=True)
    idempotency_key: str = Field(nullable=False)
    # pending -> succeeded | dead_letter (a failed attempt returns to pending
    # with a later available_at until max_attempts is reached).
    status: str = Field(default="pending", index=True, nullable=False)
    attempts: int = Field(default=0, nullable=False)
    max_attempts: int = Field(default=5, nullable=False)
    available_at: datetime = Field(default_factory=_utcnow, index=True, nullable=False)
    last_error: str | None = Field(default=None, sa_type=Text)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    finished_at: datetime | None = Field(default=None)
