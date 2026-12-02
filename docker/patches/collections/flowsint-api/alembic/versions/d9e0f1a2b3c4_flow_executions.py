"""flow executions and step executions

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "d9e0f1a2b3c4"
down_revision: Union[str, None] = "c8d9e0f1a2b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "flow_executions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("flow_id", sa.Uuid(), nullable=True),
        sa.Column("flow_name", sa.Text(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=True),
        sa.Column("celery_task_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False,
                  server_default="queued"),
        sa.Column(
            "target_node_uuids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "target_labels",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["flow_id"], ["flows.id"], onupdate="CASCADE", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["sketch_id"], ["sketches.id"],
            onupdate="CASCADE", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["investigation_id"], ["investigations.id"],
            onupdate="CASCADE", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["profiles.id"],
            onupdate="CASCADE", ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_flow_executions_flow_id", "flow_executions", ["flow_id"]
    )
    op.create_index(
        "ix_flow_executions_sketch_id", "flow_executions", ["sketch_id"]
    )
    op.create_index(
        "ix_flow_executions_created_at", "flow_executions", ["created_at"]
    )
    op.create_table(
        "flow_step_executions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("branch_id", sa.String(), nullable=False),
        sa.Column("branch_name", sa.Text(), nullable=True),
        sa.Column("node_id", sa.String(), nullable=False),
        sa.Column("enricher_name", sa.String(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("step_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=32), nullable=False,
                  server_default="pending"),
        sa.Column("cache_hit", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("items_in", sa.Integer(), nullable=True),
        sa.Column("items_out", sa.Integer(), nullable=True),
        sa.Column("created_node_count", sa.Integer(), nullable=True),
        sa.Column("created_edge_count", sa.Integer(), nullable=True),
        sa.Column(
            "created_node_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "input_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "output_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["execution_id"], ["flow_executions.id"],
            onupdate="CASCADE", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["enrichment_jobs.id"],
            onupdate="CASCADE", ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_flow_step_executions_execution_id",
        "flow_step_executions",
        ["execution_id"],
    )
    op.create_index(
        "ix_flow_step_executions_job_id", "flow_step_executions", ["job_id"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_flow_step_executions_job_id", table_name="flow_step_executions"
    )
    op.drop_index(
        "ix_flow_step_executions_execution_id",
        table_name="flow_step_executions",
    )
    op.drop_table("flow_step_executions")
    op.drop_index(
        "ix_flow_executions_created_at", table_name="flow_executions"
    )
    op.drop_index("ix_flow_executions_sketch_id", table_name="flow_executions")
    op.drop_index("ix_flow_executions_flow_id", table_name="flow_executions")
    op.drop_table("flow_executions")
