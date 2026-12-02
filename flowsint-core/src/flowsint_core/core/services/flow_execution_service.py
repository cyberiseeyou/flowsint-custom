"""Flow execution records and per-step bookkeeping.

A flow execution is the durable record of one saved-flow run.
The launch route creates the execution row (QUEUED) before
dispatching the Celery task so the UI can poll it immediately;
the flow task then drives it through RUNNING to a terminal
status derived from its step outcomes.

Each executed step also creates an ``EnrichmentJob`` and runs
the same finalize bookkeeping as a manual enricher launch —
graph-delta recording, retrieval evidence, observations, and
the post-enrichment AI review — so lineage attribution and the
Enrichers tree treat flow steps exactly like manual runs. Two
manual-launch follow-ups are deliberately skipped for flow
steps: prerequisite-workflow launching and follow-up dispatch,
because the flow itself is the chain; launching prerequisites
mid-flow would double-run work the flow already sequences.

Investigator stop controls apply between steps: when AI work
is stopped on the sketch, remaining steps are recorded as
SKIPPED and the execution closes as CANCELLED. Data from
steps that already ran is kept.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import FlowExecutionStatus, FlowStepStatus
from ..models import Flow, FlowExecution, FlowStepExecution
from ..repositories import (
    FlowExecutionRepository,
    InvestigationRepository,
    SketchRepository,
)
from .base import BaseService
from .exceptions import NotFoundError

_MAX_SUMMARY_ITEMS = 10
_MAX_LABEL_CHARS = 120
_LABEL_FIELDS = (
    "nodeLabel",
    "domain",
    "email",
    "value",
    "username",
    "ip",
    "url",
    "name",
    "first_name",
    "phone",
    "address",
)


def _item_label(item: Any) -> str:
    """Best-effort one-line label for a flow input/output item."""
    data: Any = item
    if hasattr(item, "model_dump"):
        try:
            data = item.model_dump(mode="json")
        except Exception:
            data = str(item)
    if isinstance(data, dict):
        for field in _LABEL_FIELDS:
            value = data.get(field)
            if value:
                label = str(value)
                if field == "first_name" and data.get("last_name"):
                    label = f"{label} {data['last_name']}"
                return label[:_MAX_LABEL_CHARS]
        return str(data)[:_MAX_LABEL_CHARS]
    return str(data)[:_MAX_LABEL_CHARS]


def summarize_items(items: Any) -> Dict[str, Any]:
    """Bounded JSON summary of a step's inputs or outputs.

    Args:
        items: The raw input/output payload (list, dict, or
            scalar) passed between flow steps.

    Returns:
        Dict with ``count``, up to ten item ``labels``, and the
        uniform item ``type`` when every item shares one.
    """
    if items is None:
        return {"count": 0, "labels": []}
    if isinstance(items, dict):
        return {"count": 1, "labels": [_item_label(items)], "type": "object"}
    if isinstance(items, (list, tuple)):
        labels = [_item_label(i) for i in list(items)[:_MAX_SUMMARY_ITEMS]]
        types = {type(i).__name__ for i in items}
        summary: Dict[str, Any] = {"count": len(items), "labels": labels}
        if len(types) == 1 and items:
            summary["type"] = types.pop()
        if len(items) > _MAX_SUMMARY_ITEMS:
            summary["truncated"] = True
        return summary
    return {"count": 1, "labels": [_item_label(items)]}


def _count_items(items: Any) -> int:
    """Number of items in a step payload."""
    if items is None:
        return 0
    if isinstance(items, (list, tuple)):
        return len(items)
    return 1


def _iso(value: Optional[datetime]) -> Optional[str]:
    """ISO-8601 string for a datetime, or None."""
    return value.isoformat() if value else None


def serialize_step(step: FlowStepExecution) -> Dict[str, Any]:
    """Serialize one step execution for API responses."""
    return {
        "id": str(step.id),
        "branch_id": step.branch_id,
        "branch_name": step.branch_name,
        "node_id": step.node_id,
        "enricher_name": step.enricher_name,
        "job_id": str(step.job_id) if step.job_id else None,
        "step_index": step.step_index,
        "depth": step.depth,
        "status": step.status,
        "cache_hit": bool(step.cache_hit),
        "items_in": step.items_in,
        "items_out": step.items_out,
        "created_node_count": step.created_node_count,
        "created_edge_count": step.created_edge_count,
        "created_node_ids": list(step.created_node_ids or []),
        "input_summary": step.input_summary,
        "output_summary": step.output_summary,
        "error": step.error,
        "started_at": _iso(step.started_at),
        "completed_at": _iso(step.completed_at),
        "duration_ms": step.duration_ms,
    }


def serialize_execution(
    execution: FlowExecution, include_steps: bool = True
) -> Dict[str, Any]:
    """Serialize one flow execution for API responses."""
    duration_ms: Optional[int] = None
    if execution.started_at and execution.completed_at:
        duration_ms = int(
            (execution.completed_at - execution.started_at).total_seconds() * 1000
        )
    data: Dict[str, Any] = {
        "id": str(execution.id),
        "flow_id": str(execution.flow_id) if execution.flow_id else None,
        "flow_name": execution.flow_name,
        "sketch_id": str(execution.sketch_id),
        "investigation_id": (
            str(execution.investigation_id) if execution.investigation_id else None
        ),
        "celery_task_id": execution.celery_task_id,
        "status": execution.status,
        "target_node_uuids": list(execution.target_node_uuids or []),
        "target_labels": list(execution.target_labels or []),
        "summary": execution.summary,
        "error": execution.error,
        "created_by": str(execution.created_by) if execution.created_by else None,
        "created_at": _iso(execution.created_at),
        "started_at": _iso(execution.started_at),
        "completed_at": _iso(execution.completed_at),
        "duration_ms": duration_ms,
    }
    if include_steps:
        steps = sorted(execution.steps or [], key=lambda s: s.step_index)
        data["steps"] = [serialize_step(s) for s in steps]
    return data


class FlowExecutionService(BaseService):
    """Create, drive, and read flow executions."""

    def __init__(
        self,
        db: Session,
        execution_repo: FlowExecutionRepository,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._execution_repo = execution_repo
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo

    # ----------------------------------------------------------
    # Lifecycle
    # ----------------------------------------------------------

    def create_execution(
        self,
        flow: Flow,
        sketch_id: UUID,
        target_node_uuids: List[str],
        target_labels: Optional[List[str]] = None,
        created_by: Optional[UUID] = None,
    ) -> FlowExecution:
        """Create a QUEUED execution at launch time.

        Args:
            flow: The saved flow being run.
            sketch_id: Sketch the flow runs on.
            target_node_uuids: Graph node uuids selected as inputs.
            target_labels: Human-readable target labels.
            created_by: Launching user.

        Returns:
            The created execution.
        """
        sketch = self._sketch_repo.get_by_id(sketch_id)
        execution = FlowExecution(
            flow_id=flow.id,
            flow_name=flow.name,
            sketch_id=sketch_id,
            investigation_id=sketch.investigation_id if sketch else None,
            status=FlowExecutionStatus.QUEUED.value,
            target_node_uuids=list(target_node_uuids or []),
            target_labels=list(target_labels or []),
            created_by=created_by,
        )
        self._execution_repo.add(execution)
        self._commit()
        self._refresh(execution)
        return execution

    def attach_task(self, execution_id: UUID, celery_task_id: str) -> None:
        """Record the Celery task id driving an execution."""
        execution = self._execution_repo.get_by_id(execution_id)
        if execution is None:
            return
        execution.celery_task_id = celery_task_id
        self._commit()

    def mark_running(self, execution_id: UUID) -> Optional[FlowExecution]:
        """Mark an execution RUNNING (called by the flow task)."""
        execution = self._execution_repo.get_by_id(execution_id)
        if execution is None:
            return None
        execution.status = FlowExecutionStatus.RUNNING.value
        execution.started_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(execution)
        return execution

    def finalize(
        self,
        execution_id: UUID,
        error: Optional[str] = None,
        stopped: bool = False,
    ) -> Optional[FlowExecution]:
        """Close an execution with a status derived from its steps.

        Args:
            execution_id: Execution to finalize.
            error: Task-level error text; forces FAILED.
            stopped: True when the investigator stopped AI work
                mid-run; forces CANCELLED.

        Returns:
            The finalized execution, or None when missing.
        """
        execution = self._execution_repo.get_with_steps(execution_id)
        if execution is None:
            return None
        steps = list(execution.steps or [])
        counts = {
            status.value: sum(1 for s in steps if s.status == status.value)
            for status in FlowStepStatus
        }
        created_nodes = sum(s.created_node_count or 0 for s in steps)
        created_edges = sum(s.created_edge_count or 0 for s in steps)
        execution.summary = {
            "total_steps": len(steps),
            "succeeded": counts[FlowStepStatus.SUCCEEDED.value],
            "incomplete": counts[FlowStepStatus.INCOMPLETE.value],
            "failed": counts[FlowStepStatus.FAILED.value],
            "skipped": counts[FlowStepStatus.SKIPPED.value],
            "created_nodes": created_nodes,
            "created_edges": created_edges,
        }
        if error:
            execution.status = FlowExecutionStatus.FAILED.value
            execution.error = error[:4000]
        elif stopped:
            execution.status = FlowExecutionStatus.CANCELLED.value
        else:
            usable = (
                counts[FlowStepStatus.SUCCEEDED.value]
                + counts[FlowStepStatus.INCOMPLETE.value]
            )
            gaps = (
                counts[FlowStepStatus.FAILED.value]
                + counts[FlowStepStatus.SKIPPED.value]
                + counts[FlowStepStatus.INCOMPLETE.value]
            )
            if usable == 0:
                execution.status = FlowExecutionStatus.FAILED.value
            elif gaps > 0:
                execution.status = FlowExecutionStatus.PARTIAL.value
            else:
                execution.status = FlowExecutionStatus.SUCCEEDED.value
        execution.completed_at = datetime.now(timezone.utc)
        self._commit()
        self._refresh(execution)
        return execution

    # A non-terminal execution with no recorded progress for this
    # long is treated as interrupted (worker restart/crash): its
    # task is gone and will never finalize it. Enricher steps
    # complete in minutes, so an hour of silence is conclusive.
    _STALE_AFTER = timedelta(minutes=60)

    def _last_activity(self, execution: FlowExecution) -> Optional[datetime]:
        """Latest progress timestamp across execution and steps."""
        candidates: List[Optional[datetime]] = [
            execution.started_at or execution.created_at
        ]
        for step in execution.steps or []:
            candidates.append(
                step.completed_at or step.started_at or step.created_at
            )
        present = [c for c in candidates if c is not None]
        if not present:
            return None
        latest = max(present)
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        return latest

    def reap_if_stale(self, execution: FlowExecution) -> bool:
        """Finalize an interrupted execution as failed.

        Called opportunistically on reads so a worker restart
        never leaves an execution polling as "running" forever.
        Running steps are failed with an interruption note; the
        execution summary is recomputed from its steps.

        Args:
            execution: Execution with steps loaded.

        Returns:
            True when the execution was reaped.
        """
        if execution.status not in (
            FlowExecutionStatus.QUEUED.value,
            FlowExecutionStatus.RUNNING.value,
        ):
            return False
        last = self._last_activity(execution)
        now = datetime.now(timezone.utc)
        if last is None or now - last <= self._STALE_AFTER:
            return False
        note = (
            "Worker interrupted — no progress recorded for over "
            "60 minutes (the task likely died with a worker "
            "restart). Re-run the flow to retry."
        )
        for step in execution.steps or []:
            if step.status == FlowStepStatus.RUNNING.value:
                step.status = FlowStepStatus.FAILED.value
                step.error = note
                step.completed_at = now
                if step.started_at is not None:
                    started = step.started_at
                    if started.tzinfo is None:
                        started = started.replace(tzinfo=timezone.utc)
                    step.duration_ms = int(
                        (now - started).total_seconds() * 1000
                    )
        self.finalize(execution.id, error=note)
        return True

    # ----------------------------------------------------------
    # Reads (permission-scoped)
    # ----------------------------------------------------------

    def _check_execution_read(self, execution: FlowExecution, user_id: UUID) -> None:
        """Require read access to the execution's investigation."""
        if execution.investigation_id is not None:
            self._check_permission(user_id, execution.investigation_id, ["read"])
        elif execution.created_by != user_id:
            raise NotFoundError("Flow execution not found")

    def get_execution(
        self, execution_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """One execution with steps, permission-checked.

        Raises:
            NotFoundError: When the execution does not exist.
            PermissionDeniedError: When the user cannot read the
                owning investigation.
        """
        execution = self._execution_repo.get_with_steps(execution_id)
        if execution is None:
            raise NotFoundError("Flow execution not found")
        self._check_execution_read(execution, user_id)
        if self.reap_if_stale(execution):
            execution = self._execution_repo.get_with_steps(execution_id)
        return serialize_execution(execution, include_steps=True)

    def _reap_rows(self, rows: List[FlowExecution]) -> None:
        """Reap stale executions among list rows (loads steps)."""
        for row in rows:
            if row.status in (
                FlowExecutionStatus.QUEUED.value,
                FlowExecutionStatus.RUNNING.value,
            ):
                full = self._execution_repo.get_with_steps(row.id)
                if full is not None and self.reap_if_stale(full):
                    row.status = full.status
                    row.summary = full.summary
                    row.error = full.error
                    row.completed_at = full.completed_at

    def list_for_flow(
        self, flow_id: UUID, user_id: UUID, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Recent executions of a flow visible to the user."""
        rows = self._execution_repo.list_for_flow(flow_id, limit=limit * 2)
        self._reap_rows(rows)
        visible: List[Dict[str, Any]] = []
        for row in rows:
            try:
                self._check_execution_read(row, user_id)
            except Exception:
                continue
            visible.append(serialize_execution(row, include_steps=False))
            if len(visible) >= limit:
                break
        return visible

    def list_for_sketch(
        self, sketch_id: UUID, user_id: UUID, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Recent executions on a sketch (read permission required)."""
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["read"])
        rows = self._execution_repo.list_for_sketch(sketch_id, limit=limit)
        self._reap_rows(rows)
        return [serialize_execution(r, include_steps=False) for r in rows]

    def latest_by_flow(
        self, flow_ids: List[UUID], user_id: UUID
    ) -> Dict[str, Dict[str, Any]]:
        """Latest visible execution per flow (flows-list enrichment)."""
        latest = self._execution_repo.latest_for_flows(flow_ids)
        self._reap_rows(list(latest.values()))
        result: Dict[str, Dict[str, Any]] = {}
        for flow_id, execution in latest.items():
            try:
                self._check_execution_read(execution, user_id)
            except Exception:
                continue
            result[flow_id] = serialize_execution(
                execution, include_steps=False
            )
        return result


class FlowStepRecorder:
    """Records step executions and per-step jobs during a flow run.

    The orchestrator calls the ``step_*`` hooks around each
    enricher execution. Every hook is fail-soft at the call site:
    recording must never break the flow itself. The recorder
    owns one DB session (the flow task's) and commits per hook
    so the execution view sees steps appear live.
    """

    def __init__(
        self,
        db: Session,
        execution_id: UUID,
        sketch_id: str,
        owner_id: Optional[str] = None,
        flow_id: Optional[UUID] = None,
    ):
        self._db = db
        self._execution_id = execution_id
        self._sketch_id = sketch_id
        self._owner_id = owner_id
        self._flow_id = flow_id
        self._step_counter = 0
        # step_id -> (job_id, snapshot_before, counts_before, edges_before, started_monotonic)
        self._open_steps: Dict[UUID, Dict[str, Any]] = {}
        self.stopped = False

    # -- orchestrator hooks ------------------------------------

    def should_stop(self) -> bool:
        """True when the investigator stopped AI work on the sketch."""
        if self.stopped:
            return True
        try:
            from .activity_service import is_stop_requested

            self.stopped = bool(
                is_stop_requested(self._sketch_id, db=self._db)
            )
        except Exception:
            self.stopped = False
        return self.stopped

    def step_started(
        self,
        branch_id: str,
        branch_name: str,
        node_id: str,
        enricher_name: str,
        depth: int,
        inputs: Any,
    ) -> Optional[UUID]:
        """Open a step: create its job and snapshot the graph.

        Returns:
            The step id, or None when recording failed (the flow
            continues unrecorded for this step).
        """
        from . import create_enrichment_job_service

        summary = summarize_items(inputs)
        job_service = create_enrichment_job_service(self._db)
        job = job_service.create_flow_step_job(
            sketch_id=uuid.UUID(self._sketch_id),
            enricher_name=enricher_name,
            target_labels=list(summary.get("labels") or []),
            created_by=uuid.UUID(self._owner_id) if self._owner_id else None,
            flow_execution_id=self._execution_id,
            flow_id=self._flow_id,
            flow_node_id=node_id,
        )
        before, nodes_before, edges_before, edge_map_before = self._snapshot()
        job_service.mark_running_by_id(
            job.id,
            nodes_before=nodes_before,
            edges_before=edges_before,
            activity=False,
        )
        step = FlowStepExecution(
            execution_id=self._execution_id,
            branch_id=branch_id,
            branch_name=branch_name,
            node_id=node_id,
            enricher_name=enricher_name,
            job_id=job.id,
            step_index=self._step_counter,
            depth=depth,
            status=FlowStepStatus.RUNNING.value,
            items_in=_count_items(inputs),
            input_summary=summary,
            started_at=datetime.now(timezone.utc),
        )
        self._step_counter += 1
        self._db.add(step)
        self._db.commit()
        self._db.refresh(step)
        self._open_steps[step.id] = {
            "job_id": job.id,
            "before": before,
            "edge_map_before": edge_map_before,
            "started": time.monotonic(),
        }
        return step.id

    def step_finished(
        self,
        step_id: Optional[UUID],
        outputs: Any,
        enricher: Any = None,
        cache_hit: bool = False,
    ) -> None:
        """Close a step that executed (success or incomplete)."""
        if step_id is None:
            return
        step = self._get_step(step_id)
        if step is None:
            return
        open_state = self._open_steps.pop(step_id, {})
        outcome = getattr(enricher, "_job_outcome", None) if enricher else None
        incomplete = (
            isinstance(outcome, dict) and outcome.get("status") == "incomplete"
        )
        output_summary = summarize_items(outputs)
        if cache_hit:
            self._finish_cache_hit(step, open_state, output_summary)
            return
        created_nodes, created_edges, created_ids = self._finalize_job(
            step, open_state, outputs, outcome, incomplete
        )
        step.status = (
            FlowStepStatus.INCOMPLETE.value
            if incomplete
            else FlowStepStatus.SUCCEEDED.value
        )
        step.items_out = _count_items(outputs)
        step.output_summary = output_summary
        step.created_node_count = created_nodes
        step.created_edge_count = created_edges
        step.created_node_ids = created_ids
        step.completed_at = datetime.now(timezone.utc)
        step.duration_ms = self._duration_ms(open_state)
        self._db.commit()

    def step_failed(self, step_id: Optional[UUID], error: str) -> None:
        """Close a step whose enricher raised."""
        if step_id is None:
            return
        step = self._get_step(step_id)
        if step is None:
            return
        open_state = self._open_steps.pop(step_id, {})
        created_nodes, created_edges, created_ids = self._finalize_failed_job(
            step, open_state, error
        )
        step.status = FlowStepStatus.FAILED.value
        step.error = (error or "")[:4000]
        step.created_node_count = created_nodes
        step.created_edge_count = created_edges
        step.created_node_ids = created_ids
        step.completed_at = datetime.now(timezone.utc)
        step.duration_ms = self._duration_ms(open_state)
        self._db.commit()

    def step_skipped(
        self,
        branch_id: str,
        branch_name: str,
        node_id: str,
        enricher_name: str,
        depth: int,
        reason: str,
    ) -> None:
        """Record a step that never ran (no inputs, or stopped)."""
        step = FlowStepExecution(
            execution_id=self._execution_id,
            branch_id=branch_id,
            branch_name=branch_name,
            node_id=node_id,
            enricher_name=enricher_name,
            job_id=None,
            step_index=self._step_counter,
            depth=depth,
            status=FlowStepStatus.SKIPPED.value,
            items_in=0,
            items_out=0,
            error=reason,
            completed_at=datetime.now(timezone.utc),
            duration_ms=0,
        )
        self._step_counter += 1
        self._db.add(step)
        self._db.commit()

    # -- internals ----------------------------------------------

    def _get_step(self, step_id: UUID) -> Optional[FlowStepExecution]:
        return (
            self._db.query(FlowStepExecution)
            .filter(FlowStepExecution.id == step_id)
            .first()
        )

    def _duration_ms(self, open_state: Dict[str, Any]) -> Optional[int]:
        started = open_state.get("started")
        if started is None:
            return None
        return int((time.monotonic() - started) * 1000)

    def _snapshot(self):
        """Graph snapshot via the enricher task's helper (lazy)."""
        from ...tasks.enricher import _graph_snapshot

        return _graph_snapshot(self._sketch_id)

    def _finish_cache_hit(
        self,
        step: FlowStepExecution,
        open_state: Dict[str, Any],
        output_summary: Dict[str, Any],
    ) -> None:
        """Close a cache-hit step by linking the original step's job.

        The shared branch prefix already ran in this execution;
        its graph writes belong to the original step's job. The
        job created at step start is closed as cancelled-free
        bookkeeping: it is marked succeeded with zero records
        and annotated as a cache reuse, then the step links to
        the original job for lineage display.
        """
        from . import create_enrichment_job_service

        original = (
            self._db.query(FlowStepExecution)
            .filter(
                FlowStepExecution.execution_id == self._execution_id,
                FlowStepExecution.node_id == step.node_id,
                FlowStepExecution.id != step.id,
                FlowStepExecution.status.in_(
                    [
                        FlowStepStatus.SUCCEEDED.value,
                        FlowStepStatus.INCOMPLETE.value,
                    ]
                ),
            )
            .order_by(FlowStepExecution.step_index.asc())
            .first()
        )
        job_service = create_enrichment_job_service(self._db)
        placeholder_job_id = open_state.get("job_id")
        if placeholder_job_id is not None:
            job_service.mark_succeeded_by_id(
                placeholder_job_id, records_returned=0, activity=False
            )
            job_service.merge_outcome(
                placeholder_job_id,
                {"workflow": {"cache_reuse_of_step": (
                    original.step_index if original else None
                )}},
            )
        output_summary = dict(output_summary)
        if original is not None:
            output_summary["reused_from_step"] = original.step_index
            step.job_id = original.job_id
            step.status = original.status
        else:
            step.status = FlowStepStatus.SUCCEEDED.value
        step.cache_hit = True
        step.items_out = output_summary.get("count", 0)
        step.output_summary = output_summary
        step.created_node_count = 0
        step.created_edge_count = 0
        step.created_node_ids = []
        step.completed_at = datetime.now(timezone.utc)
        step.duration_ms = self._duration_ms(open_state)
        self._db.commit()

    def _finalize_job(
        self,
        step: FlowStepExecution,
        open_state: Dict[str, Any],
        outputs: Any,
        outcome: Optional[Dict[str, Any]],
        incomplete: bool,
    ):
        """Job bookkeeping for an executed step (delta/evidence/review).

        Mirrors the manual-launch finalize path: terminal job
        status, exact graph delta, retrieval evidence when the
        graph changed, observations, and the post-enrichment AI
        review. Prerequisite-workflow launching is skipped (the
        flow is the chain), as is the review when AI work was
        stopped on the sketch.

        Returns:
            (created_node_count, created_edge_count, created_node_ids)
        """
        from . import (
            create_enrichment_job_service,
            create_evidence_service,
            create_observation_service,
        )

        job_id = open_state.get("job_id") or step.job_id
        before = open_state.get("before") or {}
        edge_map_before = open_state.get("edge_map_before") or {}
        after, nodes_after, edges_after, edge_map_after = self._snapshot()
        created_ids = sorted(set(after) - set(before))
        created_edge_ids = sorted(set(edge_map_after) - set(edge_map_before))
        records_returned = (
            len(outputs) if isinstance(outputs, list) else None
        )
        job_service = create_enrichment_job_service(self._db)
        if incomplete:
            job = job_service.mark_incomplete_by_id(
                job_id,
                outcome or {},
                records_returned=records_returned,
                nodes_after=nodes_after,
                edges_after=edges_after,
                activity=False,
            )
        else:
            job = job_service.mark_succeeded_by_id(
                job_id,
                records_returned=records_returned,
                nodes_after=nodes_after,
                edges_after=edges_after,
                activity=False,
            )
        if job is None:
            return len(created_ids), len(created_edge_ids), created_ids
        try:
            job_service.merge_outcome(
                job.id,
                {
                    "graph_delta": {
                        "created_node_ids": created_ids,
                        "created_edge_ids": created_edge_ids,
                        "changed_node_ids": sorted(
                            u
                            for u in after
                            if u in before and after[u] != before[u]
                        ),
                    }
                },
            )
        except Exception:
            pass
        sketch_uuid = uuid.UUID(self._sketch_id)
        evidence = None
        if after != before:
            try:
                evidence = create_evidence_service(
                    self._db
                ).create_retrieval_record(
                    sketch_uuid,
                    job.id,
                    step.enricher_name,
                    list(job.target_labels or []),
                    list(job.target_node_uuids or []),
                    records_returned=records_returned,
                    created_by=(
                        uuid.UUID(self._owner_id) if self._owner_id else None
                    ),
                )
            except Exception:
                evidence = None
        try:
            create_observation_service(self._db).record_graph_diff(
                sketch_uuid,
                before,
                after,
                enrichment_job_id=job.id,
                evidence_id=evidence.id if evidence else None,
            )
        except Exception:
            pass
        # Post-enrichment AI review of this step's delta (same
        # doctrine as manual launches), unless AI work is stopped.
        if not self.should_stop():
            try:
                from .post_enrichment_review import review_enrichment_delta

                review_enrichment_delta(
                    self._db, job, before, after, edge_map_before, edge_map_after
                )
            except Exception:
                pass
        return len(created_ids), len(created_edge_ids), created_ids

    def _finalize_failed_job(
        self,
        step: FlowStepExecution,
        open_state: Dict[str, Any],
        error: str,
    ):
        """Job bookkeeping for a failed step (partial writes count)."""
        from . import create_enrichment_job_service

        job_id = open_state.get("job_id") or step.job_id
        before = open_state.get("before") or {}
        edge_map_before = open_state.get("edge_map_before") or {}
        job_service = create_enrichment_job_service(self._db)
        job = job_service.mark_failed_by_id(job_id, error, activity=False)
        created_ids: List[str] = []
        created_edge_ids: List[str] = []
        try:
            after, _na, _ea, edge_map_after = self._snapshot()
            created_ids = sorted(set(after) - set(before))
            created_edge_ids = sorted(
                set(edge_map_after) - set(edge_map_before)
            )
            if job is not None:
                job_service.merge_outcome(
                    job.id,
                    {
                        "graph_delta": {
                            "created_node_ids": created_ids,
                            "created_edge_ids": created_edge_ids,
                            "changed_node_ids": sorted(
                                u
                                for u in after
                                if u in before and after[u] != before[u]
                            ),
                        }
                    },
                )
        except Exception:
            pass
        return len(created_ids), len(created_edge_ids), created_ids


def create_flow_execution_service(db: Session) -> FlowExecutionService:
    """Factory mirroring the other service factories."""
    return FlowExecutionService(
        db=db,
        execution_repo=FlowExecutionRepository(db),
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
    )
