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

from ..enums import AuditActorType, EnrichmentJobStatus
from ..models import EnrichmentJob
from ..repositories import EnrichmentJobRepository, SketchRepository
from .audit_service import AuditService
from .base import BaseService
from .exceptions import NotFoundError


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
    ) -> EnrichmentJob:
        """Create a queued job, or return the identical active job."""
        existing = self._job_repo.find_active_duplicate(
            sketch_id, enricher_name, target_node_uuids
        )
        if existing is not None:
            return existing
        sketch = self._sketch_repo.get_by_id(sketch_id)
        job = EnrichmentJob(
            investigation_id=sketch.investigation_id if sketch else None,
            sketch_id=sketch_id,
            enricher_name=enricher_name,
            target_node_uuids=list(target_node_uuids or []),
            target_labels=list(target_labels or []),
            status=EnrichmentJobStatus.QUEUED,
            created_by=created_by,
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
                details={"enricher": enricher_name,
                         "targets": list(target_node_uuids or [])},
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

    def mark_running(self, celery_task_id: str,
                     nodes_before: Optional[int] = None,
                     edges_before: Optional[int] = None) -> Optional[EnrichmentJob]:
        job = self._job_repo.get_by_celery_task(celery_task_id)
        if job is None:
            return None
        job.status = EnrichmentJobStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        job.nodes_before = nodes_before
        job.edges_before = edges_before
        self._commit()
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
        job.status = EnrichmentJobStatus.SUCCEEDED
        job.records_returned = records_returned
        job.nodes_after = nodes_after
        job.edges_after = edges_after
        job.completed_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(job)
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
        job.status = EnrichmentJobStatus.FAILED
        job.error = (error or "")[:4000]
        job.completed_at = datetime.now(timezone.utc)
        self._commit()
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
