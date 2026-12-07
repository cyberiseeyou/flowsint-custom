from enum import Enum


class EventLevel(str, Enum):
    # Standard log levels
    INFO = "INFO"
    WARNING = "WARNING"
    FAILED = "FAILED"
    SUCCESS = "SUCCESS"
    DEBUG = "DEBUG"
    # Enricher-specific statuses
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    GRAPH_APPEND = "GRAPH_APPEND"

    @classmethod
    def from_lowercase(cls, value: str) -> "EventLevel":
        """Convert a lowercase string to the corresponding EventLevel enum value"""
        return cls[value.upper()]

    @property
    def lowercase(self) -> str:
        """Get the lowercase version of the enum value"""
        return self.value.lower()


class CollectionMemberType(str, Enum):
    """What kind of graph object a collection member is."""

    NODE = "node"
    RELATIONSHIP = "relationship"


class ClassificationKind(str, Enum):
    """Built-in relationship classification taxonomy.

    Custom classifications are stored as free text in
    RelationshipClassification.custom_type instead.
    """

    FAMILY = "family"
    PERSONAL = "personal"
    PROFESSIONAL = "professional"
    FINANCIAL = "financial"
    DIGITAL = "digital"
    ORGANIZATIONAL = "organizational"


class VerificationStatus(str, Enum):
    """Lifecycle of a relationship classification, independent of confidence."""

    UNVERIFIED = "unverified"
    REPORTED = "reported"
    CORROBORATED = "corroborated"
    VERIFIED = "verified"
    DISPUTED = "disputed"


class EvidenceTargetType(str, Enum):
    """What kind of object an evidence record is linked to."""

    NODE = "node"
    RELATIONSHIP = "relationship"
    COLLECTION = "collection"


class SuggestionStatus(str, Enum):
    """Review state of an automatically suggested collection."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class InvestigationRole(str, Enum):
    """Role an entity plays in an investigation.

    PRIMARY_SUBJECT and FAMILY_MEMBER may be enriched (relatives are
    unrestricted — Mat, 2026-12-01); every other role, including
    ASSOCIATE, is graph-only unless an investigator explicitly
    designates the entity as a subject or family member.
    """

    PRIMARY_SUBJECT = "primary_subject"
    RELATED_PERSON = "related_person"
    ASSOCIATE = "associate"
    WITNESS = "witness"
    ORGANIZATION_CONTACT = "organization_contact"
    CANDIDATE_SUBJECT = "candidate_subject"
    FAMILY_MEMBER = "family_member"
    SECONDARY_SUBJECT = "secondary_subject"


class InformationClassification(str, Enum):
    """How a collected value is supported.

    OBSERVED: directly returned by one source. CORROBORATED: supported
    by independent sources. INFERRED: derived by analysis or a model.
    VERIFIED: reviewed and accepted by an investigator.
    """

    OBSERVED = "observed"
    CORROBORATED = "corroborated"
    INFERRED = "inferred"
    VERIFIED = "verified"


class EnrichmentJobStatus(str, Enum):
    """Lifecycle of one enrichment job.

    INCOMPLETE is a terminal state for runs that executed without
    error but could not check every applicable source because
    prerequisite data (and the enrichers that produce it) is still
    missing — e.g. photo collection before any email exists to
    check Gravatar against. It is not a success: next-step
    suggestions stay open and surface the prerequisites.
    """

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"


class FlowExecutionStatus(str, Enum):
    """Lifecycle of one flow execution (a saved flow run once).

    PARTIAL is terminal: at least one step produced a usable
    result and at least one step failed, was incomplete, was
    skipped, had inputs held back by the per-step cap, or
    exceeded the step time budget. CANCELLED means the
    investigator stopped AI work on the sketch mid-run; steps
    that already ran keep their data.
    """

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FlowStepStatus(str, Enum):
    """Lifecycle of one enricher step inside a flow execution.

    SKIPPED means the step never ran because its branch had no
    inputs (an upstream step failed or returned nothing) or the
    execution was cancelled before reaching it. INCOMPLETE
    mirrors the enrichment-job meaning: the enricher ran cleanly
    but could not check every applicable source.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    SKIPPED = "skipped"


class ActivityKind(str, Enum):
    """Kind of one AI-activity feed entry.

    Activity events make AI work visible while it happens: job
    lifecycle transitions, chat tool calls and their outcomes, the
    assistant's between-round narration, post-enrichment reviews,
    prerequisite workflow launches, and investigator stop actions.
    """

    JOB_QUEUED = "job_queued"
    JOB_RUNNING = "job_running"
    JOB_SUCCEEDED = "job_succeeded"
    JOB_FAILED = "job_failed"
    JOB_INCOMPLETE = "job_incomplete"
    JOB_CANCELLED = "job_cancelled"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    AI_REASONING = "ai_reasoning"
    AI_REVIEW = "ai_review"
    WORKFLOW_LAUNCHED = "workflow_launched"
    STOP_REQUESTED = "stop_requested"
    INFO = "info"


class ActivityStatus(str, Enum):
    """Display state of one activity entry."""

    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    INFO = "info"


class MergeCandidateStatus(str, Enum):
    """Review lifecycle of a proposed identity merge."""

    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    FAILED = "failed"
    PARTIAL_FAILURE = "partial_failure"
    # Closed because a sibling merge removed one of its nodes;
    # the pair can never execute (settled-pair carryover).
    SUPERSEDED = "superseded"


class AuditActorType(str, Enum):
    """Who performed an audited action."""

    INVESTIGATOR = "investigator"
    AI_ASSISTANT = "ai_assistant"
    SYSTEM = "system"
    SERVICE = "service"
