"""contradiction reviews: persisted AI verdicts and resolutions

Revision ID: d4e5f6a7b8c9
Revises: c7d1e2f3a4b5
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, None] = "c7d1e2f3a4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "contradiction_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("contradiction_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("verdict", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("resolved_action", sa.String(), nullable=True),
        sa.Column("resolved_value", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.Uuid(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["resolved_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sketch_id", "contradiction_key",
                            name="uq_contradiction_reviews_sketch_key"),
    )
    op.create_index("idx_contradiction_reviews_sketch_id",
                    "contradiction_reviews", ["sketch_id"])


def downgrade() -> None:
    op.drop_index("idx_contradiction_reviews_sketch_id",
                  table_name="contradiction_reviews")
    op.drop_table("contradiction_reviews")
