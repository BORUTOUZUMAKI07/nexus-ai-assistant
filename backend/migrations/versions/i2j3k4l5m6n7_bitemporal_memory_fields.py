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
    """Add bitemporal columns and indexes, skipping anything already present.

    ``z1a2b3c4d5e6`` reconciles the database against the *current* model
    metadata, so on a database built from scratch it has already added these
    columns by the time this revision runs (it runs earlier in the chain). A
    live database that predates that reconciliation does not have them. Both
    shapes are valid, so every operation here is guarded instead of assuming
    the columns are absent -- an unconditional ADD COLUMN aborts the whole
    upgrade on the fresh-database path.
    """
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    for table, default_source in _TABLES:
        if table not in existing_tables:
            # ``g0h1i2j3k4l5`` creates the tier tables; a database that has not
            # reached it has nothing to alter here.
            continue

        present_columns = {column["name"] for column in inspector.get_columns(table)}
        wanted_columns = [
            sa.Column("valid_from", sa.DateTime(), nullable=True),
            sa.Column("valid_to", sa.DateTime(), nullable=True),
            sa.Column(
                "source_type",
                sa.String(),
                nullable=False,
                server_default=default_source,
            ),
            sa.Column("observed_at", sa.DateTime(), nullable=True),
        ]
        for column in wanted_columns:
            if column.name not in present_columns:
                op.add_column(table, column)

        present_indexes = {
            index["name"] for index in inspector.get_indexes(table) if index.get("name")
        }
        for column_name in ("valid_from", "valid_to", "source_type"):
            index_name = f"ix_{table}_{column_name}"
            if index_name not in present_indexes:
                op.create_index(index_name, table, [column_name], unique=False)


def downgrade() -> None:
    """No-op by design: validity windows are memory history, not schema state.

    Dropping ``valid_from``/``valid_to``/``observed_at`` on a rollback would
    erase when each memory was true and where it came from, which the product
    promises to explain and which cannot be reconstructed. Recovery is a forward
    migration; this function only lets Alembic move its stamp.
    """
