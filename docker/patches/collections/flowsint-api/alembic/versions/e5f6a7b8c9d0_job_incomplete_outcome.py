"""enrichment jobs: incomplete status + structured outcome

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # INCOMPLETE: the run executed but could not check every
    # applicable source because prerequisite enrichers have not run
    # yet (e.g. photo collection before any email exists). Stored
    # enum values are member names, matching c7d1e2f3a4b5.
    # ADD VALUE cannot run inside a transaction block on older
    # PostgreSQL, so use an autocommit block.
    with op.get_context().autocommit_block():
        op.execute(
            "ALTER TYPE enrichmentjobstatus "
            "ADD VALUE IF NOT EXISTS 'INCOMPLETE'"
        )
    op.add_column(
        "enrichment_jobs",
        sa.Column("outcome", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("enrichment_jobs", "outcome")
    # PostgreSQL cannot drop a single enum value; recreate the type
    # without INCOMPLETE. Rows still carrying INCOMPLETE are mapped
    # to FAILED first so the cast cannot fail.
    op.execute(
        "UPDATE enrichment_jobs SET status = 'FAILED' "
        "WHERE status = 'INCOMPLETE'"
    )
    op.execute(
        "ALTER TYPE enrichmentjobstatus RENAME TO enrichmentjobstatus_old"
    )
    op.execute(
        "CREATE TYPE enrichmentjobstatus AS ENUM "
        "('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')"
    )
    op.execute(
        "ALTER TABLE enrichment_jobs ALTER COLUMN status "
        "TYPE enrichmentjobstatus "
        "USING status::text::enrichmentjobstatus"
    )
    op.execute("DROP TYPE enrichmentjobstatus_old")
