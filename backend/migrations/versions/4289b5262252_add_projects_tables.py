"""add projects tables

Revision ID: 4289b5262252
Revises: d4e5f6a7b8c9
Create Date: 2026-10-14 21:46:55.970920
"""

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "4289b5262252"
down_revision: Union[str, None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent by design. The root revision (0001_initial_schema) applies
    # `SQLModel.metadata.create_all`, which builds the *current* model schema --
    # so on a fresh database `projects` and `conversations.project_id` already
    # exist by the time this revision runs, and an unconditional create_table
    # raised `DuplicateTableError: relation "projects" already exists`. That
    # made `alembic upgrade head` impossible on a fresh database, which is how
    # the deployed schema drifted: nothing could be provisioned or repaired by
    # migrations at all. Every revision after 0001 is written to tolerate the
    # create_all schema; this one was not.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    columns = {c["name"] for c in inspector.get_columns("conversations")}

    if "projects" not in tables:
        op.create_table(
            "projects",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
            sa.Column("description", sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_projects_id"), "projects", ["id"], unique=False)
        op.create_index(op.f("ix_projects_user_id"), "projects", ["user_id"], unique=False)

    if "project_id" not in columns:
        op.add_column("conversations", sa.Column("project_id", sa.Uuid(), nullable=True))
        op.create_index(op.f("ix_conversations_project_id"), "conversations", ["project_id"], unique=False)
        op.create_foreign_key(None, "conversations", "projects", ["project_id"], ["id"])


def downgrade() -> None:
    """No-op by design: projects and conversations.project_id hold user data.

    Dropping either on a rollback is irreversible, and later revisions build on
    them. Restore service with a forward migration instead of deleting the
    tables a downgrade cannot recreate faithfully.
    """
