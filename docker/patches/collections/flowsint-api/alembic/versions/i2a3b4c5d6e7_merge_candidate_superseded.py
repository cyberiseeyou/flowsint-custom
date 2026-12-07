"""Merge candidate SUPERSEDED status (Track I2).

Adds the ``superseded`` value to the ``mergecandidatestatus``
PostgreSQL enum. A candidate is superseded when a sibling
merge removed one of its nodes, so the pair can never
execute; closing it keeps the review queue free of dead
candidates (settled-pair carryover).

Revision ID: i2a3b4c5d6e7
Revises: a7b8c9d0e1f2
"""
from typing import Sequence, Union

from alembic import op

revision: str = "i2a3b4c5d6e7"
down_revision: Union[str, None] = "a7b8c9d0e1f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the superseded enum value (autocommit: PG requirement)."""
    with op.get_context().autocommit_block():
        op.execute(
            "ALTER TYPE mergecandidatestatus "
            "ADD VALUE IF NOT EXISTS 'superseded'"
        )


def downgrade() -> None:
    """Enum values cannot be removed in PostgreSQL; no-op."""
    pass
