"""Post-enrichment workflow: prerequisite chaining + AI delta review.

Two things happen automatically after an enricher job finishes:

1. **Prerequisite workflow.** When a job ends incomplete because
   sources could not be checked yet (e.g. photos needs emails
   before Gravatar can run), the system launches the prerequisite
   enrichers itself and re-runs the original enricher after them,
   instead of leaving a "run X first" note for the investigator.
   Chains are depth-guarded (``MAX_WORKFLOW_DEPTH`` rounds) and
   recorded on each job's outcome.

2. **AI delta review.** The graph changes a job made (new nodes,
   changed properties, new relationships) are reviewed:
   deterministic merge resolution runs on new people so duplicates
   surface as merge candidates immediately, and the local LLM
   reads the delta against the existing graph to record
   assumptions (family links, household, identity, relevance)
   and recommend the next tools to run, with reasons. Results
   persist as an Analysis document and on the job outcome, where
   the Review tab's next steps pick up the recommendations.

Both are best-effort: a workflow or review failure is recorded
and never fails the enrichment job itself. LLM output is
validated (enricher names must exist, targets must be real
nodes) before anything is stored as a recommendation.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus, AuditActorType
from ..graph import create_graph_service
from ..graph.types import node_props_dict
from ..logger import Logger
from .analysis_generation import bullet_list, doc, heading, paragraph
from .audit_service import create_audit_service
from .enrichment_job_service import create_enrichment_job_service

MAX_WORKFLOW_DEPTH = 2


def record_activity(*args: Any, **kwargs: Any) -> Any:
    """Record an activity event via activity_service (fail-soft).

    Imported lazily so this module stays loadable where the
    activity services are stubbed; recording must never break
    the post-enrichment review.
    """
    try:
        from .activity_service import record_activity as _record

        return _record(*args, **kwargs)
    except Exception:
        return None


def is_stop_requested(*args: Any, **kwargs: Any) -> bool:
    """True when AI work was stopped on the sketch (fail-soft)."""
    try:
        from .activity_service import is_stop_requested as _check

        return bool(_check(*args, **kwargs))
    except Exception:
        return False
MAX_MERGE_CHECKS = 6
_MAX_FACT_CHARS = 9000

_HOST_API_BASE = os.environ.get(
    "HOST_API_BASE_URL", "http://host.docker.internal:8000"
)

_REVIEW_SYSTEM_PROMPT = """You review what one OSINT enrichment run just added to an investigation graph. From the facts only, record assumptions an investigator should consider and recommend the next tools to run.

Rules:
- Base every inference on the facts given. Never invent people, dates, or identifiers.
- A shared phone/email/address between two people is a connection to investigate, not proof of a relationship. An age gap of 15+ years with a shared surname and shared identifier/address is consistent with parent/child; say "consistent with", never assert parenthood without a stated relationship edge.
- Relationship labels need stated evidence. When evidence is thin, say what would confirm it.
- Recommend only enrichers from the allowed list, only for targets named in the facts, and give the concrete reason (what gap it fills or what assumption it tests).
- Prefer few, high-value recommendations over long lists.

Enrichment phasing doctrine — recommendations must follow it:
- Phase 1: fully enrich the primary target first. Every tool runnable on the primary individual (people-search engines, email discovery, photos) comes before enriching anyone or anything else. For an Indiana primary, MyCase court records are a top early tool: they carry dated addresses, marriages, divorces, and children named in dissolutions. Indiana marriage-license lookup (individual_to_imll) follows MyCase.
- Phase 2: after the primary, the next target is the person with the most links to the primary (stated relationships, shared identifiers, overlapping co-residence); enriching them typically surfaces more primary links. Then the next most-linked. The facts include ranked_next_targets with link evidence — follow that order.
- Phase 3: deepen Phone/Email/Username/Location entities tied to the primary or the current Phase-2 target. Everything ties back to the primary: a person or address with only a stale, brief connection (same address for two months, twenty years ago) ranks last.
- Every tool targets a specific entity type (TruePeopleSearch -> person, Sherlock -> username, Beacon -> address). Frame each recommendation as enriching that entity for a stated purpose in the primary-target picture — never "see who else lived with X" or "get a phone number for Y".
- Never recommend enriching a restricted person (associate/related person) or anyone with no links to the primary; strongly linked restricted people need promotion to family member first, which is an investigator decision, not an enricher.

Respond with strict JSON only:
{"inferences": [{"kind": "family_link|household|identity|relevance|other", "summary": "...", "confidence": 0.0-1.0, "evidence": "...", "people": ["label", ...]}], "next_tools": [{"enricher": "name", "target": "node label", "reason": "...", "priority": 1-3}]}"""


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _enum_value(value: Any) -> str:
    """String value of an enum-or-string field."""
    return str(getattr(value, "value", value) or "")


# --- Prerequisite workflow -------------------------------------------


def _entities_for_targets(
    sketch_id: str, target_uuids: Sequence[str]
) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Serialized entities + uuids + labels for target nodes.

    Returns:
        (entities, uuids, labels) for targets still in the graph.
    """
    graph_service = create_graph_service(
        sketch_id=sketch_id, enable_batching=False
    )
    graph = graph_service.get_sketch_graph()
    wanted = set(target_uuids or [])
    nodes = [n for n in graph.nodes if n.uuid in wanted]
    if not nodes:
        return [], [], []
    entities = graph_service.get_nodes_by_ids_for_task([n.id for n in nodes])
    serialized = [
        e.model_dump(mode="json", serialize_as_any=True) for e in entities
    ]
    return serialized, [n.uuid for n in nodes], [n.nodeLabel for n in nodes]


def launch_prerequisite_workflow(
    session: Session, job: Any, outcome: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Launch prerequisite enrichers, then re-run the original.

    Args:
        session: Database session.
        job: The incomplete enrichment job.
        outcome: Its structured outcome (suggested_prerequisites).

    Returns:
        Workflow record dict, or None when no chain was launched
        (depth exhausted, no valid prerequisites, targets gone).
    """
    from flowsint_enrichers import ENRICHER_REGISTRY

    from ..celery import celery

    if is_stop_requested(job.sketch_id, db=session):
        record_activity(
            job.sketch_id,
            ActivityKind.INFO,
            job.enricher_name,
            "Prerequisite workflow not launched — AI stopped",
            detail=(
                "AI work was stopped on this sketch, so the "
                "prerequisite chain for this incomplete job was "
                "not launched."
            ),
            job_id=job.id,
            status=ActivityStatus.DONE,
        )
        return None
    prerequisites = [
        str(name)
        for name in (outcome.get("suggested_prerequisites") or [])
        if str(name) != job.enricher_name
        and ENRICHER_REGISTRY.enricher_exists(str(name))
    ]
    if not prerequisites:
        return None
    workflow = (job.outcome or {}).get("workflow") or {}
    depth = int(workflow.get("depth") or 0)
    if depth >= MAX_WORKFLOW_DEPTH:
        return None
    sketch_id = str(job.sketch_id)
    entities, uuids, labels = _entities_for_targets(
        sketch_id, job.target_node_uuids or []
    )
    if not entities:
        return None
    owner_id = str(job.created_by) if job.created_by else None
    job_service = create_enrichment_job_service(session)

    def _prepare(enricher_name: str, role: str) -> Tuple[Any, Any]:
        """Create (or reuse) a job and its celery signature."""
        child = job_service.create_job(
            job.sketch_id,
            enricher_name,
            uuids,
            target_labels=labels,
            created_by=job.created_by,
            clear_stop=False,
        )
        workflow_info = {
            "depth": depth + 1,
            "parent_job_id": str(job.id),
            "parent_enricher": job.enricher_name,
            "role": role,
        }
        if child.celery_task_id:
            # Already active; still tag it so its finalize can
            # trigger the follow-up watcher.
            job_service.merge_outcome(child.id, {"workflow": workflow_info})
            return child, None
        task_id = str(uuid.uuid4())
        job_service.attach_task(child.id, task_id)
        job_service.merge_outcome(child.id, {"workflow": workflow_info})
        signature = celery.signature(
            "run_enricher",
            args=[enricher_name, entities, sketch_id, owner_id],
            task_id=task_id,
        )
        return child, signature

    prerequisite_jobs: List[Dict[str, str]] = []
    for name in prerequisites:
        child, signature = _prepare(name, "prerequisite")
        prerequisite_jobs.append(
            {"enricher": name, "job_id": str(child.id)}
        )
        if signature is not None:
            signature.apply_async()
    followup, _followup_signature = _prepare(job.enricher_name, "followup")
    # The follow-up is dispatched by maybe_dispatch_followup once
    # every prerequisite job reaches a terminal state (celery
    # chords proved unreliable here: the unlock never fired).
    job_service.merge_outcome(followup.id, {
        "workflow": {"dispatched": False},
    })

    record = {
        "depth": depth + 1,
        "prerequisites_launched": prerequisite_jobs,
        "followup_job_id": str(followup.id),
        "followup_dispatched": False,
        "launched_at": _now_iso(),
    }
    job_service.merge_outcome(job.id, {"workflow": record})
    record_activity(
        job.sketch_id,
        ActivityKind.WORKFLOW_LAUNCHED,
        job.enricher_name,
        f"Launched prerequisite workflow for {job.enricher_name}",
        detail=(
            "Prerequisites: " + ", ".join(prerequisites)
            + f"; then {job.enricher_name} re-runs."
        ),
        meta={
            "prerequisites": prerequisites,
            "prerequisite_jobs": prerequisite_jobs,
            "followup_job_id": str(followup.id),
            "depth": depth + 1,
        },
        job_id=job.id,
        status=ActivityStatus.RUNNING,
    )
    audit = create_audit_service(session)
    audit.record(
        action="enrichment.workflow_launched",
        actor_type=AuditActorType.SYSTEM,
        sketch_id=job.sketch_id,
        target_type="enrichment_job",
        target_id=str(job.id),
        details={
            "enricher": job.enricher_name,
            "prerequisites": prerequisites,
            "followup_job_id": str(followup.id),
            "depth": depth + 1,
        },
    )
    maybe_dispatch_followup(session, job)
    return record


_TERMINAL_STATUSES = {"succeeded", "incomplete", "failed", "cancelled"}


def maybe_dispatch_followup(session: Session, finished_job: Any) -> bool:
    """Dispatch a workflow follow-up when its prerequisites are done.

    Called after every job finalize. Finds workflow records whose
    prerequisite list contains the finished job (via its recorded
    parent, plus a scan of recent sketch jobs as a fallback for
    reused prerequisite jobs), and dispatches the follow-up run
    exactly once when all prerequisites are terminal.

    Args:
        session: Database session.
        finished_job: The job that just reached a terminal state.

    Returns:
        True when a follow-up was dispatched.
    """
    from ..celery import celery
    from ..models import EnrichmentJob

    if is_stop_requested(finished_job.sketch_id, db=session):
        record_activity(
            finished_job.sketch_id,
            ActivityKind.INFO,
            "system",
            "Workflow follow-up not dispatched — AI stopped",
            detail=(
                "AI work was stopped on this sketch, so the queued "
                "follow-up run stays undispatched."
            ),
            job_id=finished_job.id,
            status=ActivityStatus.DONE,
        )
        return False
    job_service = create_enrichment_job_service(session)
    parents: List[Any] = []
    parent_id = ((finished_job.outcome or {}).get("workflow") or {}).get(
        "parent_job_id"
    )
    if parent_id:
        parent = job_service.get_job(uuid.UUID(parent_id))
        if parent is not None:
            parents.append(parent)
    recent = (
        session.query(EnrichmentJob)
        .filter(EnrichmentJob.sketch_id == finished_job.sketch_id)
        .order_by(EnrichmentJob.created_at.desc())
        .limit(100)
        .all()
    )
    for candidate in recent:
        workflow = (candidate.outcome or {}).get("workflow") or {}
        prereq_ids = {
            entry.get("job_id")
            for entry in workflow.get("prerequisites_launched") or []
        }
        if str(finished_job.id) in prereq_ids and candidate not in parents:
            parents.append(candidate)

    dispatched_any = False
    for parent in parents:
        workflow = (parent.outcome or {}).get("workflow") or {}
        if workflow.get("followup_dispatched"):
            continue
        followup_id = workflow.get("followup_job_id")
        prereq_ids = [
            entry.get("job_id")
            for entry in workflow.get("prerequisites_launched") or []
        ]
        if not followup_id or not prereq_ids:
            continue
        statuses = {}
        for prereq_id in prereq_ids:
            prereq = job_service.get_job(uuid.UUID(prereq_id))
            statuses[prereq_id] = _enum_value(prereq.status) if prereq else ""
        if not all(s in _TERMINAL_STATUSES for s in statuses.values()):
            continue
        followup = job_service.get_job(uuid.UUID(followup_id))
        if followup is None or _enum_value(followup.status) not in (
            "queued", "pending",
        ):
            continue
        # Claim the dispatch before sending so concurrent
        # finalizes cannot double-dispatch.
        job_service.merge_outcome(parent.id, {
            "workflow": {
                "followup_dispatched": True,
                "followup_dispatched_at": _now_iso(),
            },
        })
        job_service.merge_outcome(followup.id, {
            "workflow": {"dispatched": True},
        })
        entities, _uuids, _labels = _entities_for_targets(
            str(followup.sketch_id), followup.target_node_uuids or []
        )
        if not entities:
            job_service.mark_failed(
                followup.celery_task_id,
                "workflow follow-up: target nodes no longer in graph",
            )
            continue
        celery.signature(
            "run_enricher",
            args=[
                followup.enricher_name,
                entities,
                str(followup.sketch_id),
                str(followup.created_by) if followup.created_by else None,
            ],
            task_id=followup.celery_task_id,
        ).apply_async()
        record_activity(
            followup.sketch_id,
            ActivityKind.WORKFLOW_LAUNCHED,
            followup.enricher_name,
            f"Prerequisites done — re-running {followup.enricher_name}",
            detail="All prerequisite enrichers finished; the "
                   "follow-up run was dispatched.",
            meta={"parent_job_id": str(parent.id)},
            job_id=followup.id,
            status=ActivityStatus.RUNNING,
        )
        dispatched_any = True
    return dispatched_any


# --- Delta computation ------------------------------------------------


def compute_delta(
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
    edges_before: Dict[str, Tuple[str, str, str]],
    edges_after: Dict[str, Tuple[str, str, str]],
) -> Dict[str, Any]:
    """Graph changes between two snapshots.

    Args:
        before: uuid -> props before the run.
        after: uuid -> props after the run.
        edges_before: edge id -> (src uuid, tgt uuid, label).
        edges_after: edge id -> (src uuid, tgt uuid, label).

    Returns:
        Dict with new_nodes, changed_nodes (uuid -> changed keys),
        and new_edges lists.
    """
    new_nodes = [u for u in after if u not in before]
    changed: Dict[str, List[str]] = {}
    for node_uuid, props in after.items():
        if node_uuid not in before:
            continue
        keys = [
            k for k in set(props) | set(before[node_uuid])
            if str(props.get(k)) != str(before[node_uuid].get(k))
            and k not in ("collected_at",)
        ]
        if keys:
            changed[node_uuid] = sorted(keys)
    new_edges = [
        edges_after[eid] for eid in edges_after if eid not in edges_before
    ]
    return {
        "new_nodes": new_nodes,
        "changed_nodes": changed,
        "new_edges": new_edges,
        "new_edge_ids": [
            eid for eid in edges_after if eid not in edges_before
        ],
    }


def _node_summary(props: Dict[str, Any]) -> Dict[str, Any]:
    """Compact identifying summary of one node for LLM facts."""
    keep = (
        "full_name", "first_name", "last_name", "birth_date", "age",
        "investigation_role", "value", "phone", "email", "city",
        "state", "zip", "source",
    )
    return {k: props[k] for k in keep if props.get(k) not in (None, "")}


def _host_merge_check(
    sketch_id: str,
    element_id: str,
    requester_email: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Ask the host API to resolve one new person against the graph.

    The requester email (job owner) lets the host retry graph
    reads with a token the investigation accepts: the host's
    service account lacks access to investigations it was never
    added to, which silently errored every merge check on the
    Farrah sketch (2026-12-02).
    """
    import urllib.request

    token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # Anchor on the new node: host resolves it against everyone.
    body_dict: Dict[str, Any] = {
        "sketch_id": sketch_id,
        "node_id": element_id,
        "use_llm": False,
    }
    if requester_email:
        body_dict["requester_email"] = requester_email
    body = json.dumps(body_dict).encode()
    request = urllib.request.Request(
        f"{_HOST_API_BASE}/trigger-merge", data=body, method="POST",
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=300) as resp:
        return json.loads(resp.read().decode())


def _parse_llm_json(text: str) -> Optional[Dict[str, Any]]:
    """Parse strict-JSON LLM output, tolerating code fences."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _sanitize_review(
    parsed: Optional[Dict[str, Any]],
    allowed_enrichers: set,
    node_labels: Dict[str, str],
) -> Dict[str, Any]:
    """Validate LLM review output against registry + graph labels."""
    inferences: List[Dict[str, Any]] = []
    next_tools: List[Dict[str, Any]] = []
    if not parsed:
        return {"inferences": inferences, "next_tools": next_tools}
    label_set = set(node_labels.values())
    for item in parsed.get("inferences") or []:
        if not isinstance(item, dict) or not item.get("summary"):
            continue
        try:
            confidence = float(item.get("confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        inferences.append({
            "kind": str(item.get("kind") or "other")[:40],
            "summary": str(item["summary"])[:600],
            "confidence": max(0.0, min(1.0, confidence)),
            "evidence": str(item.get("evidence") or "")[:600],
            "people": [
                str(p) for p in (item.get("people") or [])
                if str(p) in label_set
            ][:6],
        })
    seen = set()
    for item in parsed.get("next_tools") or []:
        if not isinstance(item, dict):
            continue
        enricher = str(item.get("enricher") or "")
        target = str(item.get("target") or "")
        if enricher not in allowed_enrichers or target not in label_set:
            continue
        if (enricher, target) in seen:
            continue
        seen.add((enricher, target))
        try:
            priority = int(item.get("priority") or 2)
        except (TypeError, ValueError):
            priority = 2
        next_tools.append({
            "enricher": enricher,
            "target": target,
            "target_uuid": next(
                (u for u, lbl in node_labels.items() if lbl == target), None
            ),
            "reason": str(item.get("reason") or "")[:400],
            "priority": max(1, min(3, priority)),
        })
    return {"inferences": inferences[:10], "next_tools": next_tools[:10]}


def _phasing_graph(
    graph: Any,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Uuid-keyed phasing graph from a live GraphData object.

    Args:
        graph: GraphData with nodes/edges carrying uuids.

    Returns:
        (nodes, edges) in the enrichment_phasing shape.
    """
    nodes: Dict[str, Dict[str, Any]] = {}
    for node in graph.nodes:
        if not node.uuid:
            continue
        nodes[node.uuid] = {
            "label": node.nodeLabel or "",
            "type": str(node.nodeType or "").lower(),
            "props": node_props_dict(node),
        }
    by_id = {n.id: n for n in graph.nodes if n.id}
    edges: List[Dict[str, Any]] = []
    for edge in graph.edges:
        src = by_id.get(edge.source)
        tgt = by_id.get(edge.target)
        if src is None or tgt is None or not src.uuid or not tgt.uuid:
            continue
        edges.append({
            "source": src.uuid,
            "target": tgt.uuid,
            "label": str(edge.label or "").upper(),
            "props": dict(getattr(edge, "properties", None) or {}),
        })
    return nodes, edges


def _rerank_next_tools(
    review: Dict[str, Any],
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Re-rank AI next-tool recommendations under the phasing doctrine.

    The LLM proposes; the doctrine disposes. Each recommendation
    is assigned its target's phase (primary 1, most-linked
    family 2, linked entity 3), titled "Enrich {target} —
    {purpose}", and sorted by (phase, link strength, tool
    order). Recommendations that violate phasing — enriching a
    restricted or zero-link person, or an entity tied to neither
    the primary nor the current Phase-2 target — are dropped
    with the reason recorded in ``dropped_next_tools``.

    Args:
        review: Sanitized review dict from ``_sanitize_review``.
        nodes: Uuid-keyed phasing nodes.
        edges: Uuid-keyed phasing edges.

    Returns:
        The review dict with re-ranked ``next_tools`` (each
        carrying phase, phase_label, title, link_strength,
        link_evidence) and ``dropped_next_tools``.
    """
    from .enrichment_phasing import (
        ENTITY_TOOL_ORDER,
        PROMOTION_LINK_THRESHOLD,
        enrich_title,
        link_strength,
        phase_label,
        rank_people,
        tool_order_index,
    )

    def role_of(uuid_: str) -> str:
        return str(
            (nodes.get(uuid_) or {}).get("props", {}).get(
                "investigation_role"
            ) or ""
        ).strip()

    primary_uuids = [
        u for u in nodes if role_of(u) == "primary_subject"
    ]
    people = [
        u for u, n in nodes.items()
        if n.get("type") == "individual" and u not in primary_uuids
    ]
    ranked = rank_people(people, primary_uuids, nodes, edges)
    link_info = {
        u: (score, evidence) for u, score, evidence, _p in ranked
    }
    family_ranked = [
        entry for entry in ranked
        if role_of(entry[0]) == "family_member" and entry[1] > 0
    ]
    current_target = family_ranked[0][0] if family_ranked else None

    adjacency: Dict[str, set] = {}
    for edge in edges:
        adjacency.setdefault(edge["source"], set()).add(edge["target"])
        adjacency.setdefault(edge["target"], set()).add(edge["source"])

    kept: List[Tuple[Tuple[Any, ...], Dict[str, Any]]] = []
    dropped: List[Dict[str, Any]] = []
    for rec in review.get("next_tools") or []:
        target_uuid = str(rec.get("target_uuid") or "")
        node = nodes.get(target_uuid) or {}
        node_type = str(node.get("type") or "").lower()
        label = str(rec.get("target") or node.get("label") or "")
        score, evidence = link_info.get(target_uuid, (0, []))
        phase: Optional[int] = None
        reason = ""
        if target_uuid in primary_uuids:
            phase = 1
        elif node_type == "individual":
            if role_of(target_uuid) == "family_member" and score > 0:
                phase = 2
            elif score >= PROMOTION_LINK_THRESHOLD:
                reason = (
                    f"{label} is restricted with {score} link(s) to "
                    "the primary; promotion to family member must "
                    "come before enrichment."
                )
            elif score <= 0:
                reason = (
                    f"{label} has no links to the primary target; "
                    "enrichment effort stays on the primary picture."
                )
            else:
                reason = (
                    f"{label} is restricted with only {score} "
                    "link(s) to the primary; below the promotion "
                    "threshold."
                )
        elif node_type in ENTITY_TOOL_ORDER:
            neighbors = adjacency.get(target_uuid, set())
            if (
                not primary_uuids
                or neighbors & set(primary_uuids)
                or (current_target and current_target in neighbors)
            ):
                phase = 3
            else:
                reason = (
                    f"{label} is tied to neither the primary nor "
                    "the current Phase-2 target."
                )
        else:
            reason = f"{label} is not an enrichable entity type."

        if phase is None:
            dropped.append({
                "enricher": rec.get("enricher"),
                "target": label,
                "target_uuid": target_uuid or None,
                "reason": reason,
            })
            continue
        ranked_rec = dict(rec)
        ranked_rec["phase"] = phase
        ranked_rec["phase_label"] = phase_label(
            phase, label if phase == 2 else None
        )
        ranked_rec["title"] = enrich_title(str(rec.get("enricher") or ""), label)
        ranked_rec["link_strength"] = score if phase == 2 else None
        ranked_rec["link_evidence"] = evidence if phase == 2 else []
        kept.append((
            (
                phase,
                -score if phase == 2 else 0,
                tool_order_index(str(rec.get("enricher") or "")),
                label.lower(),
            ),
            ranked_rec,
        ))

    kept.sort(key=lambda item: item[0])
    review["next_tools"] = [rec for _key, rec in kept]
    review["dropped_next_tools"] = dropped
    return review


def _llm_review(facts: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Run the local LLM over delta facts; None when unavailable."""
    try:
        from ..llm import ChatMessage as LLMChatMessage
        from ..llm import MessageRole
        from .analysis_generation import _llm_provider, _run_coro

        facts_json = json.dumps(facts, default=str)
        if len(facts_json) > _MAX_FACT_CHARS:
            facts_json = facts_json[:_MAX_FACT_CHARS] + "…(truncated)"
        messages = [
            LLMChatMessage(role=MessageRole.SYSTEM, content=_REVIEW_SYSTEM_PROMPT),
            LLMChatMessage(
                role=MessageRole.USER,
                content=f"Review this enrichment delta:\n\n{facts_json}",
            ),
        ]
        provider = _llm_provider()
        text = _run_coro(provider.complete(messages))
        return _parse_llm_json(text)
    except Exception as exc:  # noqa: BLE001 - review must not fail the job
        Logger.error(None, {"message": f"AI delta review LLM unavailable: {exc}"})
        return None


def _analysis_content(
    job: Any,
    delta: Dict[str, Any],
    review: Dict[str, Any],
    merge_checks: List[Dict[str, Any]],
    node_labels: Dict[str, str],
) -> Dict[str, Any]:
    """Build the Analysis document body for one AI delta review."""
    blocks: List[Dict[str, Any]] = [
        heading(2, f"AI review — {job.enricher_name}"),
        paragraph(
            "Automatic review of what this enrichment run added: "
            f"{len(delta['new_nodes'])} new node(s), "
            f"{len(delta['changed_nodes'])} changed node(s), "
            f"{len(delta['new_edges'])} new relationship(s)."
        ),
    ]
    if delta["new_nodes"]:
        blocks.append(heading(3, "New nodes"))
        blocks.append(bullet_list([
            node_labels.get(u, u) for u in delta["new_nodes"][:25]
        ]))
    if merge_checks:
        blocks.append(heading(3, "Duplicate checks"))
        lines = []
        for check in merge_checks:
            label = node_labels.get(check["node_uuid"], check["node_uuid"])
            if check.get("flagged"):
                lines.append(
                    f"{label}: possible duplicate flagged for merge review."
                )
            elif check.get("error"):
                lines.append(f"{label}: duplicate check failed ({check['error']}).")
            else:
                lines.append(f"{label}: no duplicate found.")
        blocks.append(bullet_list(lines))
    if review["inferences"]:
        blocks.append(heading(3, "Assumptions to consider"))
        blocks.append(bullet_list([
            f"{i['summary']} (confidence {i['confidence']:.0%})"
            + (f" Evidence: {i['evidence']}" if i["evidence"] else "")
            for i in review["inferences"]
        ]))
    if review["next_tools"]:
        blocks.append(heading(3, "Recommended next tools"))
        blocks.append(bullet_list([
            f"{t.get('title') or t['enricher']} — {t['reason']}"
            for t in review["next_tools"]
        ]))
    if review.get("dropped_next_tools"):
        blocks.append(heading(3, "Recommendations held by phasing"))
        blocks.append(bullet_list([
            f"{t['enricher']} on {t['target']} — {t['reason']}"
            for t in review["dropped_next_tools"]
        ]))
    if not review["inferences"] and not review["next_tools"]:
        blocks.append(paragraph(
            "No additional assumptions or tool recommendations from "
            "this delta; the Review tab's gap-based next steps still apply."
        ))
    return doc(blocks)


def review_enrichment_delta(
    session: Session,
    job: Any,
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
    edges_before: Dict[str, Tuple[str, str, str]],
    edges_after: Dict[str, Tuple[str, str, str]],
) -> Optional[Dict[str, Any]]:
    """Review one job's graph delta and persist the findings.

    Runs deterministic merge checks on new people, asks the LLM
    for assumptions + next-tool recommendations, stores an
    Analysis document, and records the structured review on the
    job outcome. Returns the review record, or None when the
    delta is empty.
    """
    from flowsint_enrichers import ENRICHER_REGISTRY

    delta = compute_delta(before, after, edges_before, edges_after)
    if not delta["new_nodes"] and not delta["changed_nodes"] \
            and not delta["new_edges"]:
        return None
    sketch_id = str(job.sketch_id)

    graph_service = create_graph_service(
        sketch_id=sketch_id, enable_batching=False
    )
    graph = graph_service.get_sketch_graph()
    node_labels = {n.uuid: (n.nodeLabel or "") for n in graph.nodes if n.uuid}
    node_types = {n.uuid: (n.nodeType or "") for n in graph.nodes if n.uuid}
    element_by_uuid = {n.uuid: n.id for n in graph.nodes if n.uuid}

    # Deterministic duplicate checks on new people.
    merge_checks: List[Dict[str, Any]] = []
    new_people = [
        u for u in delta["new_nodes"]
        if node_types.get(u, "").lower() == "individual"
    ]
    requester_email: Optional[str] = None
    if getattr(job, "created_by", None):
        try:
            from ..models import Profile

            profile = session.get(Profile, job.created_by)
            if profile is not None:
                requester_email = getattr(profile, "email", None)
        except Exception:  # noqa: BLE001 - merge check still runs
            requester_email = None
    for node_uuid in new_people[:MAX_MERGE_CHECKS]:
        try:
            result = _host_merge_check(
                sketch_id, element_by_uuid[node_uuid],
                requester_email=requester_email,
            ) or {}
            check: Dict[str, Any] = {
                "node_uuid": node_uuid,
                "flagged": len(result.get("flagged") or []),
                "merged": len(result.get("merges") or []),
                "status": result.get("status"),
            }
            # Host errors must surface, never collapse to a bare
            # status: a silent "error" hid a 403 for a whole
            # investigation (Farrah, 2026-12-02).
            if result.get("status") == "error" or result.get("error"):
                check["error"] = str(
                    result.get("error") or "host merge check failed"
                )[:300]
                if result.get("error_code"):
                    check["error_code"] = str(result["error_code"])[:80]
            merge_checks.append(check)
        except Exception as exc:  # noqa: BLE001
            merge_checks.append({"node_uuid": node_uuid, "error": str(exc)[:200]})
    merge_check_errors = [
        {
            "node_uuid": c["node_uuid"],
            "error": c["error"],
            "error_code": c.get("error_code"),
        }
        for c in merge_checks
        if c.get("error")
    ]

    # LLM review over the delta + subject context.
    subjects = [
        _node_summary(props) | {"label": node_labels.get(u, "")}
        for u, props in after.items()
        if props.get("investigation_role") == "primary_subject"
    ]
    # Phasing context for the LLM: who the primary is and who
    # ranks next by link strength, so recommendations start
    # inside the doctrine (the deterministic re-rank enforces
    # it regardless).
    phasing_nodes, phasing_edges = _phasing_graph(graph)
    from .enrichment_phasing import rank_people as _rank_people

    _primary_uuids = [
        u for u, n in phasing_nodes.items()
        if str(n["props"].get("investigation_role") or "")
        == "primary_subject"
    ]
    _people = [
        u for u, n in phasing_nodes.items()
        if n.get("type") == "individual" and u not in _primary_uuids
    ]
    ranked_next_targets = [
        {
            "label": phasing_nodes[u]["label"],
            "role": str(
                phasing_nodes[u]["props"].get("investigation_role") or ""
            ),
            "link_strength": score,
            "link_evidence": evidence,
        }
        for u, score, evidence, _p in _rank_people(
            _people, _primary_uuids, phasing_nodes, phasing_edges
        )[:6]
        if score > 0
    ]

    facts = {
        "enricher": job.enricher_name,
        "targets": list(job.target_labels or []),
        "primary_subjects": subjects,
        "ranked_next_targets": ranked_next_targets,
        "new_nodes": [
            {"label": node_labels.get(u, ""), "type": node_types.get(u, ""),
             **_node_summary(after.get(u) or {})}
            for u in delta["new_nodes"][:25]
        ],
        "changed_nodes": [
            {"label": node_labels.get(u, ""), "changed": keys,
             **_node_summary(after.get(u) or {})}
            for u, keys in list(delta["changed_nodes"].items())[:15]
        ],
        "new_relationships": [
            {
                "from": node_labels.get(src, src),
                "label": label,
                "to": node_labels.get(tgt, tgt),
            }
            for src, tgt, label in delta["new_edges"][:30]
        ],
        "allowed_enrichers": sorted(
            entry.get("name")
            for entry in ENRICHER_REGISTRY.list()
            if isinstance(entry, dict)
            and str(entry.get("name") or "").startswith((
                "individual_to_", "phone_to_", "email_to_",
                "username_to_", "location_to_",
            ))
        ),
    }
    allowed = set(facts["allowed_enrichers"])
    review = _sanitize_review(_llm_review(facts), allowed, node_labels)
    review = _rerank_next_tools(review, phasing_nodes, phasing_edges)

    record: Dict[str, Any] = {
        "reviewed_at": _now_iso(),
        "delta": {
            "new_nodes": len(delta["new_nodes"]),
            "changed_nodes": len(delta["changed_nodes"]),
            "new_edges": len(delta["new_edges"]),
            "created_node_ids": list(delta["new_nodes"]),
            "created_edge_ids": list(delta.get("new_edge_ids") or []),
            "changed_node_ids": sorted(delta["changed_nodes"].keys()),
        },
        "merge_checks": merge_checks,
        "merge_check_errors": merge_check_errors,
        "inferences": review["inferences"],
        "next_tools": review["next_tools"],
        "dropped_next_tools": review.get("dropped_next_tools") or [],
    }

    # Persist as an Analysis document on the investigation.
    try:
        from .analysis_service import create_analysis_service

        sketch = job.sketch_id
        from ..repositories import SketchRepository

        sketch_row = SketchRepository(session).get_by_id(sketch)
        if sketch_row is not None and job.created_by:
            analysis = create_analysis_service(session).create(
                title=f"AI review — {job.enricher_name} ({_now_iso()[:10]})",
                description=(
                    "Automatic post-enrichment review: assumptions "
                    "and recommended next tools from the latest "
                    f"{job.enricher_name} run."
                ),
                content=_analysis_content(
                    job, delta, review, merge_checks, node_labels
                ),
                investigation_id=sketch_row.investigation_id,
                owner_id=job.created_by,
            )
            record["analysis_id"] = str(analysis.id)
    except Exception as exc:  # noqa: BLE001
        record["analysis_error"] = str(exc)[:300]

    create_enrichment_job_service(session).merge_outcome(
        job.id, {"ai_review": record}
    )
    audit = create_audit_service(session)
    audit.record(
        action="enrichment.ai_review",
        actor_type=AuditActorType.AI_ASSISTANT,
        sketch_id=job.sketch_id,
        target_type="enrichment_job",
        target_id=str(job.id),
        details={
            "enricher": job.enricher_name,
            "inferences": len(review["inferences"]),
            "next_tools": [
                f"{t['enricher']}@{t['target']}" for t in review["next_tools"]
            ],
            "merge_checks": len(merge_checks),
            "analysis_id": record.get("analysis_id"),
        },
    )
    top_tools = [
        f"{t.get('title') or t['enricher']} — {t['reason']}"
        for t in review["next_tools"][:3]
    ]
    flagged = sum(1 for c in merge_checks if c.get("flagged"))
    merge_error_note = ""
    if merge_check_errors:
        merge_error_note = (
            f" Duplicate checks FAILED for {len(merge_check_errors)} "
            f"person(s): {merge_check_errors[0]['error']}"
        )
    record_activity(
        job.sketch_id,
        ActivityKind.AI_REVIEW,
        "ai_assistant",
        f"AI review after {job.enricher_name}",
        detail=(
            f"{len(review['inferences'])} assumption(s), "
            f"{len(review['next_tools'])} next tool(s) recommended"
            + (f", {flagged} possible duplicate(s) flagged" if flagged else "")
            + merge_error_note
            + (". Next: " + " | ".join(top_tools) if top_tools else ".")
        ),
        meta={
            "enricher": job.enricher_name,
            "inferences": len(review["inferences"]),
            "next_tools": [
                {"enricher": t["enricher"], "target": t["target"],
                 "reason": t["reason"]}
                for t in review["next_tools"]
            ],
            "merge_checks": len(merge_checks),
            "merge_flagged": flagged,
            "merge_check_errors": merge_check_errors,
            "analysis_id": record.get("analysis_id"),
            "delta": record["delta"],
        },
        job_id=job.id,
        status=(
            ActivityStatus.FAILED if merge_check_errors else ActivityStatus.DONE
        ),
    )
    return record
