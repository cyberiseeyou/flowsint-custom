"""suggestion reviews: persisted investigator decisions

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "suggestion_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("suggestion_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["decided_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sketch_id", "suggestion_key",
                            name="uq_suggestion_reviews_sketch_key"),
    )
    op.create_index("idx_suggestion_reviews_sketch_id",
                    "suggestion_reviews", ["sketch_id"])


def downgrade() -> None:
    op.drop_index("idx_suggestion_reviews_sketch_id",
                  table_name="suggestion_reviews")
    op.drop_table("suggestion_reviews")
