"""Enrichment job management.

A job record is created at launch (duplicate active launches return
the existing job instead of starting a second run), updated by the
Celery task wrapper with terminal status, error, records returned,
and graph-change counts, and linked to the evidence record and
observations its retrieval produced.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import (
    ActivityKind,
    ActivityStatus,
    AuditActorType,
    EnrichmentJobStatus,
)
from ..models import EnrichmentJob
from ..repositories import EnrichmentJobRepository, SketchRepository
from .audit_service import AuditService
from .base import BaseService
from .exceptions import NotFoundError


def record_activity(*args: Any, **kwargs: Any) -> Any:
    """Record an activity event via activity_service (fail-soft).

    Imported lazily so this module stays loadable in contexts
    where the activity tables/services are stubbed or absent;
    activity recording must never break job bookkeeping.
    """
    try:
        from .activity_service import record_activity as _record

        return _record(*args, **kwargs)
    except Exception:
        return None


def clear_stop_flag(*args: Any, **kwargs: Any) -> None:
    """Clear a sketch stop flag via activity_service (fail-soft)."""
    try:
        from .activity_service import clear_stop_flag as _clear

        _clear(*args, **kwargs)
    except Exception:
        pass

_TERMINAL_STATUSES = frozenset({
    EnrichmentJobStatus.SUCCEEDED,
    EnrichmentJobStatus.FAILED,
    EnrichmentJobStatus.INCOMPLETE,
    EnrichmentJobStatus.CANCELLED,
})


def _job_duration_seconds(job: EnrichmentJob) -> Optional[float]:
    """Wall-clock seconds between job start and completion."""
    if job.started_at and job.completed_at:
        return round((job.completed_at - job.started_at).total_seconds(), 1)
    return None


def _record_job_activity(
    job: EnrichmentJob,
    kind: ActivityKind,
    status: ActivityStatus,
    title: str,
    detail: Optional[str] = None,
    extra_meta: Optional[Dict[str, Any]] = None,
) -> None:
    """Record one job-lifecycle activity event (fail-soft)."""
    meta: Dict[str, Any] = {
        "enricher": job.enricher_name,
        "targets": list(job.target_labels or []),
        "records_returned": job.records_returned,
        "duration_seconds": _job_duration_seconds(job),
    }
    if extra_meta:
        meta.update(extra_meta)
    record_activity(
        job.sketch_id,
        kind,
        job.enricher_name,
        title,
        detail=detail,
        meta=meta,
        job_id=job.id,
        status=status,
    )


class EnrichmentJobService(BaseService):
    """Create, track, and read enrichment jobs."""

    def __init__(
        self,
        db: Session,
        job_repo: EnrichmentJobRepository,
        sketch_repo: SketchRepository,
        investigation_repo=None,
        audit_service: Optional[AuditService] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._job_repo = job_repo
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        self._audit = audit_service

    def create_job(
        self,
        sketch_id: UUID,
        enricher_name: str,
        target_node_uuids: List[str],
        target_labels: Optional[List[str]] = None,
        created_by: Optional[UUID] = None,
        clear_stop: bool = True,
        retry_of: Optional[UUID] = None,
        rerun_reason: Optional[str] = None,
        tool_defect: bool = False,
    ) -> EnrichmentJob:
        """Create a queued job, or return the identical active job.

        No-rerun guard (Track H1): a pair with any execution
        record is refused with ``AlreadyExecutedError`` before
        anything is created — this is the backstop under every
        launch endpoint. The exception is an investigator retry
        passed as ``retry_of``; the original job is re-validated
        here (FAILED, INCOMPLETE with reason, or SUCCEEDED only
        under the narrow ``tool_defect`` flag + recorded reason,
        Mat 2026-12-19), and the new job is stamped with its
        retry provenance. The pair stays settled for
        AI/next-step purposes either way.

        Manual launches clear the sketch stop flag (the investigator
        explicitly started new work); automatic workflow launches
        pass ``clear_stop=False`` so a stop-all is not undone by the
        chain it was meant to halt.
        """
        if retry_of is not None:
            from .execution_guard import assert_retryable

            assert_retryable(
                self._get(retry_of),
                investigator_reason=rerun_reason,
                tool_defect=tool_defect is True,
            )
        elif target_node_uuids:
            from .execution_guard import guard_launch

            guard_launch(
                self._db,
                sketch_id,
                enricher_name,
                list(target_node_uuids),
                source="job_service",
                actor_type=(
                    AuditActorType.INVESTIGATOR
                    if created_by else AuditActorType.SYSTEM
                ),
                actor_id=created_by,
            )
        existing = self._job_repo.find_active_duplicate(
            sketch_id, enricher_name, target_node_uuids
        )
        if existing is not None:
            return existing
        if clear_stop:
            clear_stop_flag(sketch_id, db=self._db)
        sketch = self._sketch_repo.get_by_id(sketch_id)
        job = EnrichmentJob(
            investigation_id=sketch.investigation_id if sketch else None,
            sketch_id=sketch_id,
            enricher_name=enricher_name,
            target_node_uuids=list(target_node_uuids or []),
            target_labels=list(target_labels or []),
            status=EnrichmentJobStatus.QUEUED,
            created_by=created_by,
            outcome=(
                {
                    "retry_of": str(retry_of),
                    "retry_initiated_by": (
                        str(created_by) if created_by else None
                    ),
                    **(
                        {"rerun_reason": str(rerun_reason).strip()}
                        if str(rerun_reason or "").strip() else {}
                    ),
                    **(
                        {"tool_defect": True}
                        if tool_defect is True else {}
                    ),
                }
                if retry_of is not None else None
            ),
        )
        self._job_repo.add(job)
        self._commit()
        self._refresh(job)
        _record_job_activity(
            job,
            ActivityKind.JOB_QUEUED,
            ActivityStatus.RUNNING,
            (
                f"Queued {enricher_name} (investigator retry)"
                if retry_of is not None
                else f"Queued {enricher_name}"
            ),
            detail=(
                "Targets: " + ", ".join(target_labels)
                if target_labels else None
            ),
            extra_meta=(
                {
                    "retry_of": str(retry_of),
                    **(
                        {"rerun_reason": str(rerun_reason).strip()}
                        if str(rerun_reason or "").strip() else {}
                    ),
                    **(
                        {"tool_defect": True}
                        if tool_defect is True else {}
                    ),
                }
                if retry_of is not None else None
            ),
        )
        if self._audit:
            self._audit.record(
                action="enrichment.job_created",
                actor_type=AuditActorType.INVESTIGATOR if created_by else AuditActorType.SYSTEM,
                actor_id=created_by,
                sketch_id=sketch_id,
                target_type="enrichment_job",
                target_id=str(job.id),
                details={
                    "enricher": enricher_name,
                    "targets": list(target_node_uuids or []),
                    **(
                        {
                            "retry_of": str(retry_of),
                            "rerun_reason": str(rerun_reason or "").strip(),
                            "tool_defect": tool_defect is True,
                        }
                        if retry_of is not None else {}
                    ),
                },
            )
        return job

    def attach_task(self, job_id: UUID, celery_task_id: str) -> EnrichmentJob:
        job = self._get(job_id)
        job.celery_task_id = celery_task_id
        self._commit()
        self._refresh(job)
        return job

    def merge_outcome(
        self, job_id: UUID, patch: Dict[str, Any]
    ) -> Optional[EnrichmentJob]:
        """Merge keys into a job's outcome JSON without overwriting.

        Used for workflow bookkeeping (chain depth, follow-up job)
        and post-enrichment AI review results recorded after the
        terminal status was written.

        Args:
            job_id: Job to update.
            patch: Top-level outcome keys to set/merge.

        Returns:
            The updated job, or None when missing.
        """
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            return None
        outcome = dict(job.outcome or {})
        for key, value in (patch or {}).items():
            if isinstance(value, dict) and isinstance(outcome.get(key), dict):
                merged = dict(outcome[key])
                merged.update(value)
                outcome[key] = merged
            else:
                outcome[key] = value
        job.outcome = outcome
        self._commit()
        self._refresh(job)
        return job

    def create_flow_step_job(
        self,
        sketch_id: UUID,
        enricher_name: str,
        target_labels: Optional[List[str]] = None,
        created_by: Optional[UUID] = None,
        flow_execution_id: Optional[UUID] = None,
        flow_id: Optional[UUID] = None,
        flow_node_id: Optional[str] = None,
        target_node_uuids: Optional[List[str]] = None,
    ) -> EnrichmentJob:
        """Create a job for one step of a flow execution.

        Unlike ``create_job`` this never dedupes against an active
        manual launch (the flow step must own its own delta) and
        never clears the sketch stop flag (a running flow must not
        undo an investigator stop). The job carries a
        ``workflow`` outcome marker identifying its flow execution
        so post-enrichment follow-ups can tell flow steps apart
        from manual launches. No queued activity event is
        recorded; the flow task records flow-level events instead.

        The step's target UUIDs are recorded (Track H1) so the
        run ledger settles flow-step pairs exactly like manual
        launches; the orchestrator's executed-pair filter runs
        before this is called, so no guard re-check happens here.

        Args:
            sketch_id: Sketch the step runs on.
            enricher_name: Registry name of the step's enricher.
            target_labels: Human-readable labels of step inputs.
            created_by: User who launched the flow.
            flow_execution_id: Owning flow execution, if known.
            flow_id: Saved flow the execution belongs to.
            flow_node_id: Flow-editor node id of the step.
            target_node_uuids: Graph uuids of the step's inputs.

        Returns:
            The created job in QUEUED status.
        """
        sketch = self._sketch_repo.get_by_id(sketch_id)
        job = EnrichmentJob(
            investigation_id=sketch.investigation_id if sketch else None,
            sketch_id=sketch_id,
            enricher_name=enricher_name,
            target_node_uuids=list(target_node_uuids or []),
            target_labels=list(target_labels or []),
            status=EnrichmentJobStatus.QUEUED,
            created_by=created_by,
            outcome={
                "workflow": {
                    "flow_step": True,
                    "flow_execution_id": (
                        str(flow_execution_id) if flow_execution_id else None
                    ),
                    "flow_id": str(flow_id) if flow_id else None,
                    "flow_node_id": flow_node_id,
                }
            },
        )
        self._job_repo.add(job)
        self._commit()
        self._refresh(job)
        if self._audit:
            self._audit.record(
                action="enrichment.job_created",
                actor_type=AuditActorType.INVESTIGATOR if created_by else AuditActorType.SYSTEM,
                actor_id=created_by,
                sketch_id=sketch_id,
                target_type="enrichment_job",
                target_id=str(job.id),
                details={
                    "enricher": enricher_name,
                    "flow_execution_id": (
                        str(flow_execution_id) if flow_execution_id else None
                    ),
                },
            )
        return job

    def mark_running(self, celery_task_id: str,
                     nodes_before: Optional[int] = None,
                     edges_before: Optional[int] = None) -> Optional[EnrichmentJob]:
        """Mark a job running; returns None when it was cancelled.

        A cancelled job (investigator stop, or revoke racing task
        pickup) must not execute: the task wrapper treats a None
        return as "do not run".
        """
        job = self._job_repo.get_by_celery_task(celery_task_id)
        if job is None:
            return None
        return self._apply_running(job, nodes_before, edges_before, activity=True)

    def mark_running_by_id(
        self,
        job_id: UUID,
        nodes_before: Optional[int] = None,
        edges_before: Optional[int] = None,
        activity: bool = True,
    ) -> Optional[EnrichmentJob]:
        """Mark a job running by id (flow steps have no celery task).

        Args:
            job_id: Job to mark running.
            nodes_before: Graph node count before the run.
            edges_before: Graph edge count before the run.
            activity: Record a JOB_RUNNING activity event.

        Returns:
            The job, or None when missing or cancelled.
        """
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            return None
        return self._apply_running(job, nodes_before, edges_before, activity=activity)

    def _apply_running(
        self,
        job: EnrichmentJob,
        nodes_before: Optional[int],
        edges_before: Optional[int],
        activity: bool,
    ) -> Optional[EnrichmentJob]:
        """Shared RUNNING transition; None when the job is cancelled."""
        if job.status == EnrichmentJobStatus.CANCELLED:
            return None
        job.status = EnrichmentJobStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        job.nodes_before = nodes_before
        job.edges_before = edges_before
        self._commit()
        if activity:
            _record_job_activity(
                job,
                ActivityKind.JOB_RUNNING,
                ActivityStatus.RUNNING,
                f"Running {job.enricher_name}",
                detail=(
                    "Targets: " + ", ".join(job.target_labels or [])
                    if job.target_labels else None
                ),
            )
        return job

    def mark_cancelled(self, job_id: UUID) -> Optional[EnrichmentJob]:
        """Close a job as cancelled (investigator stop).

        Terminal jobs are returned unchanged, so cancellation is
        idempotent and a late-finishing thread cannot resurrect a
        cancelled job into succeeded/failed.

        Args:
            job_id: Job to cancel.

        Returns:
            The job, or None when it does not exist.
        """
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            return None
        if job.status in _TERMINAL_STATUSES:
            return job
        job.status = EnrichmentJobStatus.CANCELLED
        job.completed_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(job)
        if self._audit:
            self._audit.record(
                action="enrichment.job_cancelled",
                actor_type=AuditActorType.SYSTEM,
                sketch_id=job.sketch_id,
                target_type="enrichment_job",
                target_id=str(job.id),
                details={"enricher": job.enricher_name},
            )
        return job

    def mark_succeeded(
        self,
        celery_task_id: str,
        records_returned: Optional[int] = None,
        nodes_after: Optional[int] = None,
        edges_after: Optional[int] = None,
    ) -> Optional[EnrichmentJob]:
        job = self._job_repo.get_by_celery_task(celery_task_id)
        if job is None:
            return None
        return self._apply_succeeded(
            job, records_returned, nodes_after, edges_after, activity=True
        )

    def mark_succeeded_by_id(
        self,
        job_id: UUID,
        records_returned: Optional[int] = None,
        nodes_after: Optional[int] = None,
        edges_after: Optional[int] = None,
        activity: bool = True,
    ) -> Optional[EnrichmentJob]:
        """Mark a job succeeded by id (flow steps).

        Args:
            job_id: Job to close as succeeded.
            records_returned: Records the enricher returned.
            nodes_after: Graph node count after the run.
            edges_after: Graph edge count after the run.
            activity: Record a JOB_SUCCEEDED activity event.

        Returns:
            The job, or None when missing. A cancelled job is
            returned unchanged.
        """
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            return None
        return self._apply_succeeded(
            job, records_returned, nodes_after, edges_after, activity=activity
        )

    def _apply_succeeded(
        self,
        job: EnrichmentJob,
        records_returned: Optional[int],
        nodes_after: Optional[int],
        edges_after: Optional[int],
        activity: bool,
    ) -> EnrichmentJob:
        """Shared SUCCEEDED transition (cancelled jobs stay cancelled)."""
        if job.status == EnrichmentJobStatus.CANCELLED:
            # A thread that finished after cancellation must not
            # overwrite the investigator's stop.
            return job
        job.status = EnrichmentJobStatus.SUCCEEDED
        job.records_returned = records_returned
        job.nodes_after = nodes_after
        job.edges_after = edges_after
        job.completed_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(job)
        if activity:
            _record_job_activity(
                job,
                ActivityKind.JOB_SUCCEEDED,
                ActivityStatus.DONE,
                f"{job.enricher_name} finished",
                detail=(
                    f"{records_returned} record(s) returned"
                    if records_returned is not None else None
                ),
                extra_meta={
                    "nodes_before": job.nodes_before,
                    "nodes_after": nodes_after,
                    "edges_before": job.edges_before,
                    "edges_after": edges_after,
                },
            )
        if self._audit:
            self._audit.record(
                action="enrichment.job_succeeded",
                actor_type=AuditActorType.SYSTEM,
                sketch_id=job.sketch_id,
                target_type="enrichment_job",
                target_id=str(job.id),
                details={"enricher": job.enricher_name,
                         "records_returned": records_returned,
                         "nodes_after": nodes_after, "edges_after": edges_after},
            )
        return job

    def mark_incomplete(
        self,
        celery_task_id: str,
        outcome: Dict[str, Any],
        records_returned: Optional[int] = None,
        nodes_after: Optional[int] = None,
        edges_after: Optional[int] = None,
    ) -> Optional[EnrichmentJob]:
        """Close a job as incomplete: ran cleanly, sources unchecked.

        The enricher executed without error but could not check
        every applicable source because prerequisite data is still
        missing. The structured ``outcome`` (reason, sources
        checked/unchecked, suggested prerequisite enrichers) is
        stored on the job; ``error`` stays null because nothing
        failed. Partial graph writes from the run still count —
        the caller records observations/evidence exactly as for a
        succeeded job.

        Args:
            celery_task_id: Celery task id of the run.
            outcome: Structured outcome dict from the enricher.
            records_returned: Records the enricher returned.
            nodes_after: Graph node count after the run.
            edges_after: Graph edge count after the run.

        Returns:
            The updated job, or None when no job matches the task.
        """
        job = self._job_repo.get_by_celery_task(celery_task_id)
        if job is None:
            return None
        return self._apply_incomplete(
            job, outcome, records_returned, nodes_after, edges_after,
            activity=True,
        )

    def mark_incomplete_by_id(
        self,
        job_id: UUID,
        outcome: Dict[str, Any],
        records_returned: Optional[int] = None,
        nodes_after: Optional[int] = None,
        edges_after: Optional[int] = None,
        activity: bool = True,
    ) -> Optional[EnrichmentJob]:
        """Mark a job incomplete by id (flow steps).

        Args:
            job_id: Job to close as incomplete.
            outcome: Structured outcome dict from the enricher.
            records_returned: Records the enricher returned.
            nodes_after: Graph node count after the run.
            edges_after: Graph edge count after the run.
            activity: Record a JOB_INCOMPLETE activity event.

        Returns:
            The job, or None when missing. A cancelled job is
            returned unchanged.
        """
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            return None
        return self._apply_incomplete(
            job, outcome, records_returned, nodes_after, edges_after,
            activity=activity,
        )

    def _apply_incomplete(
        self,
        job: EnrichmentJob,
        outcome: Dict[str, Any],
        records_returned: Optional[int],
        nodes_after: Optional[int],
        edges_after: Optional[int],
        activity: bool,
    ) -> EnrichmentJob:
        """Shared INCOMPLETE transition (cancelled jobs stay cancelled)."""
        if job.status == EnrichmentJobStatus.CANCELLED:
            return job
        job.status = EnrichmentJobStatus.INCOMPLETE
        merged_outcome = dict(outcome or {})
        # Preserve workflow bookkeeping recorded at chain creation
        # (depth, parent job) across the outcome overwrite.
        existing_workflow = (job.outcome or {}).get("workflow")
        if existing_workflow and "workflow" not in merged_outcome:
            merged_outcome["workflow"] = existing_workflow
        job.outcome = merged_outcome
        job.records_returned = records_returned
        job.nodes_after = nodes_after
        job.edges_after = edges_after
        job.completed_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(job)
        if activity:
            _record_job_activity(
                job,
                ActivityKind.JOB_INCOMPLETE,
                ActivityStatus.DONE,
                f"{job.enricher_name} incomplete — sources unchecked",
                detail=str((outcome or {}).get("reason") or "") or None,
                extra_meta={
                    "suggested_prerequisites": list(
                        (outcome or {}).get("suggested_prerequisites") or []
                    ),
                    "sources_unchecked": list(
                        (outcome or {}).get("sources_unchecked") or []
                    ),
                },
            )
        if self._audit:
            self._audit.record(
                action="enrichment.job_incomplete",
                actor_type=AuditActorType.SYSTEM,
                sketch_id=job.sketch_id,
                target_type="enrichment_job",
                target_id=str(job.id),
                details={
                    "enricher": job.enricher_name,
                    "reason": (outcome or {}).get("reason"),
                    "suggested_prerequisites": list(
                        (outcome or {}).get("suggested_prerequisites") or []
                    ),
                    "records_returned": records_returned,
                    "nodes_after": nodes_after, "edges_after": edges_after,
                },
            )
        return job

    def mark_failed(self, celery_task_id: str, error: str) -> Optional[EnrichmentJob]:
        job = self._job_repo.get_by_celery_task(celery_task_id)
        if job is None:
            return None
        return self._apply_failed(job, error, activity=True)

    def mark_failed_by_id(
        self,
        job_id: UUID,
        error: str,
        activity: bool = True,
    ) -> Optional[EnrichmentJob]:
        """Mark a job failed by id (flow steps).

        Args:
            job_id: Job to close as failed.
            error: Error text (truncated to 4000 chars).
            activity: Record a JOB_FAILED activity event.

        Returns:
            The job, or None when missing. A cancelled job is
            returned unchanged.
        """
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            return None
        return self._apply_failed(job, error, activity=activity)

    def _apply_failed(
        self,
        job: EnrichmentJob,
        error: str,
        activity: bool,
    ) -> EnrichmentJob:
        """Shared FAILED transition (cancelled jobs stay cancelled)."""
        if job.status == EnrichmentJobStatus.CANCELLED:
            return job
        job.status = EnrichmentJobStatus.FAILED
        job.error = (error or "")[:4000]
        job.completed_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(job)
        if activity:
            _record_job_activity(
                job,
                ActivityKind.JOB_FAILED,
                ActivityStatus.FAILED,
                f"{job.enricher_name} failed",
                detail=job.error[:1000] if job.error else None,
            )
        if self._audit:
            self._audit.record(
                action="enrichment.job_failed",
                actor_type=AuditActorType.SYSTEM,
                sketch_id=job.sketch_id,
                target_type="enrichment_job",
                target_id=str(job.id),
                details={"enricher": job.enricher_name, "error": job.error},
            )
        return job

    def list_for_sketch(self, sketch_id: UUID, user_id: UUID,
                        limit: int = 100) -> List[EnrichmentJob]:
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["read"])
        return self._job_repo.get_by_sketch(sketch_id, limit=limit)

    def get_job(self, job_id: UUID) -> EnrichmentJob:
        return self._get(job_id)

    def _get(self, job_id: UUID) -> EnrichmentJob:
        job = self._job_repo.get_by_id(job_id)
        if job is None:
            raise NotFoundError("Enrichment job not found")
        return job


def create_enrichment_job_service(db: Session) -> EnrichmentJobService:
    from ..repositories import InvestigationRepository
    from .audit_service import create_audit_service

    return EnrichmentJobService(
        db, EnrichmentJobRepository(db), SketchRepository(db),
        InvestigationRepository(db),
        audit_service=create_audit_service(db),
    )
