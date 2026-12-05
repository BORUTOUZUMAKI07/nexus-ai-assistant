"""
Account lifecycle service — GDPR data export and right-to-erasure.

`export_user_data` returns a portable JSON snapshot of everything the user owns.
`delete_account` performs a complete, dependency-ordered cascade so the users
row is never blocked by a NO-ACTION foreign key.
"""
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from backend.app.domain.artifact.models import Artifact, ArtifactVersion
from backend.app.domain.conversation.models import Conversation, Message, Project
from backend.app.domain.conversation.repository import ConversationRepository
from backend.app.domain.experiment.models import BanditReward
from backend.app.domain.file.models import File, FileChunk, FileMetadata
from backend.app.domain.hook.models import HookPolicy
from backend.app.domain.memory.models import (
    MemoryAuditLog,
    MemoryEdge,
    MemoryEpisode,
    MemoryItem,
    MemoryProcedure,
    MemoryWorkingSet,
    MemoryWriteOutbox,
)
from backend.app.domain.org.models import Organization, OrganizationInvite, OrganizationMember
from backend.app.domain.plan.models import Plan
from backend.app.domain.prompt.models import PromptTemplate, PromptVersion
from backend.app.domain.share.models import ConversationShare
from backend.app.domain.tool.models import ToolCall, ToolPermission
from backend.app.domain.usage.models import CostLog, UsageLog
from backend.app.domain.user.models import APIKey, User, UserMemory, UserSettings
from backend.app.domain.webhook.models import WebhookDelivery, WebhookEndpoint
from backend.app.infrastructure.storage.supabase_storage import storage_client
from backend.app.infrastructure.vector.qdrant_client import vector_db
from backend.app.services.erasure import (
    ErasurePurger,
    PurgeSpec,
    attempt_purge_jobs,
    enqueue_purge_tasks,
)
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

logger = structlog.get_logger(__name__)


class AccountService:
    def __init__(
        self,
        session: AsyncSession,
        vector_store=None,
        storage=None,
        session_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.session = session
        # Cross-store deletes (HLD: saga/reconciliation) are injected so tests
        # can substitute fakes — default to the live Qdrant/Supabase clients.
        self._vector_store = vector_store if vector_store is not None else vector_db
        self._storage = storage if storage is not None else storage_client
        # A separate unit of work for post-commit purge bookkeeping. Supplied by
        # the request dependency; omitted in session-scoped tests, where the
        # reconciliation sweep owns the result instead.
        self._session_factory = session_factory

    async def export_user_data(self, user_id: UUID) -> dict:
        """Fully portable GDPR export of the user's data (machines + humans)."""
        user = await self.session.get(User, user_id)
        if not user:
            raise ValueError("User not found")

        settings_row = await self.session.exec(
            select(UserSettings).where(UserSettings.user_id == user_id)
        )
        settings_row = settings_row.first()

        conversations = (await self.session.exec(
            select(Conversation).where(Conversation.user_id == user_id)
        )).all()
        conv_payload = []
        for conv in conversations:
            messages = (await self.session.exec(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc())
            )).all()
            conv_payload.append(
                {
                    "conversation_id": str(conv.id),
                    "title": conv.title,
                    "model": conv.model,
                    "created_at": conv.created_at.isoformat() if conv.created_at else None,
                    "messages": [
                        {
                            "role": m.role,
                            "content": m.content,
                            "model": m.model,
                            "citations": m.citations or [],
                            "feedback": m.user_feedback,
                            "created_at": m.created_at.isoformat() if m.created_at else None,
                        }
                        for m in messages
                    ],
                }
            )

        files = (await self.session.exec(
            select(File).where(File.user_id == user_id)
        )).all()

        memories = (await self.session.exec(
            select(UserMemory).where(UserMemory.user_id == user_id)
        )).all()

        # The local mirror is best-effort: mem0 can hold facts that never landed
        # in user_memories (write races, mirror outages, direct mem0 writes).
        # GDPR export must still include them, scoped to this authenticated user.
        mem0_memories: list[dict] = []
        try:
            from backend.app.services.memory.long_term import long_term_memory

            raw_mem0 = await long_term_memory.get_all(user_id, limit=100, all_pages=True)
            for item in raw_mem0:
                if not isinstance(item, dict):
                    continue
                item_user_id = item.get("user_id")
                if item_user_id is not None and str(item_user_id) != str(user_id):
                    continue
                content = item.get("memory") or item.get("content")
                if not content:
                    continue
                raw_metadata = item.get("metadata")
                metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
                mem0_memories.append(
                    {
                        "id": str(item.get("id") or item.get("memory_id") or ""),
                        "user_id": str(user_id),
                        "memory": content,
                        "category": item.get("category") or metadata.get("category"),
                        "created_at": item.get("created_at") or item.get("updated_at"),
                    }
                )
        except Exception as exc:
            logger.warning("mem0_account_export_failed", user_id=str(user_id), error=str(exc))

        # Canonical tiers are the system of record for new writes, so an export
        # that only read user_memories + mem0 would silently miss episodes,
        # learned procedures, working state and the audit trail.
        canonical_items = (await self.session.exec(
            select(MemoryItem).where(MemoryItem.user_id == user_id)
        )).all()
        canonical_episodes = (await self.session.exec(
            select(MemoryEpisode).where(MemoryEpisode.user_id == user_id)
        )).all()
        canonical_procedures = (await self.session.exec(
            select(MemoryProcedure).where(MemoryProcedure.user_id == user_id)
        )).all()
        canonical_working = (await self.session.exec(
            select(MemoryWorkingSet).where(MemoryWorkingSet.user_id == user_id)
        )).all()
        canonical_audit = (await self.session.exec(
            select(MemoryAuditLog)
            .where(MemoryAuditLog.user_id == user_id)
            .order_by(MemoryAuditLog.created_at.asc())
        )).all()

        api_keys = (await self.session.exec(
            select(APIKey).where(APIKey.user_id == user_id)
        )).all()

        usage = (await self.session.exec(
            select(UsageLog).where(UsageLog.user_id == user_id)
        )).all()

        return {
            "schema_version": "1.0",
            "exported_at": datetime.now(UTC).isoformat(),
            "user": {
                "id": str(user.id),
                "email": user.email,
                "username": user.username,
                "full_name": user.full_name,
                "role": user.role,
                "created_at": user.created_at.isoformat() if user.created_at else None,
            },
            "settings": {
                "default_model": settings_row.default_model if settings_row else None,
                "theme": settings_row.theme if settings_row else None,
                "language": settings_row.language if settings_row else None,
                "system_prompt_override": getattr(settings_row, "system_prompt_override", None),
                "memory_enabled": getattr(settings_row, "enable_memory", None),
                "tools_enabled": getattr(settings_row, "enable_tools", None),
            },
            "conversations": conv_payload,
            "files": [
                {
                    "id": str(f.id),
                    "filename": f.filename,
                    "original_filename": f.original_filename,
                    "file_type": f.file_type,
                    "size_bytes": f.size_bytes,
                    "status": f.status,
                    "created_at": f.created_at.isoformat() if f.created_at else None,
                }
                for f in files
            ],
            "memories": [
                {
                    "id": str(m.id),
                    "category": m.category,
                    "content": m.content,
                    "confidence": m.confidence,
                    "active": m.is_active,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in memories
            ],
            "mem0_memories": mem0_memories,
            "canonical_memory": {
                "semantic": [
                    {
                        "id": str(m.id),
                        "content": m.content,
                        "category": m.category,
                        "scope": m.scope,
                        "confidence": m.confidence,
                        "importance": m.importance,
                        "status": m.status,
                        "version": m.version,
                        "source_conversation_id": (
                            str(m.source_conversation_id) if m.source_conversation_id else None
                        ),
                        "provenance": m.provenance,
                        "expires_at": m.expires_at.isoformat() if m.expires_at else None,
                        "created_at": m.created_at.isoformat() if m.created_at else None,
                        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
                    }
                    for m in canonical_items
                ],
                "episodic": [
                    {
                        "id": str(e.id),
                        "conversation_id": str(e.conversation_id) if e.conversation_id else None,
                        "summary": e.summary,
                        "carried_state": e.carried_state,
                        "source_message_ids": e.source_message_ids,
                        "confidence": e.confidence,
                        "importance": e.importance,
                        "status": e.status,
                        "version": e.version,
                        "provenance": e.provenance,
                        "expires_at": e.expires_at.isoformat() if e.expires_at else None,
                        "created_at": e.created_at.isoformat() if e.created_at else None,
                    }
                    for e in canonical_episodes
                ],
                "procedural": [
                    {
                        "id": str(p.id),
                        "name": p.name,
                        "trigger": p.trigger,
                        "steps": p.steps,
                        "confidence": p.confidence,
                        "importance": p.importance,
                        "success_count": p.success_count,
                        "failure_count": p.failure_count,
                        "status": p.status,
                        "version": p.version,
                        "provenance": p.provenance,
                        "expires_at": p.expires_at.isoformat() if p.expires_at else None,
                        "created_at": p.created_at.isoformat() if p.created_at else None,
                    }
                    for p in canonical_procedures
                ],
                "working": [
                    {
                        "id": str(w.id),
                        "conversation_id": str(w.conversation_id),
                        "snapshot": w.snapshot,
                        "goal": w.goal,
                        "open_questions": w.open_questions,
                        "artifacts": w.artifacts,
                        "status": w.status,
                        "version": w.version,
                        "provenance": w.provenance,
                        "expires_at": w.expires_at.isoformat() if w.expires_at else None,
                        "created_at": w.created_at.isoformat() if w.created_at else None,
                    }
                    for w in canonical_working
                ],
                "audit": [
                    {
                        "id": str(a.id),
                        "action": a.action,
                        "target_kind": a.target_kind,
                        "target_id": str(a.target_id) if a.target_id else None,
                        "actor": a.actor,
                        "trace_id": a.trace_id,
                        "before": a.before,
                        "after": a.after,
                        "details": a.details,
                        "created_at": a.created_at.isoformat() if a.created_at else None,
                    }
                    for a in canonical_audit
                ],
            },
            "api_keys": [
                {
                    "provider": k.provider,
                    "key_preview": k.key_preview,
                    "label": k.label,
                    "active": k.is_active,
                }
                for k in api_keys
            ],
            "usage_summary": {
                "calls": len(usage),
                "total_tokens": sum(u.total_tokens for u in usage),
                "total_cost_usd": round(sum(u.cost_usd for u in usage), 6),
            },
        }

    async def delete_account(self, user_id: UUID) -> None:
        """Dependency-ordered erasure of every row owned by the user."""
        user = await self.session.get(User, user_id)
        if not user:
            raise ValueError("User not found")

        # Crossing the service boundary (HLD: saga/reconciliation): snapshot
        # every blob the user owns BEFORE the DB cascade deletes their rows.
        # The DB is the source of truth for the erasure; vector/storage cleanup
        # below is best-effort fail-open so an infrastructure outage can never
        # block right-to-erasure, and the reconciliation sweep retries stragglers.
        user_files = (await self.session.exec(
            select(File).where(File.user_id == user_id)
        )).all()
        storage_paths = [f.storage_path for f in user_files if f.storage_path]

        # 1. Conversations (handles branches, attachments, tool calls, messages,
        #    conversation-scoped files + chunks + usage in one cascade). The
        #    cascade is committed once at the end (``commit=False``) so a FK
        #    failure anywhere rolls the whole erasure back instead of leaving the
        #    account half-deleted with no row to retry from.
        conversations = (await self.session.exec(
            select(Conversation).where(Conversation.user_id == user_id)
        )).all()
        conv_repo = ConversationRepository(self.session)
        for conv in conversations:
            await conv_repo.delete(conv, commit=False)

        # 1b. User-owned projects. ``conversations.project_id`` references
        #     ``projects.id``, so this MUST follow the conversation cascade.
        await self.session.exec(delete(Project).where(Project.user_id == user_id))

        # 2. Remaining user-scoped files (conversation_id NULL) + their children.
        file_ids = select(File.id).where(File.user_id == user_id)
        await self.session.exec(delete(FileChunk).where(FileChunk.file_id.in_(file_ids)))
        await self.session.exec(delete(FileMetadata).where(FileMetadata.file_id.in_(file_ids)))
        await self.session.exec(delete(File).where(File.user_id == user_id))

        # 3. Tool rows (tool-call approval claims + permissions). ToolCalls are
        #    conversation-scoped (no user FK), so target them by conversation.
        conversation_ids = [c.id for c in conversations]
        await self.session.exec(delete(ToolCall).where(ToolCall.conversation_id.in_(conversation_ids)))
        await self.session.exec(delete(ToolPermission).where(ToolPermission.user_id == user_id))

        # 3b. Plans + artifacts the user owns. Conversation-scoped plans/artifacts
        #     were already removed by the conversation cascade above; these deletes
        #     clear everything else (e.g. orphaned/standalone artifacts) so the
        #     erasure is complete.
        await self.session.exec(delete(Plan).where(Plan.user_id == user_id))
        artifact_ids = select(Artifact.id).where(Artifact.user_id == user_id)
        await self.session.exec(delete(ArtifactVersion).where(ArtifactVersion.artifact_id.in_(artifact_ids)))
        await self.session.exec(delete(Artifact).where(Artifact.user_id == user_id))

        # 3c. Org-scoped hook policies referencing any org the user owned.
        org_ids = select(Organization.id).where(Organization.owner_id == user_id)
        await self.session.exec(delete(HookPolicy).where(HookPolicy.org_id.in_(org_ids)))

        # 4. Usage + cost + bandit-reward telemetry (all carry a live FK to
        #    users.id, so a row left behind blocks the final user delete).
        await self.session.exec(delete(UsageLog).where(UsageLog.user_id == user_id))
        await self.session.exec(delete(CostLog).where(CostLog.user_id == user_id))
        await self.session.exec(delete(BanditReward).where(BanditReward.user_id == user_id))

        # 5. Prompt templates + versions authored by the user.
        template_ids = select(PromptTemplate.id).where(PromptTemplate.user_id == user_id)
        await self.session.exec(delete(PromptVersion).where(PromptVersion.template_id.in_(template_ids)))
        await self.session.exec(delete(PromptVersion).where(PromptVersion.created_by == user_id))
        await self.session.exec(delete(PromptTemplate).where(PromptTemplate.user_id == user_id))

        # 6. User-scoped rows. Canonical memory tables carry live FKs to users.id
        #    and must be cleared before the user row; edges/outbox/audit reference
        #    the memory rows, so delete them first.
        await self.session.exec(delete(MemoryEdge).where(MemoryEdge.user_id == user_id))
        await self.session.exec(delete(MemoryAuditLog).where(MemoryAuditLog.user_id == user_id))
        await self.session.exec(
            delete(MemoryWriteOutbox).where(MemoryWriteOutbox.user_id == user_id)
        )
        await self.session.exec(
            delete(MemoryWorkingSet).where(MemoryWorkingSet.user_id == user_id)
        )
        await self.session.exec(
            delete(MemoryProcedure).where(MemoryProcedure.user_id == user_id)
        )
        await self.session.exec(delete(MemoryEpisode).where(MemoryEpisode.user_id == user_id))
        await self.session.exec(delete(MemoryItem).where(MemoryItem.user_id == user_id))
        await self.session.exec(delete(UserMemory).where(UserMemory.user_id == user_id))
        await self.session.exec(delete(APIKey).where(APIKey.user_id == user_id))
        await self.session.exec(delete(UserSettings).where(UserSettings.user_id == user_id))

        # 7. Webhooks (deliveries first — FK → endpoint).
        endpoint_ids = select(WebhookEndpoint.id).where(WebhookEndpoint.user_id == user_id)
        await self.session.exec(delete(WebhookDelivery).where(WebhookDelivery.endpoint_id.in_(endpoint_ids)))
        await self.session.exec(delete(WebhookEndpoint).where(WebhookEndpoint.user_id == user_id))

        # 8. Shares owned by the user.
        await self.session.exec(delete(ConversationShare).where(ConversationShare.created_by == user_id))

        # 9. Organizations. Remove ONLY the user's own membership rows -- an org
        #    the user merely belongs to must keep its other members. Separately,
        #    any org the user OWNS is deleted whole below, so every membership of
        #    an owned org must go first (live FKs are NO ACTION). The previous
        #    version deleted every member of every org the user belonged to,
        #    silently erasing co-members' memberships.
        owner_org_ids = select(Organization.id).where(Organization.owner_id == user_id)
        await self.session.exec(
            delete(OrganizationMember).where(
                (OrganizationMember.user_id == user_id)
                | (OrganizationMember.organization_id.in_(owner_org_ids))
            )
        )
        await self.session.exec(
            delete(OrganizationInvite).where(
                (OrganizationInvite.invited_by == user_id) | (OrganizationInvite.organization_id.in_(owner_org_ids))
            )
        )
        await self.session.exec(delete(Organization).where(Organization.owner_id == user_id))

        # 10. The user row itself, plus the durable record of the cross-store
        #     purges this erasure owes. Both are in this one transaction: the DB
        #     is authoritative, and a committed erasure must not lose the tasks
        #     that remove the copies it cannot reach transactionally.
        purge_specs = [
            PurgeSpec(kind="vector_user", user_id=user_id),
            PurgeSpec(kind="mem0", user_id=user_id),
            *[
                PurgeSpec(kind="storage", user_id=user_id, target=path)
                for path in storage_paths
            ],
        ]
        purge_task_ids = await enqueue_purge_tasks(self.session, purge_specs)
        await self.session.delete(user)
        await self.session.commit()

        # 11. Cross-store erasure now runs *after* the commit, so a rollback can
        #     never leave a store erased for an account that still exists. The
        #     durable task rows cover the case where this best-effort attempt
        #     dies with the process; the periodic reconciliation sweep retries
        #     whatever is not marked succeeded.
        await attempt_purge_jobs(
            self._session_factory,
            purge_specs,
            purge_task_ids,
            purger=ErasurePurger(
                vector_store=self._vector_store, storage=self._storage
            ),
        )

        logger.info("account_deleted", user_id=str(user_id))

    async def export_as_json_bytes(self, user_id: UUID) -> bytes:
        payload = await self.export_user_data(user_id)
        return json.dumps(payload, indent=2, default=str).encode("utf-8")
