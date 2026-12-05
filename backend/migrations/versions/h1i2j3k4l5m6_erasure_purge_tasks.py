"""durable cross-store erasure purge tasks

Revision ID: h1i2j3k4l5m6
Revises: g0h1i2j3k4l5
Create Date: 2026-12-05

GDPR account erasure and conversation deletion are atomic in Postgres, but the
vector index, object storage and Mem0 are separate stores. Purging them before
the DB commit meant a later rollback could leave those stores erased for data
that still existed; purging only after the commit meant a crash in between left
copies behind with nothing that remembered to remove them.

This revision adds the durable queue of purges owed by an erasure. Rows are
written in the same transaction as the DB deletion (so the two cannot diverge),
then attempted immediately after the commit. A periodic sweep retries any row
still pending.

``user_id`` deliberately has no foreign key: the task must outlive the user,
file and conversation rows it refers to.

Index names are the exact ``ix_<table>_<column>`` form SQLModel derives from
``index=True``; autogenerate reports permanent drift for any other name.

downgrade(): intentional NO-OP (forward-only). Never drops queued erasure work.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "h1i2j3k4l5m6"
down_revision: Union[str, None] = "g0h1i2j3k4l5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UQ_IDEMPOTENCY = "uq_erasure_purge_tasks_idempotency"


def upgrade() -> None:
    # Each statement goes out alone: asyncpg rejects a multi-statement string.
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS erasure_purge_tasks (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL,
            kind VARCHAR NOT NULL,
            target VARCHAR,
            idempotency_key VARCHAR NOT NULL,
            status VARCHAR NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            available_at TIMESTAMP WITHOUT TIME ZONE NOT NULL
                DEFAULT (now() AT TIME ZONE 'utc'),
            last_error TEXT,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL
                DEFAULT (now() AT TIME ZONE 'utc'),
            finished_at TIMESTAMP WITHOUT TIME ZONE,
            CONSTRAINT {_UQ_IDEMPOTENCY} UNIQUE (idempotency_key)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_erasure_purge_tasks_id "
        "ON erasure_purge_tasks (id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_erasure_purge_tasks_user_id "
        "ON erasure_purge_tasks (user_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_erasure_purge_tasks_kind "
        "ON erasure_purge_tasks (kind)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_erasure_purge_tasks_target "
        "ON erasure_purge_tasks (target)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_erasure_purge_tasks_status "
        "ON erasure_purge_tasks (status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_erasure_purge_tasks_available_at "
        "ON erasure_purge_tasks (available_at)"
    )


def downgrade() -> None:
    """No-op by design: forward-only. Never drops queued erasure work.

    Dropping the table would discard purges that have not been delivered yet,
    which is exactly the data-leak this table exists to prevent. Recovery is a
    forward migration, not a rollback.
    """
    pass
