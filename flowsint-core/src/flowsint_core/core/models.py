import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy import (
    Enum as SQLEnum,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator

from flowsint_core.core.enums import (
    ActivityKind,
    ActivityStatus,
    AuditActorType,
    ClassificationKind,
    CollectionMemberType,
    EnrichmentJobStatus,
    EventLevel,
    EvidenceTargetType,
    InformationClassification,
    InvestigationRole,
    MergeCandidateStatus,
    SuggestionStatus,
    VerificationStatus,
)
from flowsint_core.core.types import Role


class RoleListType(TypeDecorator):
    """Stores a list of Role enums as a JSON string. Portable across dialects."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None:
            return json.dumps([r.value if isinstance(r, Role) else r for r in value])
        return "[]"

    def process_result_value(self, value, dialect):
        if value is not None:
            return [Role(r.lower()) for r in json.loads(value)]
        return []


class Base(DeclarativeBase):
    pass


class Feedback(Base):
    __tablename__ = "feedbacks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    content = mapped_column(Text, nullable=True)
    owner_id = mapped_column(Uuid, ForeignKey("profiles.id"), nullable=True)


class Investigation(Base):
    __tablename__ = "investigations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    name = mapped_column(Text)
    description = mapped_column(Text)
    owner_id = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    last_updated_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    status = mapped_column(String, server_default="active")
    sketches = relationship("Sketch", back_populates="investigation")
    analyses = relationship("Analysis", back_populates="investigation")
    chats = relationship("Chat", back_populates="investigation")
    owner = relationship("Profile", foreign_keys=[owner_id])
    user_roles = relationship(
        "InvestigationUserRole",
        back_populates="investigation",
        passive_deletes=True,
        cascade="save-update, merge",
    )
    __table_args__ = (
        Index("idx_investigations_id", "id"),
        Index("idx_investigations_owner_id", "owner_id"),
    )


class Log(Base):
    __tablename__ = "logs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    content = mapped_column(JSON, nullable=True)
    # Allow both server-side default and application-side timestamp
    created_at = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    sketch_id = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    type = Column(SQLEnum(EventLevel), default=EventLevel.INFO)


class Profile(Base):
    __tablename__ = "profiles"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    first_name = mapped_column(Text, nullable=True)
    last_name = mapped_column(Text, nullable=True)
    avatar_url = mapped_column(Text, nullable=True)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True)
    investigation_roles = relationship("InvestigationUserRole", back_populates="user")


class Scan(Base):
    __tablename__ = "scans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    status = Column(SQLEnum(EventLevel), default=EventLevel.PENDING)
    started_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    completed_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    details = Column(JSON, nullable=True)

    # Relationships
    sketch = relationship("Sketch", back_populates="scans")

    def __repr__(self):
        return f"<Scan(id={self.id}, status={self.status})>"


class Sketch(Base):
    __tablename__ = "sketches"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title = mapped_column(Text)
    description = mapped_column(Text)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    owner_id = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    status = mapped_column(String, server_default="active")
    investigation_id = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
    )
    investigation = relationship("Investigation", back_populates="sketches")
    last_updated_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    scans = relationship("Scan", back_populates="sketch")
    collections = relationship(
        "Collection", back_populates="sketch", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("idx_sketches_investigation_id", "investigation_id"),
        Index("idx_sketches_owner_id", "owner_id"),
    )


class SketchesProfiles(Base):
    __tablename__ = "sketches_profiles"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    profile_id = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
    )
    sketch_id = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
    )
    role = mapped_column(String, server_default="editor")

    __table_args__ = (
        Index("idx_sketches_profiles_sketch_id", "sketch_id"),
        Index("idx_sketches_profiles_profile_id", "profile_id"),
        Index(
            "investigations_profiles_unique_profile_investigation",
            "profile_id",
            "sketch_id",
            unique=True,
        ),
    )


class Flow(Base):
    __tablename__ = "flows"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name = mapped_column(Text, nullable=False)
    description = mapped_column(Text, nullable=True)
    category = mapped_column(JSON, nullable=True)
    flow_schema = mapped_column(JSON, nullable=True)
    # Per-step input cap: a step processes at most this many
    # input items; the rest are recorded as skipped (reason
    # input_cap). NULL falls back to the FLOW_MAX_STEP_INPUTS
    # env default (200); 0 means unlimited.
    max_step_inputs = mapped_column(Integer, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_updated_at = mapped_column(DateTime(timezone=True), server_default=func.now())


class FlowExecution(Base):
    """One run of a saved flow against sketch nodes.

    Created at launch (before the Celery task starts, so the UI
    can poll it immediately) and finalized by the flow task with
    a terminal status derived from its step outcomes. The flow
    name is snapshotted so history stays readable after the flow
    is renamed or deleted.
    """

    __tablename__ = "flow_executions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    flow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("flows.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    flow_name: Mapped[str] = mapped_column(Text, nullable=False)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    celery_task_id: Mapped[str] = mapped_column(String, nullable=True)
    # String column (not a native PG enum) so new statuses never
    # need an ALTER TYPE migration; values are validated against
    # FlowExecutionStatus in the service layer.
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="queued"
    )
    target_node_uuids: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    target_labels: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    # Effective per-step input cap snapshotted at launch (0 =
    # unlimited), so the execution view shows the cap that
    # actually applied even after the flow is edited. NULL on
    # executions recorded before caps existed.
    max_step_inputs: Mapped[int] = mapped_column(Integer, nullable=True)
    # Terminal roll-up: step counts by status, total created
    # nodes/edges, total duration. Written once at finalize.
    summary: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    error: Mapped[str] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)

    steps = relationship(
        "FlowStepExecution",
        back_populates="execution",
        cascade="all, delete-orphan",
        order_by="FlowStepExecution.step_index",
    )

    # Declared to match migration d9e0f1a2b3c4 (JSONB columns +
    # ix_ indexes) so autogenerate never proposes dropping them.
    __table_args__ = (
        Index("ix_flow_executions_created_at", "created_at"),
        Index("ix_flow_executions_flow_id", "flow_id"),
        Index("ix_flow_executions_sketch_id", "sketch_id"),
    )


class FlowStepExecution(Base):
    """One enricher step inside a flow execution.

    Each executed step links to the EnrichmentJob that recorded
    its graph delta, evidence, and observations, so lineage and
    the Enrichers tree treat flow steps exactly like manual
    launches. Cache-hit steps (a shared branch prefix that
    already ran in this execution) link to the original step's
    job instead of creating a second one. Skipped steps have no
    job.
    """

    __tablename__ = "flow_step_executions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("flow_executions.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    branch_id: Mapped[str] = mapped_column(String, nullable=False)
    branch_name: Mapped[str] = mapped_column(Text, nullable=True)
    # The flow-editor node id ("<enricher_name>-<timestamp>").
    node_id: Mapped[str] = mapped_column(String, nullable=False)
    # Stable step UUID from the flow schema (data.step_id):
    # execution history references steps by this identity, so
    # renaming or reordering a step never breaks its history.
    # NULL on executions recorded before step IDs existed.
    flow_step_id: Mapped[str] = mapped_column(String, nullable=True)
    # Step display name snapshotted at run time (the
    # investigator's label, else the enricher/condition name).
    step_label: Mapped[str] = mapped_column(Text, nullable=True)
    enricher_name: Mapped[str] = mapped_column(String, nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("enrichment_jobs.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    # Global order in which steps started (0-based); depth is the
    # position within the branch (0 = first enricher after the
    # type node).
    step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending"
    )
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    items_in: Mapped[int] = mapped_column(Integer, nullable=True)
    items_out: Mapped[int] = mapped_column(Integer, nullable=True)
    created_node_count: Mapped[int] = mapped_column(Integer, nullable=True)
    created_edge_count: Mapped[int] = mapped_column(Integer, nullable=True)
    created_node_ids: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    # Bounded, JSON-serializable summaries for the execution view
    # (item labels + first items, truncated) — never raw payloads
    # of unbounded size.
    input_summary: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    output_summary: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    # Inputs the per-step cap held back from this step: count
    # plus a bounded summary (reason input_cap, cap value,
    # sample labels). The skipped items' nodes stay in the
    # graph; only this step's processing was capped.
    skipped_input_count: Mapped[int] = mapped_column(Integer, nullable=True)
    skipped_input_summary: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    # Step-condition evaluation (conditional recipes): the
    # conditions as evaluated — per-condition passed/filtered
    # counts with sample labels and machine skip reasons
    # (condition_unverified, condition_no_new_nodes, …), plus
    # the If-track route for condition steps. NULL when the
    # step carried no conditions.
    condition_summary: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    error: Mapped[str] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=True)

    execution = relationship("FlowExecution", back_populates="steps")

    # Declared to match migration d9e0f1a2b3c4 (JSONB columns +
    # ix_ indexes) so autogenerate never proposes dropping them.
    __table_args__ = (
        Index("ix_flow_step_executions_execution_id", "execution_id"),
        Index("ix_flow_step_executions_job_id", "job_id"),
        Index("ix_flow_step_executions_flow_step_id", "flow_step_id"),
    )


class Analysis(Base):
    __tablename__ = "analyses"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title = mapped_column(Text, nullable=False)
    description = mapped_column(Text, nullable=True)
    content = mapped_column(JSON, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_updated_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    owner_id = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    investigation_id = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    investigation = relationship("Investigation", back_populates="analyses")

    __table_args__ = (
        Index("idx_analyses_owner_id", "owner_id"),
        Index("idx_analyses_investigation_id", "investigation_id"),
    )


class Chat(Base):
    __tablename__ = "chats"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title = mapped_column(Text, nullable=False)
    description = mapped_column(Text, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_updated_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    owner_id = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    investigation_id = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    investigation = relationship("Investigation", back_populates="chats")
    messages = relationship("ChatMessage", back_populates="chat", cascade="all, delete")
    __table_args__ = (
        Index("idx_chats_owner_id", "owner_id"),
        Index("idx_chats_investigation_id", "investigation_id"),
    )


class ChatMessage(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    content = mapped_column(JSON, nullable=True)
    context = mapped_column(JSON, nullable=True)
    is_bot: Mapped[bool] = mapped_column(default=False)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    chat_id = mapped_column(
        Uuid,
        ForeignKey("chats.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    chat = relationship("Chat", back_populates="messages")
    __table_args__ = (Index("idx_messages_chat_id", "chat_id"),)


class Key(Base):
    __tablename__ = "keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)

    name: Mapped[str] = mapped_column(String, nullable=False)  # ex: "shodan", "whocy"

    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )

    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    iv: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)  # 12 bytes
    salt: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)  # 16/32 bytes
    key_version: Mapped[str] = mapped_column(String, nullable=False)  # ex: "V1"

    created_at: Mapped[str] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        Index("idx_keys_owner_id", "owner_id"),
        Index("idx_keys_service", "name"),
    )


class InvestigationUserRole(Base):
    __tablename__ = "investigation_user_roles"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )

    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )

    roles: Mapped[list[Role]] = mapped_column(
        RoleListType(),
        nullable=False,
        default=list,
    )

    # Relations ORM
    user = relationship(
        "Profile", back_populates="investigation_roles", passive_deletes=True
    )
    investigation = relationship(
        "Investigation", back_populates="user_roles", passive_deletes=True
    )

    __table_args__ = (
        UniqueConstraint("user_id", "investigation_id", name="uq_user_investigation"),
        Index("idx_investigation_roles_user_id", "user_id"),
        Index("idx_investigation_roles_investigation_id", "investigation_id"),
    )


class CustomType(Base):
    __tablename__ = "custom_types"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    schema: Mapped[dict] = mapped_column(JSON, nullable=False)
    # Code base type this custom type extends (e.g. "Individual");
    # enrichers for the base become runnable via semantic projection.
    base_type: Mapped[str] = mapped_column(String, nullable=True)
    # "private" (owner only) or "shared" (all users incl. the AI
    # service account). Existing rows default private; new types
    # default shared at the API layer.
    visibility: Mapped[str] = mapped_column(
        String, server_default="private", nullable=False
    )
    icon: Mapped[str] = mapped_column(String, nullable=True)
    color: Mapped[str] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, server_default="draft", nullable=False)
    category: Mapped[str] = mapped_column(
        String, server_default="custom_types_category", nullable=False
    )
    checksum: Mapped[str] = mapped_column(String, nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    owner = relationship("Profile", foreign_keys=[owner_id])

    __table_args__ = (
        Index("idx_custom_types_owner_id", "owner_id"),
        Index("idx_custom_types_name", "name"),
        Index("idx_custom_types_status", "status"),
        Index("idx_custom_types_visibility", "visibility"),
    )


class EnricherTemplate(Base):
    __tablename__ = "enricher_templates"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    content: Mapped[dict] = mapped_column(JSON, nullable=False)
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    owner = relationship("Profile", foreign_keys=[owner_id])

    __table_args__ = (
        Index("idx_enricher_templates_owner_id", "owner_id"),
        Index("idx_enricher_templates_name", "name"),
        Index("idx_enricher_templates_category", "category"),
        Index("idx_enricher_templates_is_public", "is_public"),
    )


class Collection(Base):
    """An organizational grouping of graph nodes/relationships in a sketch.

    Collections never modify investigative facts: they only reference
    Neo4j objects by their durable uuid property (never the elementId).
    Deleting a collection removes its membership rows, never the
    referenced nodes, relationships, or evidence.
    """

    __tablename__ = "collections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    parent_collection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("collections.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=True)
    color: Mapped[str] = mapped_column(String, nullable=True)
    icon: Mapped[str] = mapped_column(String, nullable=True)
    is_automatic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    sketch = relationship("Sketch", back_populates="collections")
    members = relationship(
        "CollectionMember", back_populates="collection", cascade="all, delete-orphan"
    )
    parent = relationship(
        "Collection", remote_side=[id], back_populates="children"
    )
    children = relationship(
        "Collection", back_populates="parent", passive_deletes=True
    )

    __table_args__ = (
        Index("idx_collections_sketch_id", "sketch_id"),
        Index("idx_collections_parent_collection_id", "parent_collection_id"),
        Index("idx_collections_created_by", "created_by"),
    )


class CollectionMember(Base):
    """One member of a collection: a node or relationship, referenced by
    its durable Neo4j uuid property (member_id), never the elementId."""

    __tablename__ = "collection_members"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    collection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("collections.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    member_type = Column(SQLEnum(CollectionMemberType), nullable=False)
    member_id: Mapped[str] = mapped_column(String, nullable=False)
    added_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    added_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    collection = relationship("Collection", back_populates="members")

    __table_args__ = (
        UniqueConstraint(
            "collection_id",
            "member_type",
            "member_id",
            name="uq_collection_member",
        ),
        Index("idx_collection_members_collection_id", "collection_id"),
        Index("idx_collection_members_member_id", "member_id"),
    )


class RelationshipClassification(Base):
    """Investigator classification of one Neo4j relationship.

    The relationship is referenced by its durable uuid property
    (relationship_uuid), never the elementId. The label is the
    relationship type as stored in Neo4j; classification is the
    investigator's interpretation of it. Verification status is a
    lifecycle field, independent of confidence.

    Confidence uses the Admiralty Code: source reliability A-F
    (confidence_source) crossed with information credibility 1-6
    (confidence_credibility). Both are optional at creation and
    constrained to their valid ranges when present.
    """

    __tablename__ = "relationship_classifications"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,  # nullable for safe upgrade of legacy classifications
    )
    relationship_uuid: Mapped[str] = mapped_column(String, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    classification = Column(SQLEnum(ClassificationKind), nullable=False)
    custom_type: Mapped[str] = mapped_column(String, nullable=True)
    verification_status = Column(
        SQLEnum(VerificationStatus),
        nullable=False,
        default=VerificationStatus.UNVERIFIED,
    )
    confidence_source: Mapped[str] = mapped_column(String(1), nullable=True)
    confidence_credibility: Mapped[int] = mapped_column(Integer, nullable=True)
    # Validity period: when the relationship was believed to exist.
    # Null bounds mean open-ended/unknown.
    valid_from = mapped_column(Date, nullable=True)
    valid_until = mapped_column(Date, nullable=True)
    notes: Mapped[str] = mapped_column(Text, nullable=True)
    classified_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "sketch_id", "relationship_uuid",
            name="uq_relationship_classification_sketch_uuid"
        ),
        CheckConstraint(
            "confidence_source IS NULL OR confidence_source IN "
            "('A', 'B', 'C', 'D', 'E', 'F')",
            name="ck_classification_confidence_source",
        ),
        CheckConstraint(
            "confidence_credibility IS NULL OR "
            "(confidence_credibility BETWEEN 1 AND 6)",
            name="ck_classification_confidence_credibility",
        ),
        Index(
            "idx_relationship_classifications_relationship_uuid",
            "relationship_uuid",
        ),
        Index("idx_relationship_classifications_sketch_id", "sketch_id"),
        Index(
            "idx_relationship_classifications_verification_status",
            "verification_status",
        ),
    )


class EvidenceRecord(Base):
    """A piece of evidence (document, source, note) that can be linked to
    graph nodes, relationships, or collections. Evidence is never deleted
    as a side effect of deleting a collection."""

    __tablename__ = "evidence_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,  # nullable for safe upgrade of legacy evidence records
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=True)
    source_url: Mapped[str] = mapped_column(Text, nullable=True)
    # Every source URL the run consulted (source_url stays the
    # primary one for back-compat). Auto-created run evidence
    # fills this from the enricher's captured sources; manual
    # records may leave it null.
    source_urls: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    # Reference to the run payload behind this record: a scan id,
    # an enrichment job id, or the uuid of the graph record
    # Document the enricher wrote (leads/search records). Lets
    # the investigator jump from evidence to the raw payload.
    payload_ref: Mapped[str] = mapped_column(Text, nullable=True)
    # Structured run outcome for auto-created evidence: terminal
    # status, reason/error, records/created/changed counts,
    # sources checked/unchecked, gate scorecard, prerequisites.
    # Null for investigator-created evidence.
    outcome: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    description: Mapped[str] = mapped_column(Text, nullable=True)
    collected_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    # Set when the record was created automatically from an enrichment
    # retrieval; null for investigator-created evidence.
    enrichment_job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("enrichment_jobs.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )

    # Relationships
    links = relationship(
        "EvidenceLink", back_populates="evidence", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("idx_evidence_records_created_by", "created_by"),
        Index("idx_evidence_records_sketch_id", "sketch_id"),
        # Run-evidence idempotency lookups (one record per job).
        Index("idx_evidence_records_enrichment_job_id", "enrichment_job_id"),
    )


class EvidenceLink(Base):
    """Links an evidence record to one target: a graph node or relationship
    (by durable Neo4j uuid) or a collection (by its UUID)."""

    __tablename__ = "evidence_links"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    evidence_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("evidence_records.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    target_type = Column(SQLEnum(EvidenceTargetType), nullable=False)
    target_uuid: Mapped[str] = mapped_column(String, nullable=False)
    link_type: Mapped[str] = mapped_column(String, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    evidence = relationship("EvidenceRecord", back_populates="links")

    __table_args__ = (
        UniqueConstraint(
            "evidence_id",
            "target_type",
            "target_uuid",
            name="uq_evidence_link_target",
        ),
        Index("idx_evidence_links_evidence_id", "evidence_id"),
        Index("idx_evidence_links_target_uuid", "target_uuid"),
    )


class CollectionSuggestion(Base):
    """A deterministic rule-based suggestion for a collection, awaiting
    investigator approval. Suggestions never manufacture facts: accepting
    one only creates a Collection and its membership rows."""

    __tablename__ = "collection_suggestions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    suggested_name: Mapped[str] = mapped_column(Text, nullable=False)
    rule_name: Mapped[str] = mapped_column(String, nullable=False)
    member_uuids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    confidence_source: Mapped[str] = mapped_column(String(1), nullable=True)
    confidence_credibility: Mapped[int] = mapped_column(Integer, nullable=True)
    status = Column(
        SQLEnum(SuggestionStatus),
        nullable=False,
        default=SuggestionStatus.PENDING,
    )
    reviewed_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "confidence_source IS NULL OR confidence_source IN "
            "('A', 'B', 'C', 'D', 'E', 'F')",
            name="ck_suggestion_confidence_source",
        ),
        CheckConstraint(
            "confidence_credibility IS NULL OR "
            "(confidence_credibility BETWEEN 1 AND 6)",
            name="ck_suggestion_confidence_credibility",
        ),
        Index("idx_collection_suggestions_sketch_id", "sketch_id"),
        Index("idx_collection_suggestions_status", "status"),
    )


class AuditEvent(Base):
    """One auditable action in an investigation's history.

    Records who did what (investigator, AI assistant, system, or the
    host-API service account), against which target, and when. Written
    for role changes, merge decisions, enrichment job lifecycle events,
    and graph-changing AI tool calls.
    """

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    actor_type = Column(SQLEnum(AuditActorType), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String, nullable=False)
    target_type: Mapped[str] = mapped_column(String, nullable=True)
    target_id: Mapped[str] = mapped_column(String, nullable=True)
    details: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("idx_audit_events_sketch_id", "sketch_id"),
        Index("idx_audit_events_investigation_id", "investigation_id"),
        Index("idx_audit_events_action", "action"),
        Index("idx_audit_events_created_at", "created_at"),
    )


class PrimarySubject(Base):
    """Authoritative designation of an entity's investigation role.

    PostgreSQL is the record of who the primary subjects are and who
    designated them; the Neo4j node properties (investigation_role,
    enrichment_allowed) are a mirror written through the same service
    so the enricher gate stays fast. One row per designated node.
    """

    __tablename__ = "primary_subjects"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    node_uuid: Mapped[str] = mapped_column(String, nullable=False)
    node_label: Mapped[str] = mapped_column(Text, nullable=True)
    role = Column(SQLEnum(InvestigationRole), nullable=False)
    enrichment_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    designated_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    designated_via: Mapped[str] = mapped_column(String, nullable=True)
    notes: Mapped[str] = mapped_column(Text, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "sketch_id", "node_uuid", name="uq_primary_subject_sketch_node"
        ),
        Index("idx_primary_subjects_sketch_id", "sketch_id"),
        Index("idx_primary_subjects_role", "role"),
    )


class EnrichmentJob(Base):
    """One enrichment execution: who ran which enricher on what, and
    what came back. Created at launch, updated by the Celery task
    wrapper with terminal status, error, and graph-change counts.
    """

    __tablename__ = "enrichment_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    celery_task_id: Mapped[str] = mapped_column(String, nullable=True)
    enricher_name: Mapped[str] = mapped_column(String, nullable=False)
    target_node_uuids: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    target_labels: Mapped[list] = mapped_column(JSON, nullable=True)
    status = Column(
        SQLEnum(EnrichmentJobStatus),
        nullable=False,
        default=EnrichmentJobStatus.QUEUED,
    )
    records_returned: Mapped[int] = mapped_column(Integer, nullable=True)
    nodes_before: Mapped[int] = mapped_column(Integer, nullable=True)
    nodes_after: Mapped[int] = mapped_column(Integer, nullable=True)
    edges_before: Mapped[int] = mapped_column(Integer, nullable=True)
    edges_after: Mapped[int] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(Text, nullable=True)
    # Structured terminal outcome for INCOMPLETE jobs: reason,
    # sources checked/unchecked, suggested prerequisite enrichers,
    # and per-subject detail. Null for other statuses.
    outcome: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    started_at = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at = mapped_column(DateTime(timezone=True), nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("idx_enrichment_jobs_sketch_id", "sketch_id"),
        Index("idx_enrichment_jobs_status", "status"),
        Index("idx_enrichment_jobs_celery_task_id", "celery_task_id"),
        Index("idx_enrichment_jobs_created_at", "created_at"),
    )


class ActivityEvent(Base):
    """One entry in a sketch's AI-activity feed.

    Activity events make AI work visible while it happens instead
    of only when data lands: enrichment job lifecycle transitions,
    chat tool calls and their outcomes, the assistant's narration
    between tool rounds, post-enrichment AI reviews, prerequisite
    workflow launches, and investigator stop actions. The feed is
    append-only; each row is also published to the sketch's Redis
    channel so open UIs update live.
    """

    __tablename__ = "activity_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    kind = Column(
        SQLEnum(ActivityKind),
        nullable=False,
        default=ActivityKind.INFO,
    )
    # Who acted: an enricher name, "ai_assistant", "investigator",
    # or "system".
    actor: Mapped[str] = mapped_column(String, nullable=False, default="system")
    title: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=True)
    meta: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("enrichment_jobs.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    status = Column(
        SQLEnum(ActivityStatus),
        nullable=False,
        default=ActivityStatus.INFO,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("idx_activity_events_sketch_id", "sketch_id"),
        Index("idx_activity_events_created_at", "created_at"),
        Index("idx_activity_events_job_id", "job_id"),
    )


class SketchAiState(Base):
    """Per-sketch AI stop flag.

    Set when an investigator stops all AI work on a sketch; while
    set, prerequisite workflows do not launch, post-enrichment
    follow-ups are skipped, and the chat tool loop aborts between
    rounds. The flag clears automatically on the next manual
    enricher launch or chat message.
    """

    __tablename__ = "sketch_ai_state"

    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        primary_key=True,
    )
    stop_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    stopped_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    stopped_at = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CandidateExclusion(Base):
    """Investigator wrong-person exclusion for a sketch.

    Records that a matched candidate is NOT the subject (Farrah E
    matched for Farrah L, 2026-12-02). The fingerprint (name
    parts, middles, birth year/month, city/state) is checked by
    the person-verification gate before any other logic, so the
    same wrong person can never fan out again. Creating an
    exclusion soft-deletes the candidate node and its
    fan-out-only nodes; the pre-deletion snapshot is retained
    here so a revoke can restore them.
    """

    __tablename__ = "candidate_exclusions"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4
    )
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    fingerprint = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active"
    )
    node_uuid: Mapped[str] = mapped_column(String(64), nullable=True)
    snapshot = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    excluded_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("idx_candidate_exclusions_sketch_id", "sketch_id"),
        Index("idx_candidate_exclusions_status", "status"),
    )


class UndoAction(Base):
    """One undoable graph edit recorded for Ctrl+Z / Ctrl+Shift+Z.

    Every investigator graph edit that has a safe inverse (node or
    edge delete, node or edge property edit, UI merge, merge
    execution, wrong-person exclusion) writes one row holding the
    restore payload captured *before* the edit and the redo payload
    captured after it. ``state`` is ``done`` while the edit stands
    and ``undone`` after an undo; redo flips it back. Undo never
    deletes the record: the stack is itself provenance, and undo
    actions are also written to the Activity feed.
    """

    __tablename__ = "undo_actions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="done"
    )
    payload = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    undone_at = mapped_column(DateTime(timezone=True), nullable=True)
    undone_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )

    __table_args__ = (
        Index("idx_undo_actions_sketch_id", "sketch_id"),
        Index("idx_undo_actions_sketch_state", "sketch_id", "state"),
        Index("idx_undo_actions_created_at", "created_at"),
    )


class Observation(Base):
    """One source-attributed value collected about a graph node.

    Observations separate collected facts from identity: two sources
    reporting the same phone number produce two observation rows
    supporting one node, each with its own source, dates, and
    classification. Node properties remain the working view; the
    observation rows are the provenance record behind them.
    """

    __tablename__ = "observations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    node_uuid: Mapped[str] = mapped_column(String, nullable=False)
    property_name: Mapped[str] = mapped_column(String, nullable=False)
    value_text: Mapped[str] = mapped_column(Text, nullable=True)
    value_json: Mapped[object] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    classification = Column(
        SQLEnum(InformationClassification),
        nullable=False,
        default=InformationClassification.OBSERVED,
    )
    source_reported_at = mapped_column(DateTime(timezone=True), nullable=True)
    collected_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    enrichment_job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("enrichment_jobs.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    evidence_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("evidence_records.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("idx_observations_sketch_id", "sketch_id"),
        Index("idx_observations_node_uuid", "node_uuid"),
        Index("idx_observations_property", "property_name"),
        Index("idx_observations_source", "source"),
    )


class MergeCandidate(Base):
    """A proposed identity merge awaiting investigator decision.

    Produced by entity resolution with structured matching/conflicting
    identifiers. Nothing merges until an investigator approves; the
    execution result (including partial failures) is recorded here so
    a failed merge can be retried and reconciled.
    """

    __tablename__ = "merge_candidates"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    node_a_uuid: Mapped[str] = mapped_column(String, nullable=False)
    node_b_uuid: Mapped[str] = mapped_column(String, nullable=False)
    node_a_label: Mapped[str] = mapped_column(Text, nullable=True)
    node_b_label: Mapped[str] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=True)
    matching_identifiers: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    conflicting_identifiers: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    reasons: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    decision_source: Mapped[str] = mapped_column(String, nullable=True)
    status = Column(
        SQLEnum(MergeCandidateStatus),
        nullable=False,
        default=MergeCandidateStatus.PROPOSED,
    )
    decided_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    decided_at = mapped_column(DateTime(timezone=True), nullable=True)
    merge_operation_id: Mapped[str] = mapped_column(String, nullable=True)
    execution_result: Mapped[dict] = mapped_column(JSON, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("idx_merge_candidates_sketch_id", "sketch_id"),
        Index("idx_merge_candidates_status", "status"),
    )


class ContradictionReview(Base):
    """Persisted AI review (and resolution) for one contradiction.

    Contradictions themselves are recomputed from observations and
    graph structure; this row stores the stable contradiction key,
    the latest AI verdict (with the facts hash it was computed
    from, so unchanged contradictions are not re-reviewed), and the
    investigator's resolution when one is applied. Resolving never
    deletes observations — losing values stay in the provenance
    record.
    """

    __tablename__ = "contradiction_reviews"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    contradiction_key: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    verdict: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict
    )
    model: Mapped[str] = mapped_column(String, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_action: Mapped[str] = mapped_column(String, nullable=True)
    resolved_value: Mapped[str] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_at = mapped_column(DateTime(timezone=True), nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "sketch_id", "contradiction_key",
            name="uq_contradiction_reviews_sketch_key",
        ),
        Index("idx_contradiction_reviews_sketch_id", "sketch_id"),
    )


class SuggestionReview(Base):
    """Persisted investigator decision on one review suggestion.

    Suggestions (relationship proposals, shared-identifier items)
    are recomputed from graph structure; this row stores the
    investigator's decision by stable suggestion key so dismissed
    items stay dismissed and accepted ones keep their chosen label.
    """

    __tablename__ = "suggestion_reviews"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    suggestion_key: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    label: Mapped[str] = mapped_column(String, nullable=True)
    notes: Mapped[str] = mapped_column(Text, nullable=True)
    decided_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    decided_at = mapped_column(DateTime(timezone=True), nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "sketch_id", "suggestion_key",
            name="uq_suggestion_reviews_sketch_key",
        ),
        Index("idx_suggestion_reviews_sketch_id", "sketch_id"),
    )


# ---------------------------------------------------------------------------
# Review 2026-12-15 backend-features additions (additive only; appended at
# end of file to ease merge with the security track's JSONB edits above).
# Global entities: one canonical row per real-world identifier seen across
# investigations, linked to the sketches/investigations where it appeared.
# Watchlists: investigator-defined identifier monitors (disabled by
# default). InvestigationMember: RBAC groundwork mirroring
# InvestigationUserRole with a single role per row (see access_control).
# ---------------------------------------------------------------------------


class GlobalEntity(Base):
    """Canonical cross-investigation entity keyed by normalized identifier.

    ``identifier_kind`` is phone/email/name/username/domain/other and
    ``normalized_identifier`` is the canonical form produced by
    ``global_entities.normalize_identifier``. Rows are never deleted
    as a side effect; ``merged_into_id`` records a review-first merge.
    """

    __tablename__ = "global_entities"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    identifier_kind: Mapped[str] = mapped_column(String, nullable=False)
    normalized_identifier: Mapped[str] = mapped_column(Text, nullable=False)
    display_label: Mapped[str] = mapped_column(Text, nullable=True)
    entity_type: Mapped[str] = mapped_column(String, nullable=True)
    aliases: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    merged_into_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("global_entities.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    first_seen_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "identifier_kind",
            "normalized_identifier",
            name="uq_global_entities_kind_identifier",
        ),
        Index("idx_global_entities_identifier", "normalized_identifier"),
        Index("idx_global_entities_kind", "identifier_kind"),
    )


class InvestigationEntity(Base):
    """Link between a GlobalEntity and one sketch node occurrence."""

    __tablename__ = "investigation_entities"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    global_entity_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("global_entities.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
    )
    sketch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sketches.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    node_uuid: Mapped[str] = mapped_column(String, nullable=True)
    node_label: Mapped[str] = mapped_column(Text, nullable=True)
    node_type: Mapped[str] = mapped_column(String, nullable=True)
    first_seen_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "global_entity_id",
            "sketch_id",
            "node_uuid",
            name="uq_investigation_entities_entity_sketch_node",
        ),
        Index("idx_investigation_entities_entity", "global_entity_id"),
        Index("idx_investigation_entities_sketch", "sketch_id"),
        Index("idx_investigation_entities_investigation", "investigation_id"),
    )


class Watchlist(Base):
    """Investigator watchlist over normalized identifiers.

    ``enabled`` defaults False: the Celery beat entry ships disabled
    and a watchlist only runs when the investigator enables it.
    ``last_snapshot`` holds the previous identifier->occurrence map
    used by ``watchlists.diff_snapshots``.
    """

    __tablename__ = "watchlists"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    identifier_kind: Mapped[str] = mapped_column(String, nullable=False, default="name")
    identifiers: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    check_interval_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1440
    )
    last_checked_at = mapped_column(DateTime(timezone=True), nullable=True)
    last_snapshot: Mapped[dict] = mapped_column(JSON, nullable=True)
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("idx_watchlists_owner", "owner_id"),
        Index("idx_watchlists_enabled", "enabled"),
    )


class InvestigationMember(Base):
    """RBAC groundwork: one role per (investigation, user) row.

    Mirrors InvestigationUserRole (list-of-roles) with a single
    ``role`` string (owner/admin/editor/viewer) so role checks are a
    plain comparison; see services/access_control.py. Existing
    InvestigationUserRole remains authoritative until migration.
    """

    __tablename__ = "investigation_members"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("investigations.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String, nullable=False, default="viewer")
    invited_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("profiles.id", onupdate="CASCADE", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "investigation_id",
            "user_id",
            name="uq_investigation_members_investigation_user",
        ),
        CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_investigation_members_role",
        ),
        Index("idx_investigation_members_user", "user_id"),
        Index("idx_investigation_members_investigation", "investigation_id"),
    )
