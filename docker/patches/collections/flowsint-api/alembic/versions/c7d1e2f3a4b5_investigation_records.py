"""investigation records: audit, subjects, jobs, observations, merges

Revision ID: c7d1e2f3a4b5
Revises: b41d2a6c9f10
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c7d1e2f3a4b5"
down_revision: Union[str, None] = "b41d2a6c9f10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- Relationship validity periods ---
    op.add_column(
        "relationship_classifications",
        sa.Column("valid_from", sa.Date(), nullable=True),
    )
    op.add_column(
        "relationship_classifications",
        sa.Column("valid_until", sa.Date(), nullable=True),
    )

    # --- Audit events ---
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=True),
        sa.Column("sketch_id", sa.Uuid(), nullable=True),
        sa.Column(
            "actor_type",
            sa.Enum("INVESTIGATOR", "AI_ASSISTANT", "SYSTEM", "SERVICE",
                    name="auditactortype"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=True),
        sa.Column("target_id", sa.String(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["actor_id"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_audit_events_sketch_id", "audit_events", ["sketch_id"])
    op.create_index("idx_audit_events_investigation_id", "audit_events",
                    ["investigation_id"])
    op.create_index("idx_audit_events_action", "audit_events", ["action"])
    op.create_index("idx_audit_events_created_at", "audit_events", ["created_at"])

    # --- Primary subjects ---
    op.create_table(
        "primary_subjects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=True),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("node_uuid", sa.String(), nullable=False),
        sa.Column("node_label", sa.Text(), nullable=True),
        sa.Column(
            "role",
            sa.Enum("PRIMARY_SUBJECT", "RELATED_PERSON", "ASSOCIATE",
                    "WITNESS", "ORGANIZATION_CONTACT", "CANDIDATE_SUBJECT",
                    "FAMILY_MEMBER", "SECONDARY_SUBJECT",
                    name="investigationrole"),
            nullable=False,
        ),
        sa.Column("enrichment_allowed", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("designated_by", sa.Uuid(), nullable=True),
        sa.Column("designated_via", sa.String(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["designated_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sketch_id", "node_uuid",
                            name="uq_primary_subject_sketch_node"),
    )
    op.create_index("idx_primary_subjects_sketch_id", "primary_subjects",
                    ["sketch_id"])
    op.create_index("idx_primary_subjects_role", "primary_subjects", ["role"])

    # --- Enrichment jobs ---
    op.create_table(
        "enrichment_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=True),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("celery_task_id", sa.String(), nullable=True),
        sa.Column("enricher_name", sa.String(), nullable=False),
        sa.Column("target_node_uuids", sa.JSON(), nullable=False),
        sa.Column("target_labels", sa.JSON(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("QUEUED", "RUNNING", "SUCCEEDED", "FAILED",
                    name="enrichmentjobstatus"),
            nullable=False,
        ),
        sa.Column("records_returned", sa.Integer(), nullable=True),
        sa.Column("nodes_before", sa.Integer(), nullable=True),
        sa.Column("nodes_after", sa.Integer(), nullable=True),
        sa.Column("edges_before", sa.Integer(), nullable=True),
        sa.Column("edges_after", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_enrichment_jobs_sketch_id", "enrichment_jobs",
                    ["sketch_id"])
    op.create_index("idx_enrichment_jobs_status", "enrichment_jobs", ["status"])
    op.create_index("idx_enrichment_jobs_celery_task_id", "enrichment_jobs",
                    ["celery_task_id"])
    op.create_index("idx_enrichment_jobs_created_at", "enrichment_jobs",
                    ["created_at"])

    # Evidence records may be produced by an enrichment retrieval.
    op.add_column(
        "evidence_records",
        sa.Column("enrichment_job_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_evidence_records_enrichment_job_id",
        "evidence_records",
        "enrichment_jobs",
        ["enrichment_job_id"],
        ["id"],
        onupdate="CASCADE",
        ondelete="SET NULL",
    )

    # --- Observations ---
    op.create_table(
        "observations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("node_uuid", sa.String(), nullable=False),
        sa.Column("property_name", sa.String(), nullable=False),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column("value_json", sa.JSON(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column(
            "classification",
            sa.Enum("OBSERVED", "CORROBORATED", "INFERRED", "VERIFIED",
                    name="informationclassification"),
            nullable=False,
        ),
        sa.Column("source_reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("enrichment_job_id", sa.Uuid(), nullable=True),
        sa.Column("evidence_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["enrichment_job_id"], ["enrichment_jobs.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_records.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_observations_sketch_id", "observations", ["sketch_id"])
    op.create_index("idx_observations_node_uuid", "observations", ["node_uuid"])
    op.create_index("idx_observations_property", "observations",
                    ["property_name"])
    op.create_index("idx_observations_source", "observations", ["source"])

    # --- Merge candidates ---
    op.create_table(
        "merge_candidates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("node_a_uuid", sa.String(), nullable=False),
        sa.Column("node_b_uuid", sa.String(), nullable=False),
        sa.Column("node_a_label", sa.Text(), nullable=True),
        sa.Column("node_b_label", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("matching_identifiers", sa.JSON(), nullable=False),
        sa.Column("conflicting_identifiers", sa.JSON(), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("decision_source", sa.String(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("PROPOSED", "APPROVED", "REJECTED", "EXECUTED",
                    "FAILED", "PARTIAL_FAILURE", name="mergecandidatestatus"),
            nullable=False,
        ),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("merge_operation_id", sa.String(), nullable=True),
        sa.Column("execution_result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=True),
        sa.ForeignKeyConstraint(["decided_by"], ["profiles.id"],
                                onupdate="CASCADE", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"],
                                onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_merge_candidates_sketch_id", "merge_candidates",
                    ["sketch_id"])
    op.create_index("idx_merge_candidates_status", "merge_candidates", ["status"])


def downgrade() -> None:
    op.drop_table("merge_candidates")
    op.drop_table("observations")
    op.drop_constraint(
        "fk_evidence_records_enrichment_job_id", "evidence_records",
        type_="foreignkey",
    )
    op.drop_column("evidence_records", "enrichment_job_id")
    op.drop_table("enrichment_jobs")
    op.drop_table("primary_subjects")
    op.drop_table("audit_events")
    op.drop_column("relationship_classifications", "valid_until")
    op.drop_column("relationship_classifications", "valid_from")
    for enum_name in (
        "mergecandidatestatus", "informationclassification",
        "enrichmentjobstatus", "investigationrole", "auditactortype",
    ):
        sa.Enum(name=enum_name).drop(op.get_bind(), checkfirst=True)
