"""Response schemas for the canonical memory management API.

These are read models only. Writes still flow through
``CanonicalMemoryService`` so every mutation carries provenance, an
idempotency key and an audit row; exposing a generic create endpoint here would
bypass all three.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class MemoryItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    content: str
    category: str
    scope: str
    confidence: float
    importance: float
    status: str
    version: int
    source_conversation_id: UUID | None
    mem0_id: str | None
    provenance: dict[str, Any]
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MemoryEpisodeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    conversation_id: UUID | None
    summary: str
    carried_state: dict[str, Any]
    source_message_ids: list[str]
    span_start: datetime | None
    span_end: datetime | None
    provenance: dict[str, Any]
    confidence: float
    importance: float
    status: str
    version: int
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MemoryProcedureResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    name: str
    trigger: str
    steps: list[str]
    provenance: dict[str, Any]
    confidence: float
    importance: float
    success_count: int
    failure_count: int
    status: str
    version: int
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MemoryWorkingSetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    conversation_id: UUID
    snapshot: dict[str, Any]
    goal: str | None
    open_questions: list[str]
    artifacts: list[str]
    provenance: dict[str, Any]
    status: str
    version: int
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MemoryAuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    action: str
    target_kind: str
    target_id: UUID | None
    actor: str
    trace_id: str | None
    before: dict[str, Any]
    after: dict[str, Any]
    details: dict[str, Any]
    created_at: datetime
