"""Undo action records for graph edits (Ctrl+Z).

Revision ID: f1a2b3c4d5e6
Revises: d9e0f1a2b3c4
Create Date: 2026-12-02

Adds ``undo_actions``: one row per undoable investigator graph edit
(node/edge delete, node/edge property edit, UI merge, merge
execution, wrong-person exclusion) holding the restore payload
captured before the edit. See ``UndoAction`` in
``flowsint_core.core.models`` and ``undo_service``.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, None] = "e0f1a2b3c4d5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the undo_actions table and its indexes."""
    op.create_table(
        "undo_actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=48), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column(
            "state", sa.String(length=16), nullable=False, server_default="done"
        ),
        sa.Column(
            "payload",
            sa.JSON().with_variant(JSONB, "postgresql"),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("undone_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["sketch_id"], ["sketches.id"],
            onupdate="CASCADE", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["profiles.id"],
            onupdate="CASCADE", ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["undone_by"], ["profiles.id"],
            onupdate="CASCADE", ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_undo_actions_sketch_id", "undo_actions", ["sketch_id"]
    )
    op.create_index(
        "idx_undo_actions_sketch_state", "undo_actions",
        ["sketch_id", "state"],
    )
    op.create_index(
        "idx_undo_actions_created_at", "undo_actions", ["created_at"]
    )


def downgrade() -> None:
    """Drop the undo_actions table."""
    op.drop_index("idx_undo_actions_created_at", table_name="undo_actions")
    op.drop_index("idx_undo_actions_sketch_state", table_name="undo_actions")
    op.drop_index("idx_undo_actions_sketch_id", table_name="undo_actions")
    op.drop_table("undo_actions")
