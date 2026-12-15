"""global entities, watchlists, investigation members

Revision ID: j4b1c2d3e4f5
Revises: i3a1b2c3d4e5
Create Date: 2026-12-15

Additive only (review backend-features track): four new tables, no
changes to existing tables. Safe to run while old code is live.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "j4b1c2d3e4f5"
down_revision: Union[str, None] = "i3a1b2c3d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create global_entities/investigation_entities/watchlists/members."""
    op.create_table(
        "global_entities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identifier_kind", sa.String(), nullable=False),
        sa.Column("normalized_identifier", sa.Text(), nullable=False),
        sa.Column("display_label", sa.Text(), nullable=True),
        sa.Column("entity_type", sa.String(), nullable=True),
        sa.Column("aliases", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("merged_into_id", sa.Uuid(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["merged_into_id"], ["global_entities.id"], onupdate="CASCADE", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identifier_kind", "normalized_identifier", name="uq_global_entities_kind_identifier"),
    )
    op.create_index("idx_global_entities_identifier", "global_entities", ["normalized_identifier"])
    op.create_index("idx_global_entities_kind", "global_entities", ["identifier_kind"])

    op.create_table(
        "investigation_entities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("global_entity_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=True),
        sa.Column("sketch_id", sa.Uuid(), nullable=False),
        sa.Column("node_uuid", sa.String(), nullable=True),
        sa.Column("node_label", sa.Text(), nullable=True),
        sa.Column("node_type", sa.String(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["global_entity_id"], ["global_entities.id"], onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"], onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sketch_id"], ["sketches.id"], onupdate="CASCADE", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("global_entity_id", "sketch_id", "node_uuid", name="uq_investigation_entities_entity_sketch_node"),
    )
    op.create_index("idx_investigation_entities_entity", "investigation_entities", ["global_entity_id"])
    op.create_index("idx_investigation_entities_sketch", "investigation_entities", ["sketch_id"])
    op.create_index("idx_investigation_entities_investigation", "investigation_entities", ["investigation_id"])

    op.create_table(
        "watchlists",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("identifier_kind", sa.String(), nullable=False, server_default="name"),
        sa.Column("identifiers", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("check_interval_minutes", sa.Integer(), nullable=False, server_default="1440"),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_snapshot", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["owner_id"], ["profiles.id"], onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"], onupdate="CASCADE", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_watchlists_owner", "watchlists", ["owner_id"])
    op.create_index("idx_watchlists_enabled", "watchlists", ["enabled"])

    op.create_table(
        "investigation_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(), nullable=False, server_default="viewer"),
        sa.Column("invited_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"], onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["profiles.id"], onupdate="CASCADE", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["invited_by"], ["profiles.id"], onupdate="CASCADE", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("investigation_id", "user_id", name="uq_investigation_members_investigation_user"),
        sa.CheckConstraint("role IN ('owner', 'admin', 'editor', 'viewer')", name="ck_investigation_members_role"),
    )
    op.create_index("idx_investigation_members_user", "investigation_members", ["user_id"])
    op.create_index("idx_investigation_members_investigation", "investigation_members", ["investigation_id"])


def downgrade() -> None:
    """Drop the four additive tables (no existing data touched)."""
    op.drop_table("investigation_members")
    op.drop_table("watchlists")
    op.drop_table("investigation_entities")
    op.drop_table("global_entities")
