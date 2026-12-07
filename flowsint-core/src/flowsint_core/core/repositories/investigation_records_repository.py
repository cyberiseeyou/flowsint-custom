"""Repositories for investigation records: audit events, primary
subjects, enrichment jobs, observations, merge candidates, and
contradiction reviews."""
from typing import Any, Dict, List, Optional
from uuid import UUID

from ..enums import EnrichmentJobStatus, MergeCandidateStatus
from ..models import (
    AuditEvent,
    ContradictionReview,
    EnrichmentJob,
    MergeCandidate,
    Observation,
    PrimarySubject,
    SuggestionReview,
)
from .base import BaseRepository


class AuditEventRepository(BaseRepository[AuditEvent]):
    model = AuditEvent

    def get_by_sketch(self, sketch_id: UUID, limit: int = 200) -> List[AuditEvent]:
        return (
            self._db.query(AuditEvent)
            .filter(AuditEvent.sketch_id == sketch_id)
            .order_by(AuditEvent.created_at.desc())
            .limit(limit)
            .all()
        )


class PrimarySubjectRepository(BaseRepository[PrimarySubject]):
    model = PrimarySubject

    def get_by_sketch(self, sketch_id: UUID) -> List[PrimarySubject]:
        return (
            self._db.query(PrimarySubject)
            .filter(PrimarySubject.sketch_id == sketch_id)
            .order_by(PrimarySubject.created_at.asc())
            .all()
        )

    def get_by_node(self, sketch_id: UUID, node_uuid: str) -> Optional[PrimarySubject]:
        return (
            self._db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == node_uuid,
            )
            .first()
        )


class EnrichmentJobRepository(BaseRepository[EnrichmentJob]):
    model = EnrichmentJob

    def get_by_sketch(self, sketch_id: UUID, limit: int = 100) -> List[EnrichmentJob]:
        return (
            self._db.query(EnrichmentJob)
            .filter(EnrichmentJob.sketch_id == sketch_id)
            .order_by(EnrichmentJob.created_at.desc())
            .limit(limit)
            .all()
        )

    def get_by_celery_task(self, celery_task_id: str) -> Optional[EnrichmentJob]:
        return (
            self._db.query(EnrichmentJob)
            .filter(EnrichmentJob.celery_task_id == celery_task_id)
            .first()
        )

    def get_active_by_sketch(self, sketch_id: UUID) -> List[EnrichmentJob]:
        """Queued or running jobs for a sketch, oldest first.

        Args:
            sketch_id: Sketch whose active jobs are wanted.

        Returns:
            Active jobs ordered by creation time ascending.
        """
        return (
            self._db.query(EnrichmentJob)
            .filter(
                EnrichmentJob.sketch_id == sketch_id,
                EnrichmentJob.status.in_(
                    [EnrichmentJobStatus.QUEUED, EnrichmentJobStatus.RUNNING]
                ),
            )
            .order_by(EnrichmentJob.created_at.asc())
            .all()
        )

    def find_active_duplicate(
        self, sketch_id: UUID, enricher_name: str, target_node_uuids: List[str]
    ) -> Optional[EnrichmentJob]:
        """An identical launch that is still queued or running, if any."""
        active = (
            self._db.query(EnrichmentJob)
            .filter(
                EnrichmentJob.sketch_id == sketch_id,
                EnrichmentJob.enricher_name == enricher_name,
                EnrichmentJob.status.in_(
                    [EnrichmentJobStatus.QUEUED, EnrichmentJobStatus.RUNNING]
                ),
            )
            .all()
        )
        wanted = set(target_node_uuids or [])
        for job in active:
            if set(job.target_node_uuids or []) == wanted:
                return job
        return None


class ObservationRepository(BaseRepository[Observation]):
    model = Observation

    def get_by_node(self, sketch_id: UUID, node_uuid: str) -> List[Observation]:
        return (
            self._db.query(Observation)
            .filter(
                Observation.sketch_id == sketch_id,
                Observation.node_uuid == node_uuid,
            )
            .order_by(Observation.collected_at.desc())
            .all()
        )

    def get_by_sketch(self, sketch_id: UUID, limit: int = 1000) -> List[Observation]:
        return (
            self._db.query(Observation)
            .filter(Observation.sketch_id == sketch_id)
            .order_by(Observation.collected_at.desc())
            .limit(limit)
            .all()
        )

    def find_existing(
        self, sketch_id: UUID, node_uuid: str, property_name: str,
        value_text: Optional[str], source: str,
    ) -> Optional[Observation]:
        """Same node/property/value/source already recorded (dedupe)."""
        return (
            self._db.query(Observation)
            .filter(
                Observation.sketch_id == sketch_id,
                Observation.node_uuid == node_uuid,
                Observation.property_name == property_name,
                Observation.value_text == value_text,
                Observation.source == source,
            )
            .first()
        )


class MergeCandidateRepository(BaseRepository[MergeCandidate]):
    model = MergeCandidate

    def get_by_sketch(
        self, sketch_id: UUID, status: Optional[MergeCandidateStatus] = None
    ) -> List[MergeCandidate]:
        query = self._db.query(MergeCandidate).filter(
            MergeCandidate.sketch_id == sketch_id
        )
        if status is not None:
            query = query.filter(MergeCandidate.status == status)
        return query.order_by(MergeCandidate.created_at.desc()).all()

    def find_open_pair(
        self, sketch_id: UUID, a_uuid: str, b_uuid: str
    ) -> Optional[MergeCandidate]:
        """An undecided candidate for the same unordered pair, if any."""
        return (
            self._db.query(MergeCandidate)
            .filter(
                MergeCandidate.sketch_id == sketch_id,
                MergeCandidate.status == MergeCandidateStatus.PROPOSED,
                (
                    (MergeCandidate.node_a_uuid == a_uuid)
                    & (MergeCandidate.node_b_uuid == b_uuid)
                )
                | (
                    (MergeCandidate.node_a_uuid == b_uuid)
                    & (MergeCandidate.node_b_uuid == a_uuid)
                ),
            )
            .first()
        )

    def find_pair(
        self, sketch_id: UUID, a_uuid: str, b_uuid: str
    ) -> Optional[MergeCandidate]:
        """Any candidate for the unordered pair, any status.

        Candidate generators use this to avoid re-proposing a
        pair an investigator already rejected or executed.
        """
        return (
            self._db.query(MergeCandidate)
            .filter(
                MergeCandidate.sketch_id == sketch_id,
                (
                    (MergeCandidate.node_a_uuid == a_uuid)
                    & (MergeCandidate.node_b_uuid == b_uuid)
                )
                | (
                    (MergeCandidate.node_a_uuid == b_uuid)
                    & (MergeCandidate.node_b_uuid == a_uuid)
                ),
            )
            .order_by(MergeCandidate.created_at.desc())
            .first()
        )

    def find_open_touching(
        self, sketch_id: UUID, node_uuid: str
    ) -> List[MergeCandidate]:
        """Open (PROPOSED) candidates touching one node."""
        return (
            self._db.query(MergeCandidate)
            .filter(
                MergeCandidate.sketch_id == sketch_id,
                MergeCandidate.status == MergeCandidateStatus.PROPOSED,
                (MergeCandidate.node_a_uuid == node_uuid)
                | (MergeCandidate.node_b_uuid == node_uuid),
            )
            .all()
        )


class ContradictionReviewRepository(BaseRepository[ContradictionReview]):
    """Persisted AI reviews/resolutions keyed by contradiction key."""

    model = ContradictionReview

    def get_by_sketch(self, sketch_id: UUID) -> List[ContradictionReview]:
        """All review rows for a sketch, newest first.

        Args:
            sketch_id: Sketch whose reviews to list.

        Returns:
            Review rows ordered by creation time descending.
        """
        return (
            self._db.query(ContradictionReview)
            .filter(ContradictionReview.sketch_id == sketch_id)
            .order_by(ContradictionReview.created_at.desc())
            .all()
        )

    def get_by_key(
        self, sketch_id: UUID, contradiction_key: str
    ) -> Optional[ContradictionReview]:
        """The review row for one contradiction key, if any.

        Args:
            sketch_id: Sketch the contradiction belongs to.
            contradiction_key: Stable key from ``contradiction_key``.

        Returns:
            The matching row, or None.
        """
        return (
            self._db.query(ContradictionReview)
            .filter(
                ContradictionReview.sketch_id == sketch_id,
                ContradictionReview.contradiction_key == contradiction_key,
            )
            .first()
        )

    def upsert(
        self,
        sketch_id: UUID,
        contradiction_key: str,
        kind: str,
        verdict: Dict[str, Any],
        model: Optional[str] = None,
        created_by: Optional[UUID] = None,
    ) -> ContradictionReview:
        """Create or replace the verdict for one contradiction key.

        Resolution fields are preserved across re-reviews: a fresh
        verdict never silently un-resolves a contradiction.

        Args:
            sketch_id: Sketch the contradiction belongs to.
            contradiction_key: Stable contradiction key.
            kind: Contradiction kind ("conflicting_values" or
                "identity_conflict").
            verdict: Sanitized verdict dict (includes facts_hash).
            model: LLM model name, or None for deterministic reviews.
            created_by: User who requested the review.

        Returns:
            The persisted row (committed).
        """
        row = self.get_by_key(sketch_id, contradiction_key)
        if row is None:
            row = ContradictionReview(
                sketch_id=sketch_id,
                contradiction_key=contradiction_key,
                kind=kind,
                verdict=verdict,
                model=model,
                created_by=created_by,
            )
            self._db.add(row)
        else:
            row.kind = kind
            row.verdict = verdict
            row.model = model
            if created_by is not None:
                row.created_by = created_by
        self._db.commit()
        self._db.refresh(row)
        return row

    def record_resolution(
        self,
        sketch_id: UUID,
        contradiction_key: str,
        kind: str,
        action: str,
        value: Optional[str],
        resolved_by: Optional[UUID],
        resolved_at: Any,
    ) -> ContradictionReview:
        """Stamp a resolution onto a contradiction's review row.

        Creates a verdict-less row when the investigator resolves a
        contradiction that was never AI-reviewed.

        Args:
            sketch_id: Sketch the contradiction belongs to.
            contradiction_key: Stable contradiction key.
            kind: Contradiction kind.
            action: Resolution action applied.
            value: Accepted value, when applicable.
            resolved_by: Investigator who resolved it.
            resolved_at: Resolution timestamp (timezone-aware).

        Returns:
            The persisted row (committed).
        """
        row = self.get_by_key(sketch_id, contradiction_key)
        if row is None:
            row = ContradictionReview(
                sketch_id=sketch_id,
                contradiction_key=contradiction_key,
                kind=kind,
                verdict={},
            )
            self._db.add(row)
        row.resolved_action = action
        row.resolved_value = value
        row.resolved_by = resolved_by
        row.resolved_at = resolved_at
        self._db.commit()
        self._db.refresh(row)
        return row


class SuggestionReviewRepository(BaseRepository[SuggestionReview]):
    """Persisted investigator decisions on review suggestions."""

    model = SuggestionReview

    def get_by_sketch(self, sketch_id: UUID) -> List[SuggestionReview]:
        """All decision rows for a sketch, newest first.

        Args:
            sketch_id: Sketch whose decisions to list.

        Returns:
            Decision rows ordered by creation time descending.
        """
        return (
            self._db.query(SuggestionReview)
            .filter(SuggestionReview.sketch_id == sketch_id)
            .order_by(SuggestionReview.created_at.desc())
            .all()
        )

    def get_by_key(
        self, sketch_id: UUID, suggestion_key: str
    ) -> Optional[SuggestionReview]:
        """The decision row for one suggestion key, if any.

        Args:
            sketch_id: Sketch the suggestion belongs to.
            suggestion_key: Stable key from ``suggestion_key``.

        Returns:
            The matching row, or None.
        """
        return (
            self._db.query(SuggestionReview)
            .filter(
                SuggestionReview.sketch_id == sketch_id,
                SuggestionReview.suggestion_key == suggestion_key,
            )
            .first()
        )

    def record_decision(
        self,
        sketch_id: UUID,
        suggestion_key: str,
        kind: str,
        status: str,
        label: Optional[str] = None,
        notes: Optional[str] = None,
        decided_by: Optional[UUID] = None,
        decided_at: Any = None,
    ) -> SuggestionReview:
        """Create or replace the decision for one suggestion key.

        Args:
            sketch_id: Sketch the suggestion belongs to.
            suggestion_key: Stable suggestion key.
            kind: Suggestion kind ("relationship" or
                "shared_identifier").
            status: "dismissed" or "accepted".
            label: Relationship label chosen on acceptance.
            notes: Investigator note attached to the decision.
            decided_by: User who made the decision.
            decided_at: Decision timestamp.

        Returns:
            The persisted row (committed).
        """
        row = self.get_by_key(sketch_id, suggestion_key)
        if row is None:
            row = SuggestionReview(
                sketch_id=sketch_id,
                suggestion_key=suggestion_key,
                kind=kind,
                status=status,
            )
            self._db.add(row)
        row.kind = kind
        row.status = status
        row.label = label
        row.notes = notes
        row.decided_by = decided_by
        row.decided_at = decided_at
        self._db.commit()
        self._db.refresh(row)
        return row
