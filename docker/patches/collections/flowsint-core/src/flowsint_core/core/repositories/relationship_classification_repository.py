"""Repository for RelationshipClassification model."""
from typing import List, Optional

from ..enums import ClassificationKind, VerificationStatus
from ..models import RelationshipClassification
from .base import BaseRepository


class RelationshipClassificationRepository(
    BaseRepository[RelationshipClassification]
):
    model = RelationshipClassification

    def get_by_relationship_uuid(
        self, relationship_uuid: str
    ) -> Optional[RelationshipClassification]:
        return (
            self._db.query(RelationshipClassification)
            .filter(
                RelationshipClassification.relationship_uuid == relationship_uuid
            )
            .first()
        )

    def get_by_relationship_uuids(
        self, relationship_uuids: List[str]
    ) -> List[RelationshipClassification]:
        """Classifications for a batch of relationships (e.g. one sketch's
        edges, resolved to their durable uuids by the caller)."""
        if not relationship_uuids:
            return []
        return (
            self._db.query(RelationshipClassification)
            .filter(
                RelationshipClassification.relationship_uuid.in_(relationship_uuids)
            )
            .all()
        )

    def get_by_verification_status(
        self, status: VerificationStatus
    ) -> List[RelationshipClassification]:
        return (
            self._db.query(RelationshipClassification)
            .filter(RelationshipClassification.verification_status == status)
            .order_by(RelationshipClassification.updated_at.desc())
            .all()
        )

    def get_by_classification(
        self, kind: ClassificationKind
    ) -> List[RelationshipClassification]:
        return (
            self._db.query(RelationshipClassification)
            .filter(RelationshipClassification.classification == kind)
            .order_by(RelationshipClassification.updated_at.desc())
            .all()
        )
