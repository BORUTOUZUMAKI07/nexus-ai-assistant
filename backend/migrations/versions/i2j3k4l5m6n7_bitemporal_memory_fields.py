"""add bitemporal fields to memory tables

Revision ID: i2j3k4l5m6n7
Revises: h1i2j3k4l5m6
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "i2j3k4l5m6n7"
down_revision: Union[str, None] = "h1i2j3k4l5m6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = [
    ("memory_items", "user"),
    ("memory_episodes", "system"),
    ("memory_procedures", "system"),
    ("memory_working_sets", "system"),
]


def upgrade() -> None:
    for table, default_source in _TABLES:
        op.add_column(table, sa.Column("valid_from", sa.DateTime(), nullable=True))
        op.add_column(table, sa.Column("valid_to", sa.DateTime(), nullable=True))
        op.add_column(table, sa.Column("source_type", sa.String(), nullable=False, server_default=default_source))
        op.add_column(table, sa.Column("observed_at", sa.DateTime(), nullable=True))
        op.create_index(f"ix_{table}_valid_from", table, ["valid_from"], unique=False)
        op.create_index(f"ix_{table}_valid_to", table, ["valid_to"], unique=False)
        op.create_index(f"ix_{table}_source_type", table, ["source_type"], unique=False)


def downgrade() -> None:
    """No-op by design: validity windows are memory history, not schema state.

    Dropping ``valid_from``/``valid_to``/``observed_at`` on a rollback would
    erase when each memory was true and where it came from, which the product
    promises to explain and which cannot be reconstructed. Recovery is a forward
    migration; this function only lets Alembic move its stamp.
    """
