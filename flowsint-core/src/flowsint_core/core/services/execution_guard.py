"""Server-side no-rerun guard (Track H1, Mat 2026-12-07).

Every launch path funnels through here: REST enricher launches,
chat ``run_enricher``/``run_enrichers``, sketch-wide batches,
flow steps, and job creation itself. A pair with any execution
record is refused with an ``already_executed`` payload; refusals
are recorded in Activity (and the audit log) so blocked attempts
stay visible.

The guard is additive to the Wave 1 launch authorization gate:
authorization runs first at the endpoints, then this settled-pair
check. Both are always enforced.

The sanctioned exceptions are investigator retries via
``assert_retryable`` + ``create_job(retry_of=...)``: a FAILED
job, an INCOMPLETE job with a recorded reason, or — narrow
tool-defect path (Mat 2026-12-19) — a SUCCEEDED job whose
success was itself the defect (e.g. a host error swallowed as
succeeded-empty), only with an explicit ``tool_defect`` flag
plus a non-empty recorded reason. Chat/AI paths have no retry
route and always hit this guard.
"""
from __future__ import annotations

import uuid as _uuid
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus, AuditActorType
from .run_ledger import (
    LedgerEntry,
    build_ledger,
    canonical_uuid_map,
    ledger_entry,
)


class AlreadyExecutedError(Exception):
    """A launch targeted an (enricher, target) pair that already ran.

    Carries the refusal payload (``status: already_executed``)
    plus every executed pair found, for multi-target launches.
    """

    def __init__(
        self,
        payload: Dict[str, Any],
        executed: Optional[List[Dict[str, Any]]] = None,
    ):
        self.payload = payload
        self.executed = executed or [payload]
        super().__init__(
            f"{payload.get('enricher')} already executed on "
            f"{payload.get('target_uuid')} "
            f"({payload.get('last_status') or 'recorded'}"
            f"{', ' + str(payload.get('last_run_at'))[:10] if payload.get('last_run_at') else ''}); "
            "executed pairs never re-run"
        )


class RetryNotAllowedError(Exception):
    """A retry targeted a job that is not retryable."""

    def __init__(self, job: Any):
        status = str(getattr(getattr(job, "status", ""), "value", getattr(job, "status", "")) or "")
        self.payload = {
            "status": "retry_not_allowed",
            "job_id": str(getattr(job, "id", "") or ""),
            "enricher": str(getattr(job, "enricher_name", "") or ""),
            "last_status": status.lower(),
            "detail": (
                "Only failed jobs can be retried, incomplete "
                "jobs with a recorded investigator rerun reason, "
                "or succeeded jobs under the narrow tool-defect "
                "path (explicit tool_defect flag plus a recorded "
                "reason). "
                f"This job ended '{status.lower() or 'unknown'}'; "
                "its pair is settled and will not re-run."
            ),
        }
        super().__init__(self.payload["detail"])


class GuardUnavailableError(Exception):
    """The ledger could not be built; launches fail closed."""


def _record_activity(*args: Any, **kwargs: Any) -> Any:
    """Record an activity event (fail-soft; never break a refusal)."""
    try:
        from .activity_service import record_activity

        return record_activity(*args, **kwargs)
    except Exception:
        return None


def phasing_nodes_from_graph(graph: Any) -> Dict[str, Dict[str, Any]]:
    """Uuid-keyed phasing nodes from a GraphData-like object."""
    from ..graph.types import node_props_dict

    nodes: Dict[str, Dict[str, Any]] = {}
    for node in getattr(graph, "nodes", []) or []:
        node_uuid = getattr(node, "uuid", None)
        if not node_uuid:
            continue
        nodes[str(node_uuid)] = {
            "label": getattr(node, "nodeLabel", "") or "",
            "type": str(getattr(node, "nodeType", "") or "").lower(),
            "props": node_props_dict(node),
        }
    return nodes


def load_ledger(
    db: Session, sketch_id: Any
) -> Tuple[Dict[Tuple[str, str], LedgerEntry], Dict[str, str], Dict[str, Dict[str, Any]]]:
    """(ledger, merge aliases, phasing nodes) for one sketch.

    Fail-closed: any error raises GuardUnavailableError so a
    broken ledger read blocks launches instead of silently
    allowing re-runs.
    """
    try:
        from ..graph import create_graph_service
        from ..repositories import EnrichmentJobRepository

        sketch_uuid = _uuid.UUID(str(sketch_id))
        jobs = EnrichmentJobRepository(db).get_by_sketch(
            sketch_uuid, limit=1000
        )
        graph = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        ).get_sketch_graph()
        nodes = phasing_nodes_from_graph(graph)
        return build_ledger(jobs, nodes, []), canonical_uuid_map(nodes), nodes
    except GuardUnavailableError:
        raise
    except Exception as exc:
        raise GuardUnavailableError(
            f"run ledger unavailable for sketch {sketch_id}: {exc}"
        ) from exc


def executed_entries_for(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    aliases: Dict[str, str],
    enricher: str,
    target_uuids: Sequence[str],
    nodes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[LedgerEntry]:
    """Blocking executed entries among one enricher's targets.

    Track J3: a pair re-eligible through a new surname variant
    (``run_ledger.variant_reeligibility``) is launchable, not
    blocking, and is excluded here. Without ``nodes`` the
    variant check cannot run and every executed pair blocks
    (fail-closed).
    """
    from .run_ledger import variant_reeligibility

    entries: List[LedgerEntry] = []
    seen: Set[str] = set()
    for target in target_uuids or []:
        if not target:
            continue
        entry = ledger_entry(ledger, enricher, str(target), aliases)
        if entry is None or entry.target_uuid in seen:
            continue
        if nodes is not None and variant_reeligibility(entry, nodes):
            continue
        seen.add(entry.target_uuid)
        entries.append(entry)
    return entries


def refusal_payload(
    entries: Sequence[LedgerEntry],
    nodes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """The ``already_executed`` payload for one or more pairs.

    Top-level fields describe the first executed pair (the
    contract shape); ``executed`` lists every blocked pair.
    """
    nodes = nodes or {}
    executed: List[Dict[str, Any]] = []
    for entry in entries:
        item = entry.refusal_payload()
        item["target_label"] = str(
            (nodes.get(entry.target_uuid) or {}).get("label")
            or entry.target_uuid
        )
        executed.append(item)
    first = dict(executed[0]) if executed else {}
    first["executed"] = executed
    labels = ", ".join(
        f"{item['enricher']} on {item['target_label']}" for item in executed
    )
    first["detail"] = (
        f"Already executed: {labels}. Executed pairs never re-run "
        "on identical inputs (no-rerun rule); a failed job can be "
        "retried by the investigator from Review/Activity, and a "
        "new surname variant re-eligibles name-searching tools."
    )
    return first


def record_refusal(
    db: Session,
    sketch_id: Any,
    payload: Dict[str, Any],
    *,
    source: str,
    actor_type: AuditActorType = AuditActorType.SYSTEM,
    actor_id: Optional[Any] = None,
) -> None:
    """Activity + audit record for one guard refusal (fail-soft)."""
    enricher = str(payload.get("enricher") or "")
    try:
        job_uuid = (
            _uuid.UUID(str(payload["job_id"]))
            if payload.get("job_id") else None
        )
    except (ValueError, TypeError):
        job_uuid = None
    _record_activity(
        sketch_id,
        ActivityKind.INFO,
        enricher or "execution_guard",
        f"Launch blocked — {enricher} already executed",
        detail=str(payload.get("detail") or ""),
        meta={
            "guard": "already_executed",
            "source": source,
            "executed": payload.get("executed") or [],
        },
        job_id=job_uuid,
        status=ActivityStatus.DONE,
    )
    try:
        from .audit_service import create_audit_service

        create_audit_service(db).record(
            action="enrichment.launch_blocked_already_executed",
            actor_type=actor_type,
            actor_id=actor_id,
            sketch_id=_uuid.UUID(str(sketch_id)),
            target_type="enrichment_job",
            target_id=str(payload.get("job_id") or ""),
            details={
                "enricher": enricher,
                "source": source,
                "executed": payload.get("executed") or [],
            },
        )
    except Exception:
        pass


def guard_launch(
    db: Session,
    sketch_id: Any,
    enricher: str,
    target_uuids: Sequence[str],
    *,
    source: str,
    actor_type: AuditActorType = AuditActorType.SYSTEM,
    actor_id: Optional[Any] = None,
) -> None:
    """Refuse a launch touching any executed pair.

    Raises:
        AlreadyExecutedError: When any target pair is settled
            (the refusal is activity/audit logged first).
        GuardUnavailableError: When the ledger cannot be built.
    """
    ledger, aliases, nodes = load_ledger(db, sketch_id)
    entries = executed_entries_for(
        ledger, aliases, enricher, target_uuids, nodes
    )
    if not entries:
        return
    payload = refusal_payload(entries, nodes)
    record_refusal(
        db, sketch_id, payload,
        source=source, actor_type=actor_type, actor_id=actor_id,
    )
    raise AlreadyExecutedError(payload, payload["executed"])


def partition_targets(
    ledger: Dict[Tuple[str, str], LedgerEntry],
    aliases: Dict[str, str],
    enricher: str,
    target_uuids: Sequence[str],
    nodes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[str], List[LedgerEntry]]:
    """Split targets into (launchable uuids, blocking entries).

    Batch paths (sketch-wide commands, flow steps) launch the
    kept subset and record the executed subset as skipped.
    Track J3: targets whose pair is re-eligible through a new
    surname variant are launchable and land in the kept subset.
    Without ``nodes`` every executed pair blocks (fail-closed).
    """
    from .run_ledger import variant_reeligibility

    kept: List[str] = []
    executed: List[LedgerEntry] = []
    seen: Set[str] = set()
    for target in target_uuids or []:
        if not target:
            continue
        entry = ledger_entry(ledger, enricher, str(target), aliases)
        if entry is None or (
            nodes is not None and variant_reeligibility(entry, nodes)
        ):
            kept.append(str(target))
        elif entry.target_uuid not in seen:
            seen.add(entry.target_uuid)
            executed.append(entry)
    return kept, executed


def assert_retryable(
    job: Any,
    investigator_reason: Optional[str] = None,
    tool_defect: bool = False,
) -> None:
    """Raise RetryNotAllowedError unless the job may be retried.

    Retry is investigator-only. FAILED jobs retry as before.
    INCOMPLETE jobs may be rerun only with a recorded
    investigator reason (Mat 2026-12-11: a tool defect that
    caused the incomplete outcome, since fixed, must not
    permanently settle the pair). SUCCEEDED jobs are settled
    except under the narrow tool-defect path (Mat 2026-12-19):
    an explicit ``tool_defect=True`` flag AND a non-empty
    recorded reason, for a success that was itself the defect
    (host error swallowed as succeeded-empty; extraction that
    dropped the requested field). Either alone still raises.
    Cancelled, queued, and running jobs are always settled.
    AI/chat paths never reach this function with a reason.
    """
    status = str(
        getattr(getattr(job, "status", ""), "value", getattr(job, "status", ""))
        or ""
    ).strip().lower()
    reason = str(investigator_reason or "").strip()
    if status == "failed":
        return
    if status == "incomplete" and reason:
        return
    if status == "succeeded" and tool_defect is True and reason:
        return
    raise RetryNotAllowedError(job)


def executed_enrichers(
    db: Session,
    sketch_id: Any,
    node_uuid: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Executed pairs for a sketch (optionally one node).

    Powers the per-node executed marking in the UI: each row
    carries enricher, target uuid/label/element id, last status,
    last run time, job id, run count, and whether the latest
    job is investigator-retryable (failed).
    """
    from ..graph import create_graph_service

    ledger, aliases, nodes = load_ledger(db, sketch_id)
    graph = create_graph_service(
        sketch_id=str(sketch_id), enable_batching=False
    ).get_sketch_graph()
    element_by_uuid = {
        str(n.uuid): str(n.id)
        for n in getattr(graph, "nodes", []) or []
        if getattr(n, "uuid", None) and getattr(n, "id", None)
    }
    wanted = None
    if node_uuid:
        from .run_ledger import resolve_canonical

        wanted = resolve_canonical(str(node_uuid), aliases)
    rows: List[Dict[str, Any]] = []
    from .run_ledger import variant_reeligibility

    for (enricher, target), entry in sorted(ledger.items()):
        if wanted is not None and target != wanted:
            continue
        row: Dict[str, Any] = {
            "enricher": enricher,
            "target_uuid": target,
            "target_element_id": element_by_uuid.get(target),
            "target_label": str(
                (nodes.get(target) or {}).get("label") or target
            ),
            "state": "executed",
            "last_status": entry.last_status,
            "last_run_at": entry.last_run_at,
            "job_id": entry.last_job_id,
            "run_count": entry.run_count,
            "retryable": entry.retryable,
            "unchecked_sources": list(entry.unchecked_sources),
        }
        found = variant_reeligibility(entry, nodes)
        if found is not None:
            row["reeligible"] = True
            row["reeligible_reason"] = found[1]
            row["new_surname_variants"] = found[0]
        rows.append(row)
    return rows
