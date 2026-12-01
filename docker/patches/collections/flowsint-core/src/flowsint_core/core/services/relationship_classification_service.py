"""
Relationship classification service for Advanced Collections.

One classification row per Neo4j relationship (referenced by its
durable ``uuid``). Re-classifying updates the row in place -- there is
no classification history in Phase 2. Confidence uses the Admiralty
Code (source A-F x credibility 1-6); verification status is a separate
investigator-driven lifecycle field with no automatic promotion.
"""

from __future__ import annotations

from typing import List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ClassificationKind, VerificationStatus
from ..models import RelationshipClassification
from ..repositories import (
    InvestigationRepository,
    RelationshipClassificationRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService
from .exceptions import NotFoundError, ValidationError


VALID_CONFIDENCE_SOURCES = ("A", "B", "C", "D", "E", "F")


class RelationshipClassificationService(SketchScopedService):
    """
    Service for investigator classifications of relationships.

    Permissions: read -> any role; create/update -> Owner/Admin/Editor.
    Setting verification_status to VERIFIED requires the "manage"
    action (Owner/Admin) -- an Editor may classify and set any other
    status, but cannot mark a relationship Verified.
    """

    def __init__(
        self,
        db: Session,
        classification_repo: RelationshipClassificationRepository,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        graph_service_factory=None,
        **kwargs,
    ):
        super().__init__(
            db,
            sketch_repo,
            investigation_repo,
            graph_service_factory=graph_service_factory,
            **kwargs,
        )
        self._classification_repo = classification_repo

    def classify(
        self,
        sketch_id: UUID,
        user_id: UUID,
        relationship_uuid: str,
        classification: ClassificationKind,
        label: Optional[str] = None,
        custom_type: Optional[str] = None,
        verification_status: Optional[VerificationStatus] = None,
        confidence_source: Optional[str] = None,
        confidence_credibility: Optional[int] = None,
        notes: Optional[str] = None,
        valid_from=None,
        valid_until=None,
    ) -> RelationshipClassification:
        """Create or update the classification for one relationship."""
        if verification_status == VerificationStatus.VERIFIED:
            self._get_sketch_with_permission(sketch_id, user_id, ["manage"])
        else:
            self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._validate_confidence(confidence_source, confidence_credibility)
        if valid_from is not None and valid_until is not None and valid_until < valid_from:
            raise ValidationError("valid_until must not precede valid_from")
        if confidence_source is not None:
            confidence_source = confidence_source.upper()
        graph_label = self._validate_relationship_uuid(sketch_id, relationship_uuid)
        if label is None:
            label = graph_label
        elif label != graph_label:
            raise ValidationError(
                f"Label {label!r} does not match the relationship label "
                f"{graph_label!r} in the sketch graph"
            )

        existing = self._classification_repo.get_by_relationship_uuid(
            sketch_id, relationship_uuid
        )
        if existing is not None:
            existing.classification = classification
            existing.label = label
            if custom_type is not None:
                existing.custom_type = custom_type
            if verification_status is not None:
                existing.verification_status = verification_status
            if confidence_source is not None:
                existing.confidence_source = confidence_source
            if confidence_credibility is not None:
                existing.confidence_credibility = confidence_credibility
            if notes is not None:
                existing.notes = notes
            if valid_from is not None:
                existing.valid_from = valid_from
            if valid_until is not None:
                existing.valid_until = valid_until
            self._commit()
            self._refresh(existing)
            return existing

        row = RelationshipClassification(
            sketch_id=sketch_id,
            relationship_uuid=relationship_uuid,
            label=label,
            classification=classification,
            custom_type=custom_type,
            verification_status=verification_status or VerificationStatus.UNVERIFIED,
            confidence_source=confidence_source,
            confidence_credibility=confidence_credibility,
            notes=notes,
            valid_from=valid_from,
            valid_until=valid_until,
            classified_by=user_id,
        )
        self._classification_repo.add(row)
        self._commit()
        self._refresh(row)
        return row

    def get_classification(
        self, sketch_id: UUID, user_id: UUID, relationship_uuid: str
    ) -> RelationshipClassification:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        row = self._classification_repo.get_by_relationship_uuid(
            sketch_id, relationship_uuid
        )
        if row is None:
            raise NotFoundError("Classification not found")
        return row

    def list_classifications(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[RelationshipClassification]:
        """Classifications for the relationships in this sketch's graph."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, edge_uuids, _ = self._graph_uuid_sets(sketch_id)
        return self._classification_repo.get_by_relationship_uuids(
            sketch_id, sorted(edge_uuids)
        )

    def _validate_confidence(
        self,
        confidence_source: Optional[str],
        confidence_credibility: Optional[int],
    ) -> None:
        if confidence_source is not None and (
            not isinstance(confidence_source, str)
            or confidence_source.upper() not in VALID_CONFIDENCE_SOURCES
            or len(confidence_source) != 1
        ):
            raise ValidationError(
                "confidence_source must be a single letter A-F (Admiralty Code)"
            )
        if confidence_credibility is not None and (
            not isinstance(confidence_credibility, int)
            or isinstance(confidence_credibility, bool)
            or not 1 <= confidence_credibility <= 6
        ):
            raise ValidationError(
                "confidence_credibility must be an integer 1-6 (Admiralty Code)"
            )

    def _validate_relationship_uuid(
        self, sketch_id: UUID, relationship_uuid: str
    ) -> str:
        """Reject UUIDs that are not a relationship in the sketch graph.

        Returns the relationship's label (type) as stored in Neo4j.
        """
        _, _, graph = self._graph_uuid_sets(sketch_id)
        for edge in graph.edges:
            if edge.uuid == relationship_uuid:
                return edge.label
        raise ValidationError(
            f"Relationship {relationship_uuid} not found in sketch graph"
        )


def create_relationship_classification_service(
    db: Session,
) -> RelationshipClassificationService:
    return RelationshipClassificationService(
        db=db,
        classification_repo=RelationshipClassificationRepository(db),
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
    )
