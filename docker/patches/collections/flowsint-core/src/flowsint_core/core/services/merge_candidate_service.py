"""Merge candidate review service.

Entity resolution proposes candidates; nothing merges until an
investigator approves. Approval executes through the host API (the
merge engine lives host-side), and the outcome — including partial
failures — is recorded on the candidate for retry and reconciliation.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus, AuditActorType, MergeCandidateStatus
from ..models import MergeCandidate
from ..repositories import MergeCandidateRepository, SketchRepository
from .activity_service import record_activity
from .audit_service import AuditService
from .base import BaseService
from .exceptions import ConflictError, NotFoundError, ValidationError


class MergeCandidateService(BaseService):
    """Persist, decide, and record execution of merge candidates."""

    def __init__(
        self,
        db: Session,
        candidate_repo: MergeCandidateRepository,
        sketch_repo: SketchRepository,
        investigation_repo=None,
        audit_service: Optional[AuditService] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._candidate_repo = candidate_repo
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        self._audit = audit_service

    def propose(
        self,
        sketch_id: UUID,
        node_a_uuid: str,
        node_b_uuid: str,
        node_a_label: Optional[str] = None,
        node_b_label: Optional[str] = None,
        confidence: Optional[float] = None,
        matching_identifiers: Optional[List[Any]] = None,
        conflicting_identifiers: Optional[List[Any]] = None,
        reasons: Optional[List[str]] = None,
        decision_source: Optional[str] = None,
    ) -> MergeCandidate:
        """Create (or return the open) candidate for a node pair."""
        if node_a_uuid == node_b_uuid:
            raise ValidationError("A node cannot merge with itself")
        existing = self._candidate_repo.find_open_pair(
            sketch_id, node_a_uuid, node_b_uuid
        )
        if existing is not None:
            return existing
        candidate = MergeCandidate(
            sketch_id=sketch_id,
            node_a_uuid=node_a_uuid,
            node_b_uuid=node_b_uuid,
            node_a_label=node_a_label,
            node_b_label=node_b_label,
            confidence=confidence,
            matching_identifiers=matching_identifiers or [],
            conflicting_identifiers=conflicting_identifiers or [],
            reasons=reasons or [],
            decision_source=decision_source,
            status=MergeCandidateStatus.PROPOSED,
        )
        self._candidate_repo.add(candidate)
        self._commit()
        self._refresh(candidate)
        return candidate

    def list_for_sketch(
        self, sketch_id: UUID, user_id: UUID,
        status: Optional[MergeCandidateStatus] = None,
    ) -> List[MergeCandidate]:
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["read"])
        return self._candidate_repo.get_by_sketch(sketch_id, status=status)

    def get_candidate(self, candidate_id: UUID) -> MergeCandidate:
        candidate = self._candidate_repo.get_by_id(candidate_id)
        if candidate is None:
            raise NotFoundError("Merge candidate not found")
        return candidate

    def decide(
        self,
        candidate_id: UUID,
        approve: bool,
        user_id: UUID,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> MergeCandidate:
        """Approve or reject a proposed candidate (execution is separate)."""
        candidate = self.get_candidate(candidate_id)
        sketch = self._sketch_repo.get_by_id(candidate.sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["update"])
        if candidate.status not in (
            MergeCandidateStatus.PROPOSED,
            MergeCandidateStatus.FAILED,
            MergeCandidateStatus.PARTIAL_FAILURE,
        ):
            raise ConflictError(
                f"Candidate is {candidate.status.value}; it cannot be decided again"
            )
        candidate.status = (
            MergeCandidateStatus.APPROVED if approve else MergeCandidateStatus.REJECTED
        )
        candidate.decided_by = user_id
        candidate.decided_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(candidate)
        if self._audit:
            self._audit.record(
                action="merge.approved" if approve else "merge.rejected",
                actor_type=actor_type,
                actor_id=user_id,
                sketch_id=candidate.sketch_id,
                target_type="merge_candidate",
                target_id=str(candidate.id),
                details={"node_a": candidate.node_a_uuid,
                         "node_b": candidate.node_b_uuid,
                         "confidence": candidate.confidence},
            )
        record_activity(
            candidate.sketch_id,
            ActivityKind.INFO,
            "investigator",
            (
                f"Merge {'approved' if approve else 'rejected'}: "
                f"{candidate.node_a_label or candidate.node_a_uuid} ↔ "
                f"{candidate.node_b_label or candidate.node_b_uuid}"
            ),
            meta={
                "triage": True,
                "decision": "merge_approved" if approve else "merge_rejected",
                "merge_candidate_id": str(candidate.id),
                "node_a_uuid": candidate.node_a_uuid,
                "node_b_uuid": candidate.node_b_uuid,
                "confidence": candidate.confidence,
            },
            status=ActivityStatus.DONE,
        )
        return candidate

    def record_execution(
        self,
        candidate_id: UUID,
        result: Dict[str, Any],
        actor_id: Optional[UUID] = None,
    ) -> MergeCandidate:
        """Record a host-side merge execution outcome on the candidate."""
        candidate = self.get_candidate(candidate_id)
        status_raw = str(result.get("status") or "").lower()
        if status_raw in ("success", "executed", "merged"):
            candidate.status = MergeCandidateStatus.EXECUTED
        elif status_raw == "partial_failure":
            candidate.status = MergeCandidateStatus.PARTIAL_FAILURE
        else:
            candidate.status = MergeCandidateStatus.FAILED
        candidate.merge_operation_id = result.get("merge_operation_id")
        candidate.execution_result = result
        self._commit()
        self._refresh(candidate)
        if candidate.status == MergeCandidateStatus.EXECUTED:
            self._supersede_siblings(candidate, result)
        if self._audit:
            self._audit.record(
                action=f"merge.{candidate.status.value}",
                actor_type=AuditActorType.SERVICE,
                actor_id=actor_id,
                sketch_id=candidate.sketch_id,
                target_type="merge_candidate",
                target_id=str(candidate.id),
                details={"merge_operation_id": candidate.merge_operation_id,
                         "warnings": result.get("warnings") or []},
            )
        record_activity(
            candidate.sketch_id,
            ActivityKind.INFO,
            "investigator",
            (
                f"Merge {candidate.status.value.replace('_', ' ')}: "
                f"{candidate.node_a_label or candidate.node_a_uuid} ↔ "
                f"{candidate.node_b_label or candidate.node_b_uuid}"
            ),
            meta={
                "triage": True,
                "decision": f"merge_{candidate.status.value}",
                "merge_candidate_id": str(candidate.id),
                "merge_operation_id": candidate.merge_operation_id,
            },
            status=(
                ActivityStatus.DONE
                if candidate.status == MergeCandidateStatus.EXECUTED
                else ActivityStatus.FAILED
            ),
        )
        return candidate

    def _supersede_siblings(
        self, executed: MergeCandidate, result: Dict[str, Any]
    ) -> None:
        """Close open candidates touching the merged-away node.

        After a merge executes, any other PROPOSED candidate
        naming the duplicate node can never execute (its node
        is gone). Leaving it open strands a dead decision in
        the review queue (settled-pair carryover); superseding
        records why it closed. Candidates touching only the
        canonical node stay open — they remain decidable.
        """
        duplicate_uuid = str(result.get("duplicate_uuid") or "")
        if not duplicate_uuid:
            # Host reports carry element ids; fall back to the
            # candidate side that is not the canonical uuid.
            canonical_uuid = str(result.get("canonical_uuid") or "")
            if canonical_uuid == executed.node_a_uuid:
                duplicate_uuid = executed.node_b_uuid
            elif canonical_uuid == executed.node_b_uuid:
                duplicate_uuid = executed.node_a_uuid
        if not duplicate_uuid:
            return
        siblings = self._candidate_repo.find_open_touching(
            executed.sketch_id, duplicate_uuid
        )
        closed = 0
        for sibling in siblings:
            if sibling.id == executed.id:
                continue
            sibling.status = MergeCandidateStatus.SUPERSEDED
            sibling.execution_result = {
                "status": "superseded",
                "superseded_by_candidate_id": str(executed.id),
                "merge_operation_id": executed.merge_operation_id,
                "duplicate_uuid": duplicate_uuid,
            }
            closed += 1
        if closed:
            self._commit()


def create_merge_candidate_service(db: Session) -> MergeCandidateService:
    from ..repositories import InvestigationRepository
    from .audit_service import create_audit_service

    return MergeCandidateService(
        db, MergeCandidateRepository(db), SketchRepository(db),
        InvestigationRepository(db),
        audit_service=create_audit_service(db),
    )
