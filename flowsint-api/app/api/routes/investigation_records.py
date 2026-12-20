"""Investigation-record routes: subjects, enrichment jobs, merge
candidates, audit history, and observations.

Mounted under /api/sketches/{sketch_id}/... alongside collections and
evidence. Merge approval executes through the host API, which owns
the merge engine; the outcome is recorded back on the candidate.
"""

import os
from typing import Any, Dict, List, Optional
from uuid import UUID

import httpx
from fastapi import Body, APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from flowsint_core.core.enums import MergeCandidateStatus
from flowsint_core.core.host_merge_auth import host_merge_headers
from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_audit_service,
    create_enrichment_job_service,
    create_merge_candidate_service,
    create_merge_execution_service,
    create_observation_service,
    create_review_service,
    create_subject_service,
)

from app.api.deps import get_current_user, require_sketch_access
from app.api.schemas.investigation_records import (
    AuditEventRead,
    EnrichmentJobRead,
    MergeCandidateCreate,
    MergeCandidateDecision,
    MergeCandidateRead,
    MergeExecutionReport,
    ObservationRead,
    SubjectDesignate,
    SubjectRead,
)

router = APIRouter()

HOST_API_BASE = os.environ.get("HOST_API_BASE_URL", "http://host.docker.internal:8000")


def _handle_errors(e: Exception):
    if isinstance(e, NotFoundError):
        raise HTTPException(status_code=404, detail=str(e))
    if isinstance(e, PermissionDeniedError):
        raise HTTPException(status_code=403, detail="Forbidden")
    if isinstance(e, ValidationError):
        raise HTTPException(status_code=400, detail=str(e))
    if isinstance(e, ConflictError):
        raise HTTPException(status_code=409, detail=str(e))
    if isinstance(e, DatabaseError):
        raise HTTPException(status_code=500, detail=str(e))
    raise HTTPException(status_code=500, detail=str(e))


# --- Primary subjects ---


@router.get("/subjects", response_model=List[SubjectRead])
def list_subjects(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_subject_service(db).list_subjects(sketch_id, current_user.id)
    except Exception as e:
        _handle_errors(e)


@router.post("/subjects", response_model=SubjectRead)
def designate_subject(
    sketch_id: UUID,
    payload: SubjectDesignate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    try:
        return create_subject_service(db).designate(
            sketch_id, payload.node_uuid, payload.role, current_user.id,
            via="api", notes=payload.notes,
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/subjects/sync")
def sync_subjects(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Backfill subject records from existing node role properties."""
    try:
        changed = create_subject_service(db).sync_from_graph(
            sketch_id, current_user.id
        )
        return {"synced": changed}
    except Exception as e:
        _handle_errors(e)


# --- Enrichment jobs ---


@router.get("/jobs", response_model=List[EnrichmentJobRead])
def list_jobs(
    sketch_id: UUID,
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_enrichment_job_service(db).list_for_sketch(
            sketch_id, current_user.id, limit=limit
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/jobs/{job_id}/retry")
def retry_job(
    sketch_id: UUID,
    job_id: UUID,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Investigator retry of a settled job (Track H1).

    The only re-execution path in the system, and
    investigator-initiated only. FAILED jobs retry directly.
    INCOMPLETE jobs rerun only with a recorded investigator
    reason in the request body ({"reason": "..."}) — the
    tool-defect escape hatch (Mat 2026-12-11). SUCCEEDED jobs
    rerun only under the narrow tool-defect path (Mat
    2026-12-19): {"reason": "...", "tool_defect": true}, for a
    success that was itself the defect. The reason/flag are
    stamped on the new job outcome and audited. Cancelled,
    queued, and running jobs are settled and return 409
    retry_not_allowed. The pair stays settled for
    AI/next-steps regardless of the retry's outcome.
    """
    rerun_reason = str((payload or {}).get("reason") or "").strip() or None
    tool_defect = (payload or {}).get("tool_defect") is True
    try:
        from flowsint_core.core.celery import celery
        from flowsint_core.core.graph import create_graph_service
        from flowsint_core.core.services import (
            create_enrichment_authorization_service,
        )
        from flowsint_core.core.services.execution_guard import (
            RetryNotAllowedError,
            assert_retryable,
        )
        from flowsint_core.core.services.type_registry_service import (
            create_type_registry_service,
        )

        job_service = create_enrichment_job_service(db)
        job = job_service.get_job(job_id)
        if job.sketch_id != sketch_id:
            raise NotFoundError("Enrichment job not found in sketch")
        try:
            assert_retryable(
                job,
                investigator_reason=rerun_reason,
                tool_defect=tool_defect,
            )
        except RetryNotAllowedError as exc:
            return JSONResponse(status_code=409, content=exc.payload)
        graph_service = create_graph_service(
            sketch_id=str(sketch_id),
            type_resolver=create_type_registry_service(db).build_type_resolver(
                current_user.id
            ),
        )
        graph = graph_service.get_sketch_graph()
        element_ids = [
            n.id for n in graph.nodes if n.uuid in set(job.target_node_uuids or [])
        ]
        if not element_ids:
            raise NotFoundError("Job target nodes no longer exist in sketch")
        # Same authorization gate as a fresh launch: sketch
        # update access + per-target enrichment authorization.
        create_enrichment_authorization_service(db).authorize_launch(
            sketch_id, current_user.id, element_ids
        )
        entities = graph_service.get_nodes_by_ids_for_task(element_ids)
        entities = [
            e.model_dump(mode="json", serialize_as_any=True) for e in entities
        ]
        try:
            new_job = job_service.create_job(
                sketch_id,
                job.enricher_name,
                list(job.target_node_uuids or []),
                target_labels=list(job.target_labels or []),
                created_by=current_user.id,
                retry_of=job_id,
                rerun_reason=rerun_reason,
                tool_defect=tool_defect,
            )
        except RetryNotAllowedError as exc:
            return JSONResponse(status_code=409, content=exc.payload)
        if new_job.celery_task_id:
            return {"id": new_job.celery_task_id, "job_id": str(new_job.id),
                    "duplicate": True}
        task = celery.send_task(
            "run_enricher",
            args=[job.enricher_name, entities, str(sketch_id), str(current_user.id)],
        )
        job_service.attach_task(new_job.id, task.id)
        return {"id": task.id, "job_id": str(new_job.id),
                "retry_of": str(job_id),
                "tool_defect": tool_defect}
    except Exception as e:
        _handle_errors(e)


@router.get("/executed-enrichers")
def list_executed_enrichers(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Executed (enricher, target) pairs for the sketch.

    Powers per-node executed marking: status + date per pair,
    with retryable=true only when the latest job failed.
    """
    try:
        rows = create_review_service(db).executed_enrichers(
            sketch_id, current_user.id
        )
        return {"executed": rows, "count": len(rows)}
    except Exception as e:
        _handle_errors(e)


@router.get("/nodes/{node_uuid}/executed-enrichers")
def list_node_executed_enrichers(
    sketch_id: UUID,
    node_uuid: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Executed enrichers for one node (merge aliases resolved)."""
    try:
        rows = create_review_service(db).executed_enrichers(
            sketch_id, current_user.id, node_uuid=node_uuid
        )
        return {"executed": rows, "count": len(rows)}
    except Exception as e:
        _handle_errors(e)


# --- Merge candidates ---


@router.get("/merge-candidates", response_model=List[MergeCandidateRead])
def list_merge_candidates(
    sketch_id: UUID,
    status: Optional[MergeCandidateStatus] = Query(None),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_merge_candidate_service(db).list_for_sketch(
            sketch_id, current_user.id, status=status
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/merge-candidates", response_model=MergeCandidateRead)
def propose_merge_candidate(
    sketch_id: UUID,
    payload: MergeCandidateCreate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Record a candidate proposed by entity resolution (service path)."""
    try:
        service = create_merge_candidate_service(db)
        # Proposing requires sketch read access; the host API calls as
        # the dedicated service account with a collaborator grant.
        service.list_for_sketch(sketch_id, current_user.id)
        return service.propose(
            sketch_id,
            payload.node_a_uuid,
            payload.node_b_uuid,
            node_a_label=payload.node_a_label,
            node_b_label=payload.node_b_label,
            confidence=payload.confidence,
            matching_identifiers=payload.matching_identifiers,
            conflicting_identifiers=payload.conflicting_identifiers,
            reasons=payload.reasons,
            decision_source=payload.decision_source,
        )
    except Exception as e:
        _handle_errors(e)


class MergeNodesPayload(BaseModel):
    """Direct merge execution request (host API / investigator)."""

    canonical_uuid: str
    duplicate_uuid: str
    merged_properties: Optional[dict] = None


@router.post("/merge-nodes")
def merge_nodes(
    sketch_id: UUID,
    payload: MergeNodesPayload,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Merge duplicate into canonical, removing the duplicate node.

    All information transfers first: properties, relationships
    (with their properties), observations, subject designations,
    collection memberships, and classifications. The duplicate is
    soft-deleted and snapshotted in the returned report.
    """
    try:
        service = create_merge_execution_service(db)
        return service.execute_merge(
            sketch_id,
            payload.canonical_uuid,
            payload.duplicate_uuid,
            current_user.id,
            merged_properties=payload.merged_properties,
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/merge-candidates/{candidate_id}/decide",
             response_model=MergeCandidateRead)
def decide_merge_candidate(
    sketch_id: UUID,
    candidate_id: UUID,
    payload: MergeCandidateDecision,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Approve (and execute via host API) or reject a candidate."""
    try:
        service = create_merge_candidate_service(db)
        candidate = service.decide(candidate_id, payload.approve, current_user.id)
        if payload.approve:
            result = _execute_approved_candidate(
                db, candidate, current_user.id,
                requester_email=getattr(current_user, "email", None),
                requester_profile=current_user,
            )
            candidate = service.record_execution(
                candidate_id, result, actor_id=current_user.id
            )
        return candidate
    except Exception as e:
        _handle_errors(e)


@router.post("/merge-candidates/{candidate_id}/retry",
             response_model=MergeCandidateRead)
def retry_merge_candidate(
    sketch_id: UUID,
    candidate_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Re-execute a failed or partially-failed approved candidate."""
    try:
        service = create_merge_candidate_service(db)
        candidate = service.get_candidate(candidate_id)
        if candidate.status not in (
            MergeCandidateStatus.FAILED,
            MergeCandidateStatus.PARTIAL_FAILURE,
        ):
            raise ConflictError("Only failed candidates can be retried")
        service.decide(candidate_id, True, current_user.id)
        result = _execute_approved_candidate(
            db, candidate, current_user.id,
            requester_email=getattr(current_user, "email", None),
            requester_profile=current_user,
        )
        return service.record_execution(
            candidate_id, result, actor_id=current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/merge-candidates/{candidate_id}/execution",
             response_model=MergeCandidateRead)
def report_merge_execution(
    sketch_id: UUID,
    candidate_id: UUID,
    payload: MergeExecutionReport,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Host-API callback recording a merge execution outcome."""
    try:
        service = create_merge_candidate_service(db)
        service.list_for_sketch(sketch_id, current_user.id)
        result = dict(payload.result or {})
        result.setdefault("status", payload.status)
        result.setdefault("merge_operation_id", payload.merge_operation_id)
        result.setdefault("warnings", payload.warnings)
        return service.record_execution(
            candidate_id, result, actor_id=current_user.id
        )
    except Exception as e:
        _handle_errors(e)


def _execute_approved_candidate(
    db, candidate, user_id, requester_email=None, requester_profile=None
) -> dict:
    """Execute an approved candidate core-side; return its report.

    Core execution (canonical selection + lossless transfer +
    soft delete + snapshot) is the primary path: it has no
    host round-trip failure modes (service-token access,
    stale host code). The host endpoint remains as a fallback
    only when core execution raises unexpectedly, and its
    report shape is compatible with record_execution.
    """
    try:
        return create_merge_execution_service(db).execute_candidate_merge(
            candidate.sketch_id,
            candidate.node_a_uuid,
            candidate.node_b_uuid,
            user_id,
        )
    except Exception as core_exc:  # noqa: BLE001 - fall back to host
        result = _execute_merge_via_host(
            candidate, requester_email, requester_profile=requester_profile
        )
        warnings = list(result.get("warnings") or [])
        warnings.append(
            f"core execution failed ({core_exc}); host fallback used"
        )
        result["warnings"] = warnings
        if result.get("status") == "success":
            result["status"] = "partial_failure"
        return result


def _execute_merge_via_host(
    candidate, requester_email=None, requester_profile=None
) -> dict:
    """Ask the host API to execute an approved merge; return its report.

    ``requester_profile`` is the authenticated ``current_user``
    profile (resolved by ``get_current_user`` from the request
    bearer token, never from request input); a short-lived JWT
    for that user goes in ``X-Flowsint-Token`` for the hardened
    host API, which rejects ``requester_email``-only calls. The
    email stays in the body for the old host during the swap
    window (old host ignores the header, new host ignores the
    email).
    """
    token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if requester_profile is not None:
        headers.update(host_merge_headers(requester_profile))
    try:
        response = httpx.post(
            f"{HOST_API_BASE}/execute-merge-candidate",
            json={
                "candidate_id": str(candidate.id),
                "sketch_id": str(candidate.sketch_id),
                "node_a_uuid": candidate.node_a_uuid,
                "node_b_uuid": candidate.node_b_uuid,
                "requester_email": requester_email or "",
            },
            headers=headers,
            timeout=600,
        )
        if response.status_code != 200:
            # Surface the host's error body (e.g. a 400 validation
            # failure) in the warning the Review card renders,
            # not just the bare status code.
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("error"):
                    detail = f": {str(payload['error'])[:300]}"
            except Exception:  # noqa: BLE001 - body is advisory
                detail = ""
            return {"status": "failed",
                    "warnings": [
                        f"host API HTTP {response.status_code}{detail}"
                    ]}
        return response.json()
    except Exception as exc:
        return {"status": "failed", "warnings": [f"host API unreachable: {exc}"]}


# --- Audit + observations ---


@router.get("/audit", response_model=List[AuditEventRead])
def list_audit_events(
    sketch_id: UUID,
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_audit_service(db).list_for_sketch(
            sketch_id, current_user.id, limit=limit
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/observations", response_model=List[ObservationRead])
def list_observations(
    sketch_id: UUID,
    node_uuid: Optional[str] = Query(None),
    limit: int = Query(1000, ge=1, le=5000),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        service = create_observation_service(db)
        # Permission: reuse audit listing's sketch read check.
        create_audit_service(db).list_for_sketch(sketch_id, current_user.id, limit=1)
        if node_uuid:
            return service.list_for_node(sketch_id, node_uuid)
        return service.list_for_sketch(sketch_id, limit=limit)
    except Exception as e:
        _handle_errors(e)


# --- Review: contradictions, suggestions, queue ---


@router.get("/contradictions")
def list_contradictions(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_review_service(db).find_contradictions(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


class ContradictionReviewRequest(BaseModel):
    key: str


class ContradictionResolveRequest(BaseModel):
    key: str
    action: str
    value: Optional[str] = None


@router.post("/contradictions/review")
def review_contradiction(
    sketch_id: UUID,
    payload: ContradictionReviewRequest,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """AI-review one contradiction; returns the persisted verdict."""
    try:
        return create_review_service(db).review_contradiction(
            sketch_id, current_user.id, payload.key
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/contradictions/review-all")
def review_all_contradictions(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """AI-review every contradiction whose facts changed."""
    try:
        return create_review_service(db).review_all_contradictions(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/contradictions/resolve")
def resolve_contradiction(
    sketch_id: UUID,
    payload: ContradictionResolveRequest,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Apply an investigator resolution (accept/merge/distinct)."""
    try:
        return create_review_service(db).resolve_contradiction(
            sketch_id, current_user.id,
            payload.key, payload.action, value=payload.value,
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/next-steps")
def list_next_steps(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_review_service(db).suggest_next_steps(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/relationship-suggestions")
def list_relationship_suggestions(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_review_service(db).suggest_relationships(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


class RelationshipSuggestionAccept(BaseModel):
    node_a_uuid: str
    node_b_uuid: str
    classification: Optional[str] = None
    label: Optional[str] = None


@router.post("/relationship-suggestions/accept")
def accept_relationship_suggestion(
    sketch_id: UUID,
    payload: RelationshipSuggestionAccept,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    try:
        from flowsint_core.core.enums import ClassificationKind

        classification = ClassificationKind.PERSONAL
        if payload.classification:
            try:
                classification = ClassificationKind(payload.classification.lower())
            except ValueError:
                raise ValidationError(
                    f"unknown classification {payload.classification!r}"
                )
        return create_review_service(db).accept_relationship_suggestion(
            sketch_id, current_user.id,
            payload.node_a_uuid, payload.node_b_uuid,
            classification=classification,
            label=payload.label,
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/shared-identifiers")
def list_shared_identifiers(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_review_service(db).shared_identifier_items(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


class SuggestionDismiss(BaseModel):
    key: str
    kind: str
    notes: Optional[str] = None


@router.post("/suggestions/dismiss")
def dismiss_suggestion(
    sketch_id: UUID,
    payload: SuggestionDismiss,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    try:
        return create_review_service(db).dismiss_suggestion(
            sketch_id, current_user.id,
            payload.key, payload.kind, notes=payload.notes,
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/review-queue")
def get_review_queue(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        return create_review_service(db).review_queue(sketch_id, current_user.id)
    except Exception as e:
        _handle_errors(e)
