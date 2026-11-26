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
