"""flow per-step input caps and cap-skip records

Revision ID: e0f1a2b3c4d5
Revises: d9e0f1a2b3c4
Create Date: 2026-12-02

Adds the fan-out cap columns: ``flows.max_step_inputs`` (the
per-flow setting; NULL = env/default 200, 0 = unlimited), the
effective-cap snapshot on ``flow_executions``, and the
cap-skipped input record on ``flow_step_executions``.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "e0f1a2b3c4d5"
down_revision: Union[str, None] = "d9e0f1a2b3c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "flows", sa.Column("max_step_inputs", sa.Integer(), nullable=True)
    )
    op.add_column(
        "flow_executions",
        sa.Column("max_step_inputs", sa.Integer(), nullable=True),
    )
    op.add_column(
        "flow_step_executions",
        sa.Column("skipped_input_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "flow_step_executions",
        sa.Column(
            "skipped_input_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("flow_step_executions", "skipped_input_summary")
    op.drop_column("flow_step_executions", "skipped_input_count")
    op.drop_column("flow_executions", "max_step_inputs")
    op.drop_column("flows", "max_step_inputs")
