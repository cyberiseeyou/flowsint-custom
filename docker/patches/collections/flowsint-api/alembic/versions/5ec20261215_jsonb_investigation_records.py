"""JSON -> JSONB for queried investigation-record columns.

Revision ID: 5ec20261215
Revises: i3a1b2c3d4e5
Create Date: 2026-12-15

These columns hold structured payloads the API filters and
aggregates on (audit details, job targets/outcome, observation
values, merge evidence, contradiction verdicts). Plain JSON
re-parses on every read and cannot use GIN indexes; JSONB stores
the parsed form. models.py declares the matching
JSON().with_variant(JSONB, "postgresql") types, so non-Postgres
dialects (SQLite tests) keep plain JSON and this migration is a
no-op there.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "5ec20261215"
down_revision: Union[str, None] = "i3a1b2c3d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = [
    ("audit_events", "details"),
    ("enrichment_jobs", "target_node_uuids"),
    ("enrichment_jobs", "outcome"),
    ("observations", "value_json"),
    ("merge_candidates", "matching_identifiers"),
    ("contradiction_reviews", "verdict"),
]


def upgrade() -> None:
    """Convert the named columns to JSONB on PostgreSQL."""
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, column in _COLUMNS:
        op.alter_column(
            table,
            column,
            type_=postgresql.JSONB(),
            postgresql_using=f"{column}::jsonb",
        )


def downgrade() -> None:
    """Convert the named columns back to plain JSON on PostgreSQL."""
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, column in _COLUMNS:
        op.alter_column(
            table,
            column,
            type_=sa.JSON(),
            postgresql_using=f"{column}::json",
        )
