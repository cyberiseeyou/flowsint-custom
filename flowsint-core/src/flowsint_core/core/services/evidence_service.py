"""
Evidence service for Advanced Collections.

Evidence records (documents, sources, notes) are linked to graph
nodes, relationships, or collections by durable UUID. Unlinking
evidence never deletes the record or the target, and deleting a
collection never deletes linked evidence.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import EvidenceTargetType
from ..models import EvidenceLink, EvidenceRecord
from ..repositories import (
    CollectionRepository,
    EvidenceRepository,
    InvestigationRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService
from .exceptions import ConflictError, NotFoundError, ValidationError


class EvidenceService(SketchScopedService):
    """
    Service for evidence records and their links to graph objects.

    Permissions: read -> any role; create/update -> Owner/Admin/Editor.
    Evidence records are user-created and not sketch-owned, so listing
    is by creator; links are validated against the sketch's graph or
    its collections.
    """

    def __init__(
        self,
        db: Session,
        evidence_repo: EvidenceRepository,
        collection_repo: CollectionRepository,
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
        self._evidence_repo = evidence_repo
        self._collection_repo = collection_repo

    # --- Records ---

    def create_record(
        self,
        sketch_id: UUID,
        user_id: UUID,
        title: str,
        source_type: Optional[str] = None,
        source_url: Optional[str] = None,
        description: Optional[str] = None,
    ) -> EvidenceRecord:
        self._get_sketch_with_permission(sketch_id, user_id, ["create"])
        if not title or not title.strip():
            raise ValidationError("Evidence title is required")
        record = EvidenceRecord(
            sketch_id=sketch_id,
            title=title.strip(),
            source_type=source_type,
            source_url=source_url,
            description=description,
            created_by=user_id,
        )
        self._evidence_repo.add(record)
        self._commit()
        self._refresh(record)
        return record

    def create_retrieval_record(
        self,
        sketch_id: UUID,
        job_id: UUID,
        enricher_name: str,
        target_labels: List[str],
        target_node_uuids: List[str],
        records_returned: Optional[int] = None,
        created_by: Optional[UUID] = None,
    ) -> EvidenceRecord:
        """Auto-create the evidence record for one enrichment retrieval.

        System-created (no investigator permission check): the job's
        launch already passed authorization. The record is linked to
        every target node so the retrieval is traceable from the graph.
        """
        targets = ", ".join([t for t in target_labels if t]) or "graph"
        record = EvidenceRecord(
            sketch_id=sketch_id,
            title=f"{enricher_name} retrieval — {targets}",
            source_type="enrichment",
            description=(
                f"Automatic evidence record for enrichment job {job_id} "
                f"({enricher_name}); records returned: "
                f"{records_returned if records_returned is not None else 'unknown'}."
            ),
            created_by=created_by,
            enrichment_job_id=job_id,
        )
        self._evidence_repo.add(record)
        self._flush()
        for node_uuid in target_node_uuids or []:
            self._evidence_repo.add_link(
                EvidenceLink(
                    evidence_id=record.id,
                    target_type=EvidenceTargetType.NODE,
                    target_uuid=node_uuid,
                    link_type="retrieval_target",
                )
            )
        self._commit()
        self._refresh(record)
        return record

    def get_record(
        self, sketch_id: UUID, user_id: UUID, evidence_id: UUID
    ) -> EvidenceRecord:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        return record

    def list_records(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[EvidenceRecord]:
        """Evidence records visible within the authorized sketch."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        return self._evidence_repo.get_by_sketch(sketch_id)

    def list_by_target(
        self,
        sketch_id: UUID,
        user_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> List[EvidenceRecord]:
        """Evidence records linked to one graph object or collection."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        self._validate_target(sketch_id, target_type, target_uuid)
        return self._evidence_repo.get_by_target(sketch_id, target_uuid, target_type)

    def update_record(
        self,
        sketch_id: UUID,
        user_id: UUID,
        evidence_id: UUID,
        updates: Dict[str, Any],
    ) -> EvidenceRecord:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        allowed = {"title", "source_type", "source_url", "description"}
        for key, value in updates.items():
            if key not in allowed:
                continue
            if key == "title":
                if value is not None and not str(value).strip():
                    raise ValidationError("Evidence title cannot be empty")
                value = str(value).strip() if value is not None else value
            setattr(record, key, value)
        self._commit()
        self._refresh(record)
        return record

    # --- Links ---

    def link_evidence(
        self,
        sketch_id: UUID,
        user_id: UUID,
        evidence_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
        link_type: Optional[str] = None,
    ) -> EvidenceLink:
        self._get_sketch_with_permission(sketch_id, user_id, ["create"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        self._validate_target(sketch_id, target_type, target_uuid)
        existing = self._evidence_repo.get_link(
            evidence_id, target_type, target_uuid
        )
        if existing is not None:
            raise ConflictError("Evidence is already linked to this target")
        link = EvidenceLink(
            evidence_id=evidence_id,
            target_type=target_type,
            target_uuid=target_uuid,
            link_type=link_type,
        )
        self._evidence_repo.add_link(link)
        self._commit()
        self._refresh(link)
        return link

    def unlink_evidence(
        self,
        sketch_id: UUID,
        user_id: UUID,
        evidence_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> None:
        """Remove a link. The record and the target are never deleted."""
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        removed = self._evidence_repo.remove_link(
            evidence_id, target_type, target_uuid
        )
        if not removed:
            raise NotFoundError("Evidence link not found")
        self._commit()

    def list_links(
        self, sketch_id: UUID, user_id: UUID, evidence_id: UUID
    ) -> List[EvidenceLink]:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        return self._evidence_repo.get_links(evidence_id)

    def _validate_target(
        self,
        sketch_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> None:
        """Reject link targets that do not exist in this sketch."""
        if target_type == EvidenceTargetType.COLLECTION:
            try:
                collection_id = UUID(target_uuid)
            except ValueError:
                raise ValidationError(
                    f"Collection {target_uuid} not found in this sketch"
                )
            collection = self._collection_repo.get_by_id_and_sketch(
                collection_id, sketch_id
            )
            if collection is None:
                raise ValidationError(
                    f"Collection {target_uuid} not found in this sketch"
                )
            return
        node_uuids, edge_uuids, _ = self._graph_uuid_sets(sketch_id)
        if target_type == EvidenceTargetType.NODE:
            if target_uuid not in node_uuids:
                raise ValidationError(
                    f"Node {target_uuid} not found in sketch graph"
                )
        elif target_type == EvidenceTargetType.RELATIONSHIP:
            if target_uuid not in edge_uuids:
                raise ValidationError(
                    f"Relationship {target_uuid} not found in sketch graph"
                )
        else:
            raise ValidationError(f"Unknown target type: {target_type}")


def create_evidence_service(db: Session) -> EvidenceService:
    return EvidenceService(
        db=db,
        evidence_repo=EvidenceRepository(db),
        collection_repo=CollectionRepository(db),
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
    )
