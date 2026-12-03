"""flow step conditions and stable step ids

Revision ID: f1c0nd202612
Revises: f1a2b3c4d5e6
Create Date: 2026-12-02

Adds the conditional-recipe columns on
``flow_step_executions``: ``flow_step_id`` (the stable step
UUID from the flow schema, so execution history survives
step renames), ``step_label`` (display name snapshotted at
run time), and ``condition_summary`` (the step's condition
evaluation — per-condition passed/filtered counts with
machine skip reasons, plus the If-track route for condition
steps).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "f1c0nd202612"
down_revision: Union[str, None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "flow_step_executions",
        sa.Column("flow_step_id", sa.String(), nullable=True),
    )
    op.add_column(
        "flow_step_executions",
        sa.Column("step_label", sa.Text(), nullable=True),
    )
    op.add_column(
        "flow_step_executions",
        sa.Column(
            "condition_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_flow_step_executions_flow_step_id",
        "flow_step_executions",
        ["flow_step_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_flow_step_executions_flow_step_id",
        table_name="flow_step_executions",
    )
    op.drop_column("flow_step_executions", "condition_summary")
    op.drop_column("flow_step_executions", "step_label")
    op.drop_column("flow_step_executions", "flow_step_id")
