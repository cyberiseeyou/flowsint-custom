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

No-rerun rule (Track H1): step jobs record their target node
UUIDs, so the run ledger settles flow executions exactly like
manual launches. A step whose (enricher, target) pairs all
already executed is recorded SKIPPED with reason
``already_executed`` — a designed outcome excluded from the
partial-failure gap count, like condition skips. Cache hits
within one execution link the original step's job and create
no new execution record.

Fan-out is bounded by the per-step input cap (see
``core.flow_limits``): the effective cap is snapshotted on
the execution at launch, inputs beyond it are recorded on
the step as skipped with reason ``input_cap``, and an
execution with cap-skipped or over-budget (timed-out) steps
finalizes as PARTIAL rather than SUCCEEDED. The step time
budget is derived on read — a running step past the budget
serializes as timed-out — and never kills the underlying
job, which keeps its own lifecycle.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import FlowExecutionStatus, FlowStepStatus
from ..flow_limits import item_label, resolve_max_step_inputs, step_timeout
from ..models import Flow, FlowExecution, FlowStepExecution
from ..repositories import (
    FlowExecutionRepository,
    InvestigationRepository,
    SketchRepository,
)
from .base import BaseService
from .exceptions import NotFoundError

_MAX_SUMMARY_ITEMS = 10


def _item_label(item: Any) -> str:
    """Best-effort one-line label for a flow input/output item."""
    return item_label(item)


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


def summarize_skipped_inputs(
    skipped: List[Any], cap: Optional[int]
) -> Dict[str, Any]:
    """Bounded record of inputs held back by the per-step cap.

    Args:
        skipped: The items the cap skipped for one step.
        cap: The cap that applied (0/None only when uncapped,
            in which case there is nothing to summarize).

    Returns:
        Dict with ``reason`` (``input_cap``), the ``cap``,
        total ``count``, up to ten sample ``labels``, and
        ``truncated`` when samples were cut.
    """
    summary: Dict[str, Any] = {
        "reason": "input_cap",
        "cap": cap,
        "count": len(skipped),
        "labels": [_item_label(i) for i in skipped[:_MAX_SUMMARY_ITEMS]],
    }
    if len(skipped) > _MAX_SUMMARY_ITEMS:
        summary["truncated"] = True
    return summary


def step_timed_out(
    step: FlowStepExecution, now: Optional[datetime] = None
) -> bool:
    """True when a step exceeded the flow step time budget.

    Derived, never persisted: a completed step is timed out
    when its recorded duration exceeds the budget; a running
    step is timed out once its elapsed time does. The budget
    is a display/status guard — the underlying job is never
    killed by it.

    Args:
        step: The step execution to evaluate.
        now: Reference time for running steps (defaults to
            the current UTC time).

    Returns:
        Whether the step is over budget.
    """
    budget_ms = int(step_timeout().total_seconds() * 1000)
    if step.duration_ms is not None:
        return step.duration_ms > budget_ms
    if step.status == FlowStepStatus.RUNNING.value and step.started_at:
        started = step.started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        reference = now or datetime.now(timezone.utc)
        return (reference - started).total_seconds() * 1000 > budget_ms
    return False


def _count_items(items: Any) -> int:
    """Number of items in a step payload."""
    if items is None:
        return 0
    if isinstance(items, (list, tuple)):
        return len(items)
    return 1


def is_condition_skip(step: FlowStepExecution) -> bool:
    """True when a step was skipped by its own conditions.

    Condition skips are designed recipe outcomes (the recipe
    decided this step should not run), not coverage gaps: they
    do not make an execution partial the way failure-driven
    skips do.
    """
    if step.status != FlowStepStatus.SKIPPED.value:
        return False
    summary = step.condition_summary or {}
    reason = summary.get("skip_reason") or ""
    return isinstance(reason, str) and reason.startswith("condition_")


def is_already_executed_skip(step: FlowStepExecution) -> bool:
    """True when a step was skipped by the no-rerun rule.

    Every (enricher, target) pair of the step already had an
    execution record, so the step correctly did nothing — a
    designed outcome, not a coverage gap (Track H1).
    """
    if step.status != FlowStepStatus.SKIPPED.value:
        return False
    summary = step.condition_summary or {}
    reason = summary.get("skip_reason") or ""
    return isinstance(reason, str) and reason.startswith(
        "already_executed"
    )


def _iso(value: Optional[datetime]) -> Optional[str]:
    """ISO-8601 string for a datetime, or None."""
    return value.isoformat() if value else None


def serialize_step(step: FlowStepExecution) -> Dict[str, Any]:
    """Serialize one step execution for API responses."""
    summary = step.condition_summary or {}
    evidence_id = summary.get("original_evidence_id") if isinstance(
        summary, dict
    ) else None
    return {
        "id": str(step.id),
        "branch_id": step.branch_id,
        "branch_name": step.branch_name,
        "node_id": step.node_id,
        "flow_step_id": step.flow_step_id,
        "step_label": step.step_label,
        "enricher_name": step.enricher_name,
        "job_id": str(step.job_id) if step.job_id else None,
        # For already_executed skips: the settled run's evidence.
        "evidence_id": evidence_id,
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
        "skipped_input_count": step.skipped_input_count,
        "skipped_input_summary": step.skipped_input_summary,
        # Step-condition evaluation (conditional recipes);
        # null when the step carried no conditions.
        "condition_summary": step.condition_summary,
        # Derived on read: the step ran (or is running) past
        # the step time budget. The job itself is untouched.
        "timed_out": step_timed_out(step),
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
        "max_step_inputs": execution.max_step_inputs,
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


_UUID_RE = None


def _uuid_pattern():
    """Compiled UUID matcher (lazy to keep module import light)."""
    global _UUID_RE
    if _UUID_RE is None:
        import re

        _UUID_RE = re.compile(
            r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
        )
    return _UUID_RE


def item_uuid(item: Any) -> Optional[str]:
    """Durable graph uuid of one flow item, when it carries one.

    Flow inputs are entity dicts (launch targets carry ``uuid``;
    downstream outputs may carry ``uuid``/``node_uuid``). Only
    UUID-shaped values count — element ids and labels never
    settle a pair.
    """
    if isinstance(item, dict):
        for key in ("uuid", "node_uuid", "id"):
            value = item.get(key)
            if isinstance(value, str) and _uuid_pattern().match(
                value.strip()
            ):
                return value.strip()
        return None
    if isinstance(item, str) and _uuid_pattern().match(item.strip()):
        return item.strip()
    return None


def uuids_from_items(items: Any) -> List[str]:
    """Ordered unique target uuids carried by flow items."""
    seen: List[str] = []
    if isinstance(items, (list, tuple)):
        candidates = list(items)
    elif items is None:
        candidates = []
    else:
        candidates = [items]
    for item in candidates:
        value = item_uuid(item)
        if value and value not in seen:
            seen.append(value)
    return seen


def filter_items_by_uuids(
    items: Any, keep_uuids: List[str]
) -> Any:
    """Keep items whose uuid is in keep_uuids (uuid-less kept)."""
    keep = set(keep_uuids)
    if isinstance(items, (list, tuple)):
        return [
            item
            for item in items
            if item_uuid(item) is None or item_uuid(item) in keep
        ]
    return items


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
        max_step_inputs: Optional[int] = None,
    ) -> FlowExecution:
        """Create a QUEUED execution at launch time.

        Args:
            flow: The saved flow being run.
            sketch_id: Sketch the flow runs on.
            target_node_uuids: Graph node uuids selected as inputs.
            target_labels: Human-readable target labels.
            created_by: Launching user.
            max_step_inputs: Effective per-step input cap to
                snapshot; resolved from the flow's setting
                (then env/default) when not given.

        Returns:
            The created execution.
        """
        sketch = self._sketch_repo.get_by_id(sketch_id)
        effective_cap = resolve_max_step_inputs(
            flow.max_step_inputs if max_step_inputs is None else max_step_inputs
        )
        execution = FlowExecution(
            flow_id=flow.id,
            flow_name=flow.name,
            sketch_id=sketch_id,
            investigation_id=sketch.investigation_id if sketch else None,
            status=FlowExecutionStatus.QUEUED.value,
            target_node_uuids=list(target_node_uuids or []),
            target_labels=list(target_labels or []),
            max_step_inputs=effective_cap,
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
        # Cap-skipped and over-budget steps produced usable
        # results but did not cover everything: they make the
        # execution partial, never failed.
        capped_steps = sum(
            1 for s in steps if (s.skipped_input_count or 0) > 0
        )
        skipped_inputs = sum(s.skipped_input_count or 0 for s in steps)
        timed_out_steps = sum(1 for s in steps if step_timed_out(s))
        # Conditional recipes: steps carrying conditions, steps
        # skipped by their conditions, and inputs the filters
        # removed. Condition skips are designed outcomes, so
        # they are excluded from the gap count below.
        conditioned_steps = sum(1 for s in steps if s.condition_summary)
        condition_skipped_steps = sum(1 for s in steps if is_condition_skip(s))
        # No-rerun skips are designed outcomes too: the pair
        # already executed, so the step correctly did nothing.
        already_executed_skipped_steps = sum(
            1 for s in steps if is_already_executed_skip(s)
        )
        condition_filtered_inputs = sum(
            (s.condition_summary or {}).get("filtered_count") or 0
            for s in steps
        )
        execution.summary = {
            "total_steps": len(steps),
            "succeeded": counts[FlowStepStatus.SUCCEEDED.value],
            "incomplete": counts[FlowStepStatus.INCOMPLETE.value],
            "failed": counts[FlowStepStatus.FAILED.value],
            "skipped": counts[FlowStepStatus.SKIPPED.value],
            "capped_steps": capped_steps,
            "skipped_inputs": skipped_inputs,
            "timed_out_steps": timed_out_steps,
            "conditioned_steps": conditioned_steps,
            "condition_skipped_steps": condition_skipped_steps,
            "already_executed_skipped_steps": (
                already_executed_skipped_steps
            ),
            "condition_filtered_inputs": condition_filtered_inputs,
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
                - condition_skipped_steps
                - already_executed_skipped_steps
                + counts[FlowStepStatus.INCOMPLETE.value]
                + capped_steps
                + timed_out_steps
            )
            if usable == 0 and gaps > 0:
                execution.status = FlowExecutionStatus.FAILED.value
            elif gaps > 0:
                execution.status = FlowExecutionStatus.PARTIAL.value
            else:
                # Includes the all-condition-skips case: the
                # recipe ran and correctly decided nothing
                # needed to execute.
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
        skipped_inputs: Optional[List[Any]] = None,
        max_step_inputs: Optional[int] = None,
        flow_step_id: Optional[str] = None,
        step_label: Optional[str] = None,
        condition_summary: Optional[Dict[str, Any]] = None,
    ) -> Optional[UUID]:
        """Open a step: create its job and snapshot the graph.

        Args:
            branch_id: Branch the step belongs to.
            branch_name: Human-readable branch name.
            node_id: Flow-editor node id.
            enricher_name: Registry name of the enricher.
            depth: Position within the branch (0-based).
            inputs: The inputs the step will process (already
                condition-filtered, then bounded by the cap).
            skipped_inputs: Items the cap held back from this
                step; recorded on the step with reason
                ``input_cap`` so they stay visible.
            max_step_inputs: The cap that applied.
            flow_step_id: Stable step UUID from the schema.
            step_label: Step display name snapshot.
            condition_summary: The step's condition evaluation
                (filters applied before the cap), when the
                step carried conditions.

        Returns:
            The step id, or None when recording failed (the flow
            continues unrecorded for this step).
        """
        from . import create_enrichment_job_service

        summary = summarize_items(inputs)
        skipped = list(skipped_inputs or [])
        skipped_summary = (
            summarize_skipped_inputs(skipped, max_step_inputs)
            if skipped
            else None
        )
        job_service = create_enrichment_job_service(self._db)
        job = job_service.create_flow_step_job(
            sketch_id=uuid.UUID(self._sketch_id),
            enricher_name=enricher_name,
            target_labels=list(summary.get("labels") or []),
            target_node_uuids=uuids_from_items(inputs) or None,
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
            flow_step_id=flow_step_id,
            step_label=step_label,
            enricher_name=enricher_name,
            job_id=job.id,
            step_index=self._step_counter,
            depth=depth,
            status=FlowStepStatus.RUNNING.value,
            items_in=_count_items(inputs),
            input_summary=summary,
            skipped_input_count=len(skipped) if skipped else None,
            skipped_input_summary=skipped_summary,
            condition_summary=condition_summary,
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
            "skipped_summary": skipped_summary,
            "condition_summary": condition_summary,
        }
        return step.id

    def step_cache_hit(
        self,
        branch_id: str,
        branch_name: str,
        node_id: str,
        enricher_name: str,
        depth: int,
        inputs: Any,
        outputs: Any,
        flow_step_id: Optional[str] = None,
        step_label: Optional[str] = None,
        condition_summary: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Record a step served from this execution's cache.

        The shared branch prefix already executed in this
        execution; the step links the original step's job and
        creates NO new job — a cache reuse is not a new
        execution record (no-rerun rule).

        Returns:
            The original step's created-node count (for
            ``if_new_nodes`` branch tracking).
        """
        identity_filter = (
            FlowStepExecution.flow_step_id == flow_step_id
            if flow_step_id
            else FlowStepExecution.node_id == node_id
        )
        original = (
            self._db.query(FlowStepExecution)
            .filter(
                FlowStepExecution.execution_id == self._execution_id,
                identity_filter,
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
        output_summary = summarize_items(outputs)
        if original is not None:
            output_summary["reused_from_step"] = original.step_index
        merged_condition = dict(condition_summary or {})
        merged_condition.setdefault("cache_hit", True)
        step = FlowStepExecution(
            execution_id=self._execution_id,
            branch_id=branch_id,
            branch_name=branch_name,
            node_id=node_id,
            flow_step_id=flow_step_id,
            step_label=step_label,
            enricher_name=enricher_name,
            job_id=original.job_id if original else None,
            step_index=self._step_counter,
            depth=depth,
            status=(
                original.status
                if original
                else FlowStepStatus.SUCCEEDED.value
            ),
            items_in=_count_items(inputs),
            items_out=_count_items(outputs),
            input_summary=summarize_items(inputs),
            output_summary=output_summary,
            condition_summary=merged_condition,
            cache_hit=True,
            created_node_count=0,
            created_edge_count=0,
            created_node_ids=[],
            started_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
            duration_ms=0,
        )
        self._step_counter += 1
        self._db.add(step)
        self._db.commit()
        return (original.created_node_count or 0) if original else 0

    def step_finished(
        self,
        step_id: Optional[UUID],
        outputs: Any,
        enricher: Any = None,
        cache_hit: bool = False,
    ) -> Optional[int]:
        """Close a step that executed (success or incomplete).

        Returns:
            Graph nodes this step created (for the orchestrator's
            ``if_new_nodes`` branch tracking). Cache hits report
            the original step's created count — the shared
            prefix did create those nodes — while the step row
            itself records zero to avoid double-counting
            execution totals. None when the step is unknown.
        """
        if step_id is None:
            return None
        step = self._get_step(step_id)
        if step is None:
            return None
        open_state = self._open_steps.pop(step_id, {})
        outcome = getattr(enricher, "_job_outcome", None) if enricher else None
        incomplete = (
            isinstance(outcome, dict) and outcome.get("status") == "incomplete"
        )
        failed = (
            isinstance(outcome, dict) and outcome.get("status") == "failed"
        )
        enricher_payload = (
            getattr(enricher, "_evidence_payload", None) if enricher else None
        )
        output_summary = summarize_items(outputs)
        if cache_hit:
            return self._finish_cache_hit(step, open_state, output_summary)
        if failed:
            # execute() caught a crash inside the step: close it
            # failed (retryable) with attempt evidence instead of
            # reporting a succeeded step with no outputs.
            error = str(
                outcome.get("error")
                or outcome.get("reason")
                or f"enricher {step.enricher_name} failed"
            )
            created_nodes, created_edges, created_ids = (
                self._finalize_failed_job(
                    step, open_state, error,
                    enricher_payload=enricher_payload,
                )
            )
            step.status = FlowStepStatus.FAILED.value
            step.error = error[:4000]
            step.items_out = _count_items(outputs)
            step.output_summary = output_summary
            step.created_node_count = created_nodes
            step.created_edge_count = created_edges
            step.created_node_ids = created_ids
            step.completed_at = datetime.now(timezone.utc)
            step.duration_ms = self._duration_ms(open_state)
            self._db.commit()
            return created_nodes
        created_nodes, created_edges, created_ids = self._finalize_job(
            step, open_state, outputs, outcome, incomplete,
            enricher_payload=enricher_payload,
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
        return created_nodes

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
        flow_step_id: Optional[str] = None,
        step_label: Optional[str] = None,
        condition_summary: Optional[Dict[str, Any]] = None,
        items_in: int = 0,
    ) -> None:
        """Record a step that never ran (no inputs, or stopped).

        Condition skips pass ``condition_summary`` carrying the
        machine ``skip_reason`` (``condition_*``) so finalize
        can tell designed recipe outcomes from failure gaps;
        ``items_in`` records how many inputs the conditions
        evaluated.

        ``already_executed`` skips additionally carry the
        original run's reference: the step links the settled
        pair's latest job and each executed payload gains its
        run-evidence id, so the execution view can jump from
        the skip to the evidence of the run that settled it.
        """
        job_id = None
        summary = condition_summary
        if isinstance(summary, dict) and str(
            summary.get("skip_reason") or ""
        ).startswith("already_executed"):
            summary, job_id = self._attach_executed_references(summary)
        step = FlowStepExecution(
            execution_id=self._execution_id,
            branch_id=branch_id,
            branch_name=branch_name,
            node_id=node_id,
            flow_step_id=flow_step_id,
            step_label=step_label,
            enricher_name=enricher_name,
            job_id=job_id,
            step_index=self._step_counter,
            depth=depth,
            status=FlowStepStatus.SKIPPED.value,
            items_in=items_in,
            items_out=0,
            condition_summary=summary,
            error=reason,
            completed_at=datetime.now(timezone.utc),
            duration_ms=0,
        )
        self._step_counter += 1
        self._db.add(step)
        self._db.commit()

    def condition_evaluated(
        self,
        branch_id: str,
        branch_name: str,
        node_id: str,
        depth: int,
        condition_summary: Dict[str, Any],
        items_in: int,
        items_out: int,
        flow_step_id: Optional[str] = None,
        step_label: Optional[str] = None,
    ) -> None:
        """Record an If (condition) step's routing decision.

        Condition steps create no enrichment job — they only
        route inputs — so the step row closes immediately as
        succeeded with the evaluation summary (per-condition
        counts and the track this branch took).
        """
        step = FlowStepExecution(
            execution_id=self._execution_id,
            branch_id=branch_id,
            branch_name=branch_name,
            node_id=node_id,
            flow_step_id=flow_step_id,
            step_label=step_label or "If",
            enricher_name="flow_condition",
            job_id=None,
            step_index=self._step_counter,
            depth=depth,
            status=FlowStepStatus.SUCCEEDED.value,
            items_in=items_in,
            items_out=items_out,
            condition_summary=condition_summary,
            started_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
            duration_ms=0,
        )
        self._step_counter += 1
        self._db.add(step)
        self._db.commit()

    # -- internals ----------------------------------------------

    def _attach_executed_references(
        self, summary: Dict[str, Any]
    ):
        """Attach original job/evidence refs to an executed skip.

        The orchestrator's ``executed`` payloads already carry
        each settled pair's latest ``job_id``; this resolves the
        matching run-evidence ids and returns (summary, job_id)
        where job_id is the first settled pair's job (the step
        links it so lineage/evidence navigation works from the
        skip). Fail-soft: lookup errors leave the summary as-is.
        """
        enriched = dict(summary)
        executed = [
            dict(entry) if isinstance(entry, dict) else entry
            for entry in (enriched.get("executed") or [])
        ]
        job_ids: List[UUID] = []
        for entry in executed:
            if isinstance(entry, dict) and entry.get("job_id"):
                try:
                    job_ids.append(uuid.UUID(str(entry["job_id"])))
                except (ValueError, TypeError):
                    continue
        evidence_by_job: Dict[str, str] = {}
        if job_ids:
            try:
                from ..repositories import EvidenceRepository

                evidence_by_job = EvidenceRepository(
                    self._db
                ).get_ids_by_job_ids(job_ids)
            except Exception:
                evidence_by_job = {}
        for entry in executed:
            if isinstance(entry, dict) and entry.get("job_id"):
                evidence_id = evidence_by_job.get(str(entry["job_id"]))
                if evidence_id:
                    entry["evidence_id"] = evidence_id
        enriched["executed"] = executed
        first_job_id = job_ids[0] if job_ids else None
        if first_job_id is not None:
            enriched["original_job_id"] = str(first_job_id)
            original_evidence = evidence_by_job.get(str(first_job_id))
            if original_evidence:
                enriched["original_evidence_id"] = original_evidence
        return enriched, first_job_id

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

    def _merge_cap_outcome(
        self, job_service: Any, job_id: Any, open_state: Dict[str, Any]
    ) -> None:
        """Annotate a step job when the input cap held items back.

        Keeps lineage honest: the job processed a capped subset,
        and its outcome says how much was skipped and why.
        """
        skipped_summary = open_state.get("skipped_summary")
        if not skipped_summary or job_id is None:
            return
        try:
            job_service.merge_outcome(
                job_id,
                {
                    "workflow": {
                        "input_cap": {
                            "cap": skipped_summary.get("cap"),
                            "skipped": skipped_summary.get("count"),
                            "reason": "input_cap",
                        }
                    }
                },
            )
        except Exception:
            pass

    def _merge_condition_outcome(
        self, job_service: Any, job_id: Any, open_state: Dict[str, Any]
    ) -> None:
        """Annotate a step job when conditions filtered its inputs.

        Keeps lineage honest, mirroring the cap annotation: the
        job processed the condition-filtered subset, and its
        outcome records what the filters removed and why.
        """
        condition_summary = open_state.get("condition_summary")
        if not condition_summary or job_id is None:
            return
        if not condition_summary.get("filtered_count"):
            return
        try:
            job_service.merge_outcome(
                job_id,
                {
                    "workflow": {
                        "conditions": {
                            "filtered": condition_summary.get(
                                "filtered_count"
                            ),
                            "kept": condition_summary.get("kept_count"),
                            "reasons": sorted(
                                {
                                    c.get("reason")
                                    for c in condition_summary.get(
                                        "conditions", []
                                    )
                                    if c.get("reason")
                                }
                            ),
                        }
                    }
                },
            )
        except Exception:
            pass

    def _finish_cache_hit(
        self,
        step: FlowStepExecution,
        open_state: Dict[str, Any],
        output_summary: Dict[str, Any],
    ) -> int:
        """Close a cache-hit step by linking the original step's job.

        The shared branch prefix already ran in this execution;
        its graph writes belong to the original step's job. The
        job created at step start is closed as cancelled-free
        bookkeeping: it is marked succeeded with zero records
        and annotated as a cache reuse, then the step links to
        the original job for lineage display.

        Returns:
            The original step's created-node count, for the
            orchestrator's ``if_new_nodes`` branch tracking
            (the step row itself records zero).
        """
        from . import create_enrichment_job_service

        # Prefer the stable step identity; fall back to the
        # editor node id for executions recorded before step
        # IDs existed.
        identity_filter = (
            FlowStepExecution.flow_step_id == step.flow_step_id
            if step.flow_step_id
            else FlowStepExecution.node_id == step.node_id
        )
        original = (
            self._db.query(FlowStepExecution)
            .filter(
                FlowStepExecution.execution_id == self._execution_id,
                identity_filter,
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
            self._merge_cap_outcome(job_service, placeholder_job_id, open_state)
            self._merge_condition_outcome(
                job_service, placeholder_job_id, open_state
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
        return (original.created_node_count or 0) if original else 0

    def _finalize_job(
        self,
        step: FlowStepExecution,
        open_state: Dict[str, Any],
        outputs: Any,
        outcome: Optional[Dict[str, Any]],
        incomplete: bool,
        enricher_payload: Optional[Dict[str, Any]] = None,
    ):
        """Job bookkeeping for an executed step (delta/evidence/review).

        Mirrors the manual-launch finalize path: terminal job
        status, exact graph delta, automatic run evidence for
        every outcome (including no-change steps), observations,
        and the post-enrichment AI review. Prerequisite-workflow
        launching is skipped (the flow is the chain), as is the
        review when AI work was stopped on the sketch.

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
            # Direct-fetch audit (Track I1): merge the audit
            # keys onto the succeeded job outcome.
            if job is not None and isinstance(outcome, dict) and outcome.get("direct_fetch"):
                try:
                    job_service.merge_outcome(job.id, {
                        "direct_fetch": True,
                        "direct_url": outcome.get("direct_url"),
                        "direct_fetch_events": outcome.get("direct_fetch_events") or [],
                    })
                except Exception:
                    pass
        if job is None:
            return len(created_ids), len(created_edge_ids), created_ids
        self._merge_cap_outcome(job_service, job.id, open_state)
        self._merge_condition_outcome(job_service, job.id, open_state)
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
        changed_ids = sorted(
            u for u in after if u in before and after[u] != before[u]
        )
        evidence = None
        try:
            from ...tasks.enricher import _evidence_outcome

            evidence_outcome = _evidence_outcome(
                outcome, enricher_payload, after, created_ids, changed_ids
            )
            evidence = create_evidence_service(
                self._db
            ).create_run_evidence(
                sketch_uuid,
                job.id,
                step.enricher_name,
                list(job.target_labels or []),
                list(job.target_node_uuids or []),
                created_node_uuids=created_ids,
                changed_node_uuids=changed_ids,
                records_returned=records_returned,
                status=(
                    "incomplete" if incomplete else "succeeded"
                ),
                outcome=evidence_outcome,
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
        enricher_payload: Optional[Dict[str, Any]] = None,
    ):
        """Job bookkeeping for a failed step (partial writes count).

        Records the partial graph delta plus attempt evidence
        (error + sources tried) and graph-diff observations, at
        parity with the manual-launch failure path.
        """
        from . import (
            create_enrichment_job_service,
            create_evidence_service,
            create_observation_service,
        )

        job_id = open_state.get("job_id") or step.job_id
        before = open_state.get("before") or {}
        edge_map_before = open_state.get("edge_map_before") or {}
        job_service = create_enrichment_job_service(self._db)
        job = job_service.mark_failed_by_id(job_id, error, activity=False)
        self._merge_cap_outcome(job_service, job_id, open_state)
        created_ids: List[str] = []
        created_edge_ids: List[str] = []
        changed_ids: List[str] = []
        after: Dict[str, Any] = {}
        try:
            after, _na, _ea, edge_map_after = self._snapshot()
            created_ids = sorted(set(after) - set(before))
            created_edge_ids = sorted(
                set(edge_map_after) - set(edge_map_before)
            )
            changed_ids = sorted(
                u for u in after if u in before and after[u] != before[u]
            )
            if job is not None:
                job_service.merge_outcome(
                    job.id,
                    {
                        "graph_delta": {
                            "created_node_ids": created_ids,
                            "created_edge_ids": created_edge_ids,
                            "changed_node_ids": changed_ids,
                        }
                    },
                )
        except Exception:
            pass
        if job is not None:
            evidence = None
            try:
                from ...tasks.enricher import _evidence_outcome

                evidence_outcome = _evidence_outcome(
                    {"status": "failed", "error": error},
                    enricher_payload,
                    after,
                    created_ids,
                    changed_ids,
                )
                evidence = create_evidence_service(
                    self._db
                ).create_run_evidence(
                    uuid.UUID(self._sketch_id),
                    job.id,
                    step.enricher_name,
                    list(job.target_labels or []),
                    list(job.target_node_uuids or []),
                    created_node_uuids=created_ids,
                    changed_node_uuids=changed_ids,
                    status="failed",
                    outcome=evidence_outcome,
                    created_by=(
                        uuid.UUID(self._owner_id) if self._owner_id else None
                    ),
                )
            except Exception:
                evidence = None
            try:
                create_observation_service(self._db).record_graph_diff(
                    uuid.UUID(self._sketch_id),
                    before,
                    after,
                    enrichment_job_id=job.id,
                    evidence_id=evidence.id if evidence else None,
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
