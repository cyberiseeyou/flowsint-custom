"""activity events + sketch AI stop flag + cancelled job status

Revision ID: b7c8d9e0f1a2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b7c8d9e0f1a2"
down_revision: Union[str, None] = "f6a7b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVITY_KIND = sa.Enum(
    "JOB_QUEUED",
    "JOB_RUNNING",
    "JOB_SUCCEEDED",
    "JOB_FAILED",
    "JOB_INCOMPLETE",
    "JOB_CANCELLED",
    "TOOL_CALL",
    "TOOL_RESULT",
    "AI_REASONING",
    "AI_REVIEW",
    "WORKFLOW_LAUNCHED",
    "STOP_REQUESTED",
    "INFO",
    name="activitykind",
)
_ACTIVITY_STATUS = sa.Enum(
    "RUNNING",
    "DONE",
    "FAILED",
    "INFO",
    name="activitystatus",
)


def upgrade() -> None:
    # Investigator-cancelled jobs are a first-class terminal state.
    op.execute(
        "ALTER TYPE enrichmentjobstatus ADD VALUE IF NOT EXISTS 'CANCELLED'"
    )
    op.create_table(
        "activity_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("kind", _ACTIVITY_KIND, nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("status", _ACTIVITY_STATUS, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["job_id"], ["enrichment_jobs.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_activity_events_sketch_id",
                    "activity_events", ["sketch_id"])
    op.create_index("idx_activity_events_created_at",
                    "activity_events", ["created_at"])
    op.create_index("idx_activity_events_job_id",
                    "activity_events", ["job_id"])
    op.create_table(
        "sketch_ai_state",
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("stop_requested", sa.Boolean(), nullable=False),
        sa.Column("stopped_by", sa.Uuid(), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["stopped_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("sketch_id"),
    )


def downgrade() -> None:
    op.drop_table("sketch_ai_state")
    op.drop_index("idx_activity_events_job_id", table_name="activity_events")
    op.drop_index("idx_activity_events_created_at", table_name="activity_events")
    op.drop_index("idx_activity_events_sketch_id", table_name="activity_events")
    op.drop_table("activity_events")
    _ACTIVITY_STATUS.drop(op.get_bind(), checkfirst=True)
    _ACTIVITY_KIND.drop(op.get_bind(), checkfirst=True)
    # PostgreSQL cannot drop an enum value; 'cancelled' stays on
    # enrichmentjobstatus (harmless once no code writes it).
