import uuid
from typing import List, Optional

from celery import states
from sqlalchemy.orm import Session

from flowsint_core.utils import to_json_serializable

from ..core.celery import celery
from ..core.enums import ActivityKind, ActivityStatus, EventLevel
from ..core.logger import Logger
from ..core.models import Scan
from ..core.orchestrator import FlowOrchestrator
from ..core.postgre_db import SessionLocal, get_db
from ..core.services import create_vault_service
from ..core.types import FlowBranch

db: Session = next(get_db())


def record_activity(*args, **kwargs):
    """Record an activity event via activity_service (fail-soft).

    Imported lazily so this task module stays loadable where the
    activity services are stubbed; recording must never break a
    flow run.
    """
    try:
        from ..core.services.activity_service import (
            record_activity as _record,
        )

        return _record(*args, **kwargs)
    except Exception:
        return None


def _record_flow_activity(
    sketch_id: Optional[str],
    flow_name: str,
    execution_id: Optional[str],
    flow_id: Optional[str],
    kind: ActivityKind,
    status: ActivityStatus,
    title: str,
    detail: Optional[str] = None,
    extra_meta: Optional[dict] = None,
) -> None:
    """Record one flow-lifecycle activity event (fail-soft).

    The ``flow_execution_id`` meta key is what the Activity tab
    uses to offer a "View execution" action on the event.
    """
    meta = {
        "flow_execution_id": execution_id,
        "flow_id": flow_id,
        "flow_name": flow_name,
    }
    if extra_meta:
        meta.update(extra_meta)
    record_activity(
        sketch_id,
        kind,
        flow_name,
        title,
        detail=detail,
        meta=meta,
        status=status,
    )


@celery.task(name="run_flow", bind=True)
def run_flow(
    self,
    enricher_branches,
    serialized_objects: List[dict],
    sketch_id: str | None,
    owner_id: Optional[str] = None,
    flow_id: Optional[str] = None,
    flow_name: Optional[str] = None,
    execution_id: Optional[str] = None,
    max_step_inputs: Optional[int] = None,
):
    """Run a saved flow, recording a queryable execution.

    When ``execution_id`` is given (the launch route creates the
    row before dispatch), the run drives that execution through
    RUNNING to a terminal status and records per-step jobs via
    ``FlowStepRecorder``. Calls without an execution id keep
    the legacy behavior (scan record only).

    Args:
        enricher_branches: Computed branches (serialized).
        serialized_objects: Target entities as JSON dicts.
        sketch_id: Sketch the flow runs on.
        owner_id: Launching user (vault + job attribution).
        flow_id: Saved flow id, for execution linkage.
        flow_name: Flow display name for activity events.
        execution_id: Pre-created FlowExecution id, if any.
        max_step_inputs: Effective per-step input cap resolved
            at launch (0 = unlimited); resolved again from
            env/default when not given.
    """
    session = SessionLocal()
    display_name = flow_name or "Flow"
    execution_uuid = uuid.UUID(execution_id) if execution_id else None
    flow_uuid = uuid.UUID(flow_id) if flow_id else None
    recorder = None

    try:
        if not enricher_branches:
            raise ValueError("enricher_branches not provided in the input enricher")

        scan_id = uuid.UUID(self.request.id)

        scan = Scan(
            id=scan_id,
            status=EventLevel.PENDING,
            sketch_id=uuid.UUID(sketch_id) if sketch_id else None,
        )
        session.add(scan)
        session.commit()

        # Create vault instance if owner_id is provided
        vault = None
        if owner_id:
            try:
                vault = create_vault_service(session).for_user(uuid.UUID(owner_id))
            except Exception as e:
                Logger.error(
                    sketch_id, {"message": f"Failed to create vault: {str(e)}"}
                )

        enricher_branches = [FlowBranch(**branch) for branch in enricher_branches]

        if execution_uuid is not None and sketch_id:
            from ..core.services import (
                FlowStepRecorder,
                create_flow_execution_service,
            )

            execution_service = create_flow_execution_service(session)
            execution_service.mark_running(execution_uuid)
            recorder = FlowStepRecorder(
                db=session,
                execution_id=execution_uuid,
                sketch_id=sketch_id,
                owner_id=owner_id,
                flow_id=flow_uuid,
            )
            step_count = sum(
                1
                for branch in enricher_branches
                for step in branch.steps
                if step.type != "type"
            )
            _record_flow_activity(
                sketch_id,
                display_name,
                execution_id,
                flow_id,
                ActivityKind.JOB_RUNNING,
                ActivityStatus.RUNNING,
                f"Flow '{display_name}' started",
                detail=(
                    f"{step_count} step(s) across "
                    f"{len(enricher_branches)} branch(es); "
                    + (
                        f"per-step input cap {max_step_inputs}"
                        if max_step_inputs
                        else "no per-step input cap"
                    )
                ),
                extra_meta={
                    "step_count": step_count,
                    "max_step_inputs": max_step_inputs,
                },
            )

        enricher = FlowOrchestrator(
            sketch_id=sketch_id,
            scan_id=str(scan_id),
            enricher_branches=enricher_branches,
            vault=vault,
            step_recorder=recorder,
            max_step_inputs=max_step_inputs,
        )

        # Use the synchronous scan method which internally handles the async operations
        # Pass serialized objects instead of strings - the preprocess will handle them
        results = enricher.scan(values=serialized_objects)

        scan.status = EventLevel.COMPLETED
        scan.details = to_json_serializable(results)
        session.commit()

        if execution_uuid is not None:
            from ..core.services import create_flow_execution_service

            execution_service = create_flow_execution_service(session)
            execution = execution_service.finalize(
                execution_uuid,
                stopped=bool(recorder and recorder.stopped),
            )
            if execution is not None:
                summary = execution.summary or {}
                detail = (
                    f"{summary.get('succeeded', 0)} succeeded, "
                    f"{summary.get('incomplete', 0)} incomplete, "
                    f"{summary.get('failed', 0)} failed, "
                    f"{summary.get('skipped', 0)} skipped; "
                    f"{summary.get('created_nodes', 0)} node(s) created"
                )
                if summary.get("skipped_inputs"):
                    detail += (
                        f"; {summary['skipped_inputs']} input(s) "
                        "held back by the per-step cap"
                    )
                if summary.get("timed_out_steps"):
                    detail += (
                        f"; {summary['timed_out_steps']} step(s) "
                        "exceeded the time budget"
                    )
                kind, status = _terminal_activity(execution.status)
                _record_flow_activity(
                    sketch_id,
                    display_name,
                    execution_id,
                    flow_id,
                    kind,
                    status,
                    f"Flow '{display_name}' {execution.status}",
                    detail=detail,
                    extra_meta={"summary": summary},
                )

        return {"result": scan.details}

    except Exception as ex:
        session.rollback()
        error_logs = f"An error occurred: {str(ex)}"
        print(f"Error in task: {error_logs}")

        scan = session.query(Scan).filter(Scan.id == uuid.UUID(self.request.id)).first()
        if scan:
            scan.status = EventLevel.FAILED
            scan.error = error_logs
            session.commit()

        if execution_uuid is not None:
            try:
                from ..core.services import create_flow_execution_service

                create_flow_execution_service(session).finalize(
                    execution_uuid, error=error_logs
                )
                _record_flow_activity(
                    sketch_id,
                    display_name,
                    execution_id,
                    flow_id,
                    ActivityKind.JOB_FAILED,
                    ActivityStatus.FAILED,
                    f"Flow '{display_name}' failed",
                    detail=error_logs[:1000],
                )
            except Exception:
                pass

        self.update_state(state=states.FAILURE)
        raise ex

    finally:
        session.close()


def _terminal_activity(execution_status: str):
    """Map a terminal execution status to activity kind/status."""
    if execution_status == "succeeded":
        return ActivityKind.JOB_SUCCEEDED, ActivityStatus.DONE
    if execution_status == "cancelled":
        return ActivityKind.JOB_CANCELLED, ActivityStatus.DONE
    if execution_status == "partial":
        return ActivityKind.JOB_INCOMPLETE, ActivityStatus.DONE
    return ActivityKind.JOB_FAILED, ActivityStatus.FAILED
