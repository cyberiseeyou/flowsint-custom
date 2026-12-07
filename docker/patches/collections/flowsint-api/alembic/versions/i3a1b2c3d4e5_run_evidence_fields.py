"""run evidence fields: source_urls, payload_ref, outcome

Automatic per-run evidence (Track I3) stores every source URL
the run consulted, a reference to the raw payload (scan id /
record Document uuid), and the structured run outcome (status,
counts, sources checked/unchecked, gate scorecard). Existing
rows keep NULLs; the enrichment_job_id index backs the
one-record-per-job idempotency lookup.

Revision ID: i3a1b2c3d4e5
Revises: a7b8c9d0e1f2
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "i3a1b2c3d4e5"
down_revision: Union[str, None] = "i2a3b4c5d6e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "evidence_records",
        sa.Column(
            "source_urls",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "evidence_records",
        sa.Column("payload_ref", sa.Text(), nullable=True),
    )
    op.add_column(
        "evidence_records",
        sa.Column(
            "outcome",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_index(
        "idx_evidence_records_enrichment_job_id",
        "evidence_records",
        ["enrichment_job_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_evidence_records_enrichment_job_id",
        table_name="evidence_records",
    )
    op.drop_column("evidence_records", "outcome")
    op.drop_column("evidence_records", "payload_ref")
    op.drop_column("evidence_records", "source_urls")
