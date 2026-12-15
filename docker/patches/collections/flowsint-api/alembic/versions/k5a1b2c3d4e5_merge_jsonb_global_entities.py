"""Merge JSONB and global-entities heads.

Revision ID: k5a1b2c3d4e5
Revises: 5ec20261215, j4b1c2d3e4f5
Create Date: 2026-12-15

Integration fix: the security track (5ec20261215, JSON -> JSONB)
and the backend track (j4b1c2d3e4f5, global entities /
watchlists / investigation members) both branched from
i3a1b2c3d4e5, leaving two alembic heads and making
``alembic upgrade head`` ambiguous. The two branches touch
disjoint tables/columns, so this merge revision is a no-op
join: it only restores a single head. Downgrading past it
splits back to the two branch heads; downgrade to a named
branch revision (5ec20261215 or j4b1c2d3e4f5) explicitly.
"""
from typing import Sequence, Union

revision: str = "k5a1b2c3d4e5"
down_revision: Union[str, Sequence[str], None] = (
    "5ec20261215",
    "j4b1c2d3e4f5",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Join the two heads; no schema change (disjoint branches)."""
    pass


def downgrade() -> None:
    """Split back to the two branch heads; no schema change."""
    pass
