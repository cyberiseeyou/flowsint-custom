"""Add custom-type inheritance (base_type) and visibility scope.

Custom types gain an optional code base type they extend (enricher
inheritance via semantic projection) and a visibility scope:
``private`` (owner only, the pre-existing behavior for current
rows) or ``shared`` (visible to every user, including the AI
service account). New types default to ``shared`` at the API
layer; this migration keeps existing rows private.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, None] = "f1c0nd202612"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add base_type and visibility columns to custom_types."""
    op.add_column(
        "custom_types", sa.Column("base_type", sa.String(), nullable=True)
    )
    op.add_column(
        "custom_types",
        sa.Column(
            "visibility",
            sa.String(),
            nullable=False,
            server_default="private",
        ),
    )
    op.create_index(
        "idx_custom_types_visibility", "custom_types", ["visibility"]
    )


def downgrade() -> None:
    """Drop the inheritance/scope columns."""
    op.drop_index("idx_custom_types_visibility", table_name="custom_types")
    op.drop_column("custom_types", "visibility")
    op.drop_column("custom_types", "base_type")
