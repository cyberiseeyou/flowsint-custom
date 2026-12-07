"""scope evidence and relationship classifications to a sketch

Revision ID: b41d2a6c9f10
Revises: e7a16f3a6aa0
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b41d2a6c9f10"
down_revision: Union[str, None] = "e7a16f3a6aa0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable during migration so pre-existing records are not destroyed.
    # Legacy rows with NULL sketch_id are intentionally hidden from
    # sketch-scoped APIs until an administrator assigns their owning sketch.
    op.add_column(
        "evidence_records",
        sa.Column("sketch_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_evidence_records_sketch_id",
        "evidence_records",
        "sketches",
        ["sketch_id"],
        ["id"],
        onupdate="CASCADE",
        ondelete="CASCADE",
    )
    op.create_index(
        "idx_evidence_records_sketch_id", "evidence_records", ["sketch_id"]
    )

    op.add_column(
        "relationship_classifications",
        sa.Column("sketch_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_relationship_classifications_sketch_id",
        "relationship_classifications",
        "sketches",
        ["sketch_id"],
        ["id"],
        onupdate="CASCADE",
        ondelete="CASCADE",
    )
    op.drop_constraint(
        "uq_relationship_classification_uuid",
        "relationship_classifications",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_relationship_classification_sketch_uuid",
        "relationship_classifications",
        ["sketch_id", "relationship_uuid"],
    )
    op.create_index(
        "idx_relationship_classifications_sketch_id",
        "relationship_classifications",
        ["sketch_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_relationship_classifications_sketch_id",
        table_name="relationship_classifications",
    )
    op.drop_constraint(
        "uq_relationship_classification_sketch_uuid",
        "relationship_classifications",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_relationship_classification_uuid",
        "relationship_classifications",
        ["relationship_uuid"],
    )
    op.drop_constraint(
        "fk_relationship_classifications_sketch_id",
        "relationship_classifications",
        type_="foreignkey",
    )
    op.drop_column("relationship_classifications", "sketch_id")

    op.drop_index("idx_evidence_records_sketch_id", table_name="evidence_records")
    op.drop_constraint(
        "fk_evidence_records_sketch_id", "evidence_records", type_="foreignkey"
    )
    op.drop_column("evidence_records", "sketch_id")
