"""Repository for EvidenceRecord and EvidenceLink models."""
from typing import List, Optional
from uuid import UUID

from ..enums import EvidenceTargetType
from ..models import EvidenceLink, EvidenceRecord
from .base import BaseRepository


class EvidenceRepository(BaseRepository[EvidenceRecord]):
    model = EvidenceRecord

    def get_by_sketch(self, sketch_id: UUID) -> List[EvidenceRecord]:
        return (
            self._db.query(EvidenceRecord)
            .filter(EvidenceRecord.sketch_id == sketch_id)
            .order_by(EvidenceRecord.collected_at.desc())
            .all()
        )

    def get_links(self, evidence_id: UUID) -> List[EvidenceLink]:
        return (
            self._db.query(EvidenceLink)
            .filter(EvidenceLink.evidence_id == evidence_id)
            .order_by(EvidenceLink.created_at.asc())
            .all()
        )

    def get_by_target(
        self, sketch_id: UUID, target_uuid: str,
        target_type: Optional[EvidenceTargetType] = None
    ) -> List[EvidenceRecord]:
        """All evidence linked to one target (node/relationship/collection)."""
        query = (
            self._db.query(EvidenceRecord)
            .join(EvidenceLink, EvidenceLink.evidence_id == EvidenceRecord.id)
            .filter(
                EvidenceLink.target_uuid == target_uuid,
                EvidenceRecord.sketch_id == sketch_id,
            )
        )
        if target_type is not None:
            query = query.filter(EvidenceLink.target_type == target_type)
        return query.order_by(EvidenceRecord.collected_at.desc()).all()

    def add_link(self, link: EvidenceLink) -> EvidenceLink:
        self._db.add(link)
        return link

    def get_by_enrichment_job_id(
        self, enrichment_job_id: UUID
    ) -> Optional[EvidenceRecord]:
        """The auto-created run-evidence record for one job, if any.

        Run evidence is one record per enrichment job; when a
        legacy duplicate exists the earliest record wins (the
        service updates it in place rather than adding another).
        """
        return (
            self._db.query(EvidenceRecord)
            .filter(EvidenceRecord.enrichment_job_id == enrichment_job_id)
            .order_by(EvidenceRecord.collected_at.asc())
            .first()
        )

    def get_ids_by_job_ids(
        self, enrichment_job_ids: List[UUID]
    ) -> dict:
        """Map enrichment job id (str) -> run-evidence record id (str).

        Used by the enricher tree to link each run to its
        automatic evidence record without an N+1 query per run.
        """
        if not enrichment_job_ids:
            return {}
        rows = (
            self._db.query(
                EvidenceRecord.enrichment_job_id, EvidenceRecord.id
            )
            .filter(
                EvidenceRecord.enrichment_job_id.in_(enrichment_job_ids)
            )
            .order_by(EvidenceRecord.collected_at.asc())
            .all()
        )
        mapping = {}
        for job_id, evidence_id in rows:
            mapping.setdefault(str(job_id), str(evidence_id))
        return mapping

    def get_by_id_and_sketch(self, evidence_id: UUID, sketch_id: UUID) -> Optional[EvidenceRecord]:
        return (
            self._db.query(EvidenceRecord)
            .filter(EvidenceRecord.id == evidence_id, EvidenceRecord.sketch_id == sketch_id)
            .first()
        )

    def get_link(
        self,
        evidence_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> Optional[EvidenceLink]:
        return (
            self._db.query(EvidenceLink)
            .filter(
                EvidenceLink.evidence_id == evidence_id,
                EvidenceLink.target_type == target_type,
                EvidenceLink.target_uuid == target_uuid,
            )
            .first()
        )

    def remove_link(
        self,
        evidence_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> bool:
        """Unlink evidence from one target. Returns False if absent."""
        link = self.get_link(evidence_id, target_type, target_uuid)
        if link is None:
            return False
        self._db.delete(link)
        return True
