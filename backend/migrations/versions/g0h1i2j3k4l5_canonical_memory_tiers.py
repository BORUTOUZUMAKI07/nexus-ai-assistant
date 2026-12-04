"""canonical memory tiers, edges, outbox, and audit log

Revision ID: g0h1i2j3k4l5
Revises: f9a0b1c2d3e4
Create Date: 2026-12-04

The existing ``user_memories`` table is the compatibility read model for the
settings UI. This revision adds the system of record for the four memory tiers
so episodic, procedural and working memory stop being transient prompt strings:

* ``memory_items``      — semantic facts with provenance and idempotency
* ``memory_episodes``   — durable compaction summaries and carried state
* ``memory_procedures`` — learned workflows with success/failure counters
* ``memory_working_sets`` — compiled per-conversation working state
* ``memory_edges``      — typed relationships between memory records
* ``memory_write_outbox`` — durable mutation queue for projections/audit
* ``memory_audit_log``  — immutable before/after mutation history

All DDL is additive and idempotent. Downgrade is a documented no-op: memory
history is the user's data, and recovery is a forward migration, never a
destructive rollback.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "g0h1i2j3k4l5"
down_revision: Union[str, None] = "f9a0b1c2d3e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UQ_MEMORY_ITEMS_IDEMPOTENCY = "uq_memory_items_idempotency"
_UQ_MEMORY_EPISODES_IDEMPOTENCY = "uq_memory_episodes_idempotency"
_UQ_MEMORY_PROCEDURES_IDEMPOTENCY = "uq_memory_procedures_idempotency"
_UQ_MEMORY_PROCEDURES_USER_NAME = "uq_memory_procedures_user_name"
_UQ_MEMORY_WORKING_SETS_USER_CONVERSATION = "uq_memory_working_sets_user_conversation"
_UQ_MEMORY_EDGES_IDENTITY = "uq_memory_edges_identity"
_UQ_MEMORY_WRITE_OUTBOX_IDEMPOTENCY = "uq_memory_write_outbox_idempotency"

_UPDATED_AT_DEFAULT = "(now() AT TIME ZONE 'utc')"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_items (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            content TEXT NOT NULL,
            category VARCHAR NOT NULL DEFAULT 'fact',
            provenance JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            confidence FLOAT NOT NULL DEFAULT 0.7,
            importance FLOAT NOT NULL DEFAULT 0.5,
            status VARCHAR NOT NULL DEFAULT 'active',
            version INTEGER NOT NULL DEFAULT 1,
            scope VARCHAR NOT NULL DEFAULT 'user',
            source_conversation_id UUID,
            mem0_id VARCHAR,
            idempotency_key VARCHAR NOT NULL,
            superseded_by UUID,
            expires_at TIMESTAMP WITHOUT TIME ZONE,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            CONSTRAINT {_UQ_MEMORY_ITEMS_IDEMPOTENCY} UNIQUE (user_id, idempotency_key)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_items_user_id ON memory_items (user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_items_category ON memory_items (category)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_items_status ON memory_items (status)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_items_scope ON memory_items (scope)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_items_source_conversation_id "
        "ON memory_items (source_conversation_id)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_items_mem0_id ON memory_items (mem0_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_items_idempotency_key "
        "ON memory_items (idempotency_key)"
    )

    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_episodes (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            conversation_id UUID,
            summary TEXT NOT NULL,
            carried_state JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            source_message_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            span_start TIMESTAMP WITHOUT TIME ZONE,
            span_end TIMESTAMP WITHOUT TIME ZONE,
            provenance JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            confidence FLOAT NOT NULL DEFAULT 0.7,
            importance FLOAT NOT NULL DEFAULT 0.5,
            status VARCHAR NOT NULL DEFAULT 'active',
            version INTEGER NOT NULL DEFAULT 1,
            idempotency_key VARCHAR NOT NULL,
            expires_at TIMESTAMP WITHOUT TIME ZONE,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            CONSTRAINT {_UQ_MEMORY_EPISODES_IDEMPOTENCY} UNIQUE (user_id, idempotency_key)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_episodes_user_id ON memory_episodes (user_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_episodes_conversation_id "
        "ON memory_episodes (conversation_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_episodes_status ON memory_episodes (status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_episodes_idempotency_key "
        "ON memory_episodes (idempotency_key)"
    )

    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_procedures (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            name VARCHAR NOT NULL,
            trigger TEXT NOT NULL DEFAULT '',
            steps JSONB NOT NULL DEFAULT '[]'::jsonb,
            provenance JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            confidence FLOAT NOT NULL DEFAULT 0.7,
            importance FLOAT NOT NULL DEFAULT 0.5,
            success_count INTEGER NOT NULL DEFAULT 0,
            failure_count INTEGER NOT NULL DEFAULT 0,
            status VARCHAR NOT NULL DEFAULT 'active',
            version INTEGER NOT NULL DEFAULT 1,
            idempotency_key VARCHAR NOT NULL,
            expires_at TIMESTAMP WITHOUT TIME ZONE,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            CONSTRAINT {_UQ_MEMORY_PROCEDURES_IDEMPOTENCY} UNIQUE (user_id, idempotency_key),
            CONSTRAINT {_UQ_MEMORY_PROCEDURES_USER_NAME} UNIQUE (user_id, name)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_procedures_user_id "
        "ON memory_procedures (user_id)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_procedures_name ON memory_procedures (name)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_procedures_status ON memory_procedures (status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_procedures_idempotency_key "
        "ON memory_procedures (idempotency_key)"
    )

    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_working_sets (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            conversation_id UUID NOT NULL,
            snapshot JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            goal TEXT,
            open_questions JSONB NOT NULL DEFAULT '[]'::jsonb,
            artifacts JSONB NOT NULL DEFAULT '[]'::jsonb,
            provenance JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            status VARCHAR NOT NULL DEFAULT 'active',
            version INTEGER NOT NULL DEFAULT 1,
            idempotency_key VARCHAR NOT NULL DEFAULT '',
            expires_at TIMESTAMP WITHOUT TIME ZONE,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            CONSTRAINT {_UQ_MEMORY_WORKING_SETS_USER_CONVERSATION}
                UNIQUE (user_id, conversation_id)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_working_sets_user_id "
        "ON memory_working_sets (user_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_working_sets_conversation_id "
        "ON memory_working_sets (conversation_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_working_sets_status "
        "ON memory_working_sets (status)"
    )
    # A database that ran an earlier revision of this migration already has the
    # table but not the idempotency column; keep the revision replayable.
    op.execute(
        "ALTER TABLE memory_working_sets "
        "ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR NOT NULL DEFAULT ''"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_working_sets_idempotency_key "
        "ON memory_working_sets (idempotency_key)"
    )

    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_edges (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            from_kind VARCHAR NOT NULL,
            from_id UUID NOT NULL,
            to_kind VARCHAR NOT NULL,
            to_id UUID NOT NULL,
            relation VARCHAR NOT NULL,
            weight FLOAT NOT NULL DEFAULT 1.0,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            CONSTRAINT {_UQ_MEMORY_EDGES_IDENTITY}
                UNIQUE (user_id, from_kind, from_id, to_kind, to_id, relation)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_edges_user_id ON memory_edges (user_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_edges_from_kind ON memory_edges (from_kind)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_edges_from_id ON memory_edges (from_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_edges_to_kind ON memory_edges (to_kind)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_edges_to_id ON memory_edges (to_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_memory_edges_relation ON memory_edges (relation)")

    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_write_outbox (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            operation VARCHAR NOT NULL,
            target_kind VARCHAR NOT NULL,
            target_id UUID,
            payload JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            idempotency_key VARCHAR NOT NULL,
            status VARCHAR NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            available_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            locked_at TIMESTAMP WITHOUT TIME ZONE,
            last_error TEXT,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT},
            finished_at TIMESTAMP WITHOUT TIME ZONE,
            CONSTRAINT {_UQ_MEMORY_WRITE_OUTBOX_IDEMPOTENCY}
                UNIQUE (user_id, idempotency_key)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_user_id "
        "ON memory_write_outbox (user_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_operation "
        "ON memory_write_outbox (operation)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_target_kind "
        "ON memory_write_outbox (target_kind)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_target_id "
        "ON memory_write_outbox (target_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_idempotency_key "
        "ON memory_write_outbox (idempotency_key)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_status "
        "ON memory_write_outbox (status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_write_outbox_available_at "
        "ON memory_write_outbox (available_at)"
    )

    op.execute(f"""
        CREATE TABLE IF NOT EXISTS memory_audit_log (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id),
            action VARCHAR NOT NULL,
            target_kind VARCHAR NOT NULL,
            target_id UUID,
            actor VARCHAR NOT NULL DEFAULT 'system',
            trace_id VARCHAR,
            before JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            after JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            details JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT {_UPDATED_AT_DEFAULT}
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_audit_log_user_id "
        "ON memory_audit_log (user_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_audit_log_action ON memory_audit_log (action)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_audit_log_target_kind "
        "ON memory_audit_log (target_kind)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_audit_log_target_id "
        "ON memory_audit_log (target_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_audit_log_trace_id "
        "ON memory_audit_log (trace_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memory_audit_log_created_at "
        "ON memory_audit_log (created_at)"
    )


def downgrade() -> None:
    """No-op by design: forward-only.

    These tables hold the user's durable memory history. A downgrade that
    removed them would destroy evidence the product promises to explain, so
    recovery is a forward migration rather than a rollback.
    """
    pass
