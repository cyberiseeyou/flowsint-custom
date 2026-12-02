"""candidate exclusions (wrong-person remediation)

Revision ID: c8d9e0f1a2b3
Revises: b7c8d9e0f1a2
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "c8d9e0f1a2b3"
down_revision: Union[str, None] = "b7c8d9e0f1a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "candidate_exclusions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column(
            "fingerprint",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("node_uuid", sa.String(length=64), nullable=True),
        sa.Column(
            "snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("excluded_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["excluded_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_candidate_exclusions_sketch_id",
                    "candidate_exclusions", ["sketch_id"])
    op.create_index("idx_candidate_exclusions_status",
                    "candidate_exclusions", ["status"])


def downgrade() -> None:
    op.drop_index("idx_candidate_exclusions_status",
                  table_name="candidate_exclusions")
    op.drop_index("idx_candidate_exclusions_sketch_id",
                  table_name="candidate_exclusions")
    op.drop_table("candidate_exclusions")
