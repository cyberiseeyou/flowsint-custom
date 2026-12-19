"""Post-enrichment workflow: no-rerun bookkeeping + AI delta review.

Two things happen automatically after an enricher job finishes:

1. **No-rerun bookkeeping (Track H1).** When a job ends
   incomplete because sources could not be checked yet (e.g.
   photos needs emails before Gravatar can run), NO chain
   launches: the pair is settled forever, prerequisite tools
   surface as ordinary next steps when they have never
   executed, and the original never re-runs after them. Legacy
   pre-H1 follow-up jobs are cancelled, never dispatched.

2. **AI delta review.** The graph changes a job made (new nodes,
   changed properties, new relationships) are reviewed:
   deterministic merge resolution runs on new people so duplicates
   surface as merge candidates immediately, the new data is
   validated against the correct person, significant findings are
   written as notes and allowlisted property updates on the
   nodes, and the local LLM reads the delta against the existing
   graph to record assumptions (family links, household,
   identity, relevance) and recommend the next tools to run, with
   reasons. Results persist on the job outcome (where the Review
   tab's next steps pick up the recommendations), in Activity,
   and on the nodes themselves.

   No Analysis document is created per enricher run (Mat,
   2026-12-07: "Creating an analysis for each enricher run is
   not helpful"). Analysis documents remain available on
   explicit request only — the Create Analysis command /
   ``analysis_generation.generate_analysis`` and the dossier
   builder — and Analyses created by earlier per-run reviews are
   left untouched.

Both are best-effort: a workflow or review failure is recorded
and never fails the enrichment job itself. LLM output is
validated (enricher names must exist, targets must be real
nodes) before anything is stored as a recommendation.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus, AuditActorType
from ..host_merge_auth import host_merge_headers
from ..host_api_client import post_json_with_429_retry
from ..graph import create_graph_service
from ..graph.types import node_props_dict
from ..logger import Logger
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
{"inferences": [{"kind": "family_link|household|identity|relevance|other", "summary": "...", "confidence": 0.0-1.0, "evidence": "...", "people": ["label", ...]}], "next_tools": [{"enricher": "name", "target": "node label", "reason": "...", "priority": 1-3}], "notes": [{"target": "node label", "text": "...", "evidence": "..."}], "property_updates": [{"target": "node label", "field": "employer|occupation|education", "value": "...", "evidence": "..."}]}

Your duties, in order:
1. VALIDATE: the facts include deterministic validation verdicts. Data flagged contradicted/unverified may reference the wrong person — never build inferences on it without saying so, and recommend the tool that would resolve the attribution.
2. NOTE what is significant: write short investigator notes for new identifiers, addresses, employers, court events, relatives, and photos. Every note cites its evidence.
3. UPDATE properties only where evidence directly supports the value (employer, occupation, education). Never propose identity fields (name, birth date).
4. NEXT TOOLS from gaps only: the facts list executed_pairs (tools already run per target — "already ran, do not call"). Executed pairs are settled forever under the no-rerun rule: never recommend one, even if new inputs appeared or a prerequisite completed (the server drops executed pairs). The only exception in the system is an investigator retry of a failed job, which you cannot invoke — do not recommend retries either."""


def _count_by_kind(actions: List[Dict[str, Any]]) -> Dict[str, int]:
    """Count reconciliation actions by their ``kind`` field.

    Args:
        actions: Applied-action dicts from ``reconcile_sketch``;
            each carries a ``kind`` such as
            ``complete_partial_phone`` or ``merge_location_node``.

    Returns:
        Mapping of kind to count; entries without a usable kind
        are counted under ``"unknown"``.
    """
    counts: Dict[str, int] = {}
    for action in actions or []:
        kind = ""
        if isinstance(action, dict):
            kind = str(action.get("kind") or "").strip()
        counts[kind or "unknown"] = counts.get(kind or "unknown", 0) + 1
    return counts


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _enum_value(value: Any) -> str:
    """String value of an enum-or-string field."""
    return str(getattr(value, "value", value) or "")


# --- Run ledger helpers ----------------------------------------------------


def _ledger_for_sketch(
    session: Session, sketch_id: Any
) -> Tuple[Dict[Tuple[str, str], Any], Dict[str, str]]:
    """(run ledger, merge-alias map) for one sketch.

    The ledger is the no-rerun guard (Mat, 2026-12-07): any
    executed pair is settled forever. This review-side copy is
    fail-soft (recommendation filtering only); the launch-side
    guard in ``execution_guard`` is fail-closed, so a ledger
    failure here can never cause a re-run — at worst a stale
    recommendation is dropped at launch time.
    """
    try:
        from ..repositories import EnrichmentJobRepository
        from .run_ledger import build_ledger, canonical_uuid_map

        jobs = EnrichmentJobRepository(session).get_by_sketch(
            uuid.UUID(str(sketch_id)), limit=500
        )
        graph = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        ).get_sketch_graph()
        nodes, edges = _phasing_graph(graph)
        return build_ledger(jobs, nodes, edges), canonical_uuid_map(nodes)
    except Exception as exc:  # noqa: BLE001 - ledger is a guard, not a gate
        Logger.error(
            str(sketch_id), {"message": f"Run ledger build failed: {exc}"}
        )
        return {}, {}


def _ledger_state_for(
    ledger: Dict[Tuple[str, str], Any],
    aliases: Dict[str, str],
    enricher: str,
    target_uuids: Sequence[str],
) -> List[Any]:
    """Ledger entries for one enricher across target uuids."""
    from .run_ledger import resolve_canonical

    return [
        ledger[(enricher, resolve_canonical(str(target), aliases))]
        for target in target_uuids
        if (enricher, resolve_canonical(str(target), aliases)) in ledger
    ]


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
) -> Dict[str, Any]:
    """Record that no prerequisite chain launches (Track H1).

    Before H1 this launched the prerequisite enrichers itself
    and re-ran the original enricher after them. Under Mat's
    no-rerun rule (2026-12-07) that chain is abolished: the
    incomplete pair is settled forever, prerequisite tools are
    ordinary never-executed pairs that surface as next steps on
    their own merits, and the original never reappears after a
    prerequisite runs. This function only records that outcome
    on the job and in Activity — it creates no jobs.

    Args:
        session: Database session.
        job: The incomplete enrichment job.
        outcome: Its structured outcome (suggested_prerequisites).

    Returns:
        Workflow record dict with ``launched: False``.
    """
    prerequisites = [
        str(name)
        for name in (outcome.get("suggested_prerequisites") or [])
        if str(name) and str(name) != job.enricher_name
    ]
    record = {
        "launched": False,
        "reason": (
            "no-rerun rule: prerequisite chains no longer "
            "auto-launch and the original pair stays settled; "
            "prerequisites surface as next steps when they have "
            "never executed"
        ),
        "prerequisites": prerequisites,
        "recorded_at": _now_iso(),
    }
    try:
        job_service = create_enrichment_job_service(session)
        job_service.merge_outcome(job.id, {"workflow": record})
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail jobs
        Logger.error(
            str(job.sketch_id),
            {"message": f"Workflow no-launch record failed: {exc}"},
        )
    record_activity(
        job.sketch_id,
        ActivityKind.INFO,
        job.enricher_name,
        f"{job.enricher_name} incomplete — no automatic re-run",
        detail=(
            "Sources could not all be checked"
            + (
                f"; suggested prerequisite(s): {', '.join(prerequisites)}"
                if prerequisites else ""
            )
            + ". Under the no-rerun rule this pair is settled: "
            "prerequisites appear as next steps on their own "
            "merits, and this tool will not re-run after them."
        ),
        meta={"prerequisites": prerequisites, "workflow": record},
        job_id=job.id,
        status=ActivityStatus.DONE,
    )
    return record


_TERMINAL_STATUSES = {"succeeded", "incomplete", "failed", "cancelled"}


def maybe_dispatch_followup(session: Session, finished_job: Any) -> bool:
    """Cancel legacy workflow follow-ups; never dispatch (H1).

    Pre-H1 prerequisite chains queued a follow-up job that
    re-ran the original enricher once prerequisites finished.
    Those re-runs are now prohibited: any still-queued legacy
    follow-up is cancelled with the reason recorded, and no
    follow-up is ever dispatched.

    Args:
        session: Database session.
        finished_job: The job that just reached a terminal state.

    Returns:
        Always False (nothing is dispatched under H1).
    """
    from ..models import EnrichmentJob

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

    for parent in parents:
        workflow = (parent.outcome or {}).get("workflow") or {}
        if workflow.get("followup_dispatched"):
            continue
        followup_id = workflow.get("followup_job_id")
        if not followup_id:
            continue
        followup = job_service.get_job(uuid.UUID(followup_id))
        if followup is None or _enum_value(followup.status) not in (
            "queued", "pending",
        ):
            continue
        job_service.merge_outcome(parent.id, {
            "workflow": {
                "followup_dispatched": False,
                "followup_cancelled_reason": (
                    "no-rerun rule: follow-up re-runs are "
                    "prohibited; the original pair stays settled"
                ),
            },
        })
        job_service.mark_cancelled(followup.id)
        record_activity(
            followup.sketch_id,
            ActivityKind.INFO,
            followup.enricher_name,
            f"{followup.enricher_name} follow-up cancelled — no re-run",
            detail=(
                "A pre-H1 prerequisite chain had queued this "
                "follow-up re-run. Under the no-rerun rule the "
                "original pair is settled, so the follow-up was "
                "cancelled instead of dispatched."
            ),
            meta={"parent_job_id": str(parent.id)},
            job_id=followup.id,
            status=ActivityStatus.DONE,
        )
    return False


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
    requester_profile: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Ask the host API to resolve one new person against the graph.

    The job owner's identity lets the host retry graph reads
    with a token the investigation accepts: the host's service
    account lacks access to investigations it was never added
    to, which silently errored every merge check on the Farrah
    sketch (2026-12-02).

    ``requester_profile`` is the job-owner ``Profile`` row loaded
    from the database by ``job.created_by``; a short-lived JWT
    for that profile goes in ``X-Flowsint-Token`` for the
    hardened host API, which rejects ``requester_email``-only
    calls. The email stays in the body for the old host during
    the swap window (old host ignores the header, new host
    ignores the email). Never pass an identity from request
    input here.
    """

    token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if requester_profile is not None:
        headers.update(host_merge_headers(requester_profile))
    # Anchor on the new node: host resolves it against everyone.
    body_dict: Dict[str, Any] = {
        "sketch_id": sketch_id,
        "node_id": element_id,
        "use_llm": False,
    }
    if requester_email:
        body_dict["requester_email"] = requester_email
    # 429s are waited out: up to MAX_MERGE_CHECKS anchors per job
    # can burst against the host token bucket when jobs finish
    # together or a resolve-all is running concurrently.
    return post_json_with_429_retry(
        f"{_HOST_API_BASE}/trigger-merge", body_dict, headers,
        timeout=300,
    )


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


# --- Person validation + significance (Mat, 2026-12-02) --------------------
#
# After an enrichment runs, the AI's first job is validating that
# the new data references the correct person; its second is
# reviewing the information and recording what is significant
# (notes + evidence-backed property updates). Deterministic
# checks run first; the LLM only adds judgment on top.

#: Fields the AI review may fill (never identity fields; seeded
#: values are additionally protected per-node).
_AI_UPDATABLE_FIELDS = frozenset({"employer", "occupation", "education"})

_KINSHIP_EDGE_LABELS = frozenset({
    "PARENT_OF", "CHILD_OF", "SPOUSE_OF", "SIBLING_OF",
    "MARRIED_TO", "RELATED_TO",
})


def _name_tokens(value: Any) -> List[str]:
    """Lowercased alphabetic name tokens."""
    return [
        t for t in re.split(r"[^a-z]+", str(value or "").lower()) if t
    ]


def _birth_year_of(props: Dict[str, Any]) -> Optional[int]:
    """Birth year int from props, or None."""
    for key in ("birth_date", "birth_year", "dob"):
        match = re.match(r"^(\d{4})", str(props.get(key) or "").strip())
        if match:
            return int(match.group(1))
    return None


def _seed_states(props: Dict[str, Any]) -> set:
    """States named by seed anchors (known addresses/prior cities)."""
    states = set()
    anchors = props.get("seed_anchors")
    if isinstance(anchors, str):
        try:
            anchors = json.loads(anchors)
        except ValueError:
            anchors = {}
    if isinstance(anchors, dict):
        for key in ("known_addresses", "prior_cities"):
            values = anchors.get(key) or []
            if isinstance(values, str):
                values = [values]
            for value in values:
                match = re.search(r"\b([A-Z]{2})\b", str(value))
                if match:
                    states.add(match.group(1))
    return states


def validate_delta(
    job: Any,
    delta: Dict[str, Any],
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
    node_types: Dict[str, str],
    node_labels: Dict[str, str],
    new_edges: Sequence[Tuple[str, str, str]],
) -> Dict[str, Any]:
    """Validate new/changed data against the correct person.

    Deterministic checks against seed anchors and pre-run facts:
    birth-year conflicts, middle-initial conflicts, states
    disjoint from seed history, namesake risks on new people,
    and unverified record documents. Data is flagged, never
    removed (data-retention rule).

    Returns:
        {"checked": int, "corroborated": int, "flags": [...]}
        where each flag is {node_uuid, status, kind, detail}.
    """
    flags: List[Dict[str, Any]] = []
    checked = 0
    corroborated = 0
    targets = [str(t) for t in (job.target_node_uuids or []) if t]

    def flag(uuid_: str, status: str, kind: str, detail: str) -> None:
        flags.append({
            "node_uuid": uuid_, "status": status,
            "kind": kind, "detail": detail,
        })

    # Changed facts on the run's own targets.
    for target in targets:
        old = before.get(target) or {}
        new = after.get(target) or {}
        if not new:
            continue
        old_year = _birth_year_of(old)
        new_year = _birth_year_of(new)
        if old_year and new_year and old_year != new_year:
            checked += 1
            if abs(old_year - new_year) > 2:
                flag(
                    target, "contradicted", "birth_conflict",
                    f"Birth year changed {old_year} → {new_year}; "
                    "may reference a different person.",
                )
            else:
                flag(
                    target, "unverified", "birth_variance",
                    f"Birth year varies {old_year} vs {new_year}; "
                    "confirm which source is authoritative.",
                )
        elif old_year and new_year:
            checked += 1
            corroborated += 1
        anchors = old.get("seed_anchors")
        if isinstance(anchors, str):
            try:
                anchors = json.loads(anchors)
            except ValueError:
                anchors = {}
        seed_middle = ""
        if isinstance(anchors, dict):
            seed_middle = str(anchors.get("middle_name") or "").strip()
        new_middle = str(new.get("middle_name") or "").strip()
        if seed_middle and new_middle and (
            seed_middle[0].lower() != new_middle[0].lower()
        ):
            checked += 1
            flag(
                target, "contradicted", "middle_initial_conflict",
                f"Middle name '{new_middle}' conflicts with the "
                f"seeded '{seed_middle}'.",
            )
        seed_states = _seed_states(old)
        new_state = str(new.get("state") or "").strip().upper()
        if seed_states and new_state and new_state not in seed_states:
            checked += 1
            flag(
                target, "unverified", "state_disjoint",
                f"New state {new_state} is outside the seeded "
                f"history ({', '.join(sorted(seed_states))}); "
                "confirm the move or the attribution.",
            )

    # New people: namesake risk against the run's targets.
    target_names = {
        t: _name_tokens(
            (after.get(t) or {}).get("full_name") or node_labels.get(t)
        )
        for t in targets
    }
    for uuid_ in delta["new_nodes"]:
        if node_types.get(uuid_, "").lower() != "individual":
            continue
        props = after.get(uuid_) or {}
        tokens = _name_tokens(props.get("full_name") or node_labels.get(uuid_))
        if not tokens:
            continue
        checked += 1
        for target, t_tokens in target_names.items():
            if not t_tokens:
                continue
            same_last = tokens[-1] == t_tokens[-1]
            first_close = (
                tokens[0] == t_tokens[0]
                or tokens[0][:3] == t_tokens[0][:3]
            )
            if same_last and first_close:
                new_year = _birth_year_of(props)
                target_year = _birth_year_of(after.get(target) or {})
                if (
                    new_year and target_year
                    and abs(new_year - target_year) > 2
                ):
                    flag(
                        uuid_, "unverified", "namesake_risk",
                        f"Similar name to {node_labels.get(target)} "
                        f"but birth years differ ({new_year} vs "
                        f"{target_year}); confirm this is a distinct "
                        "person, not misattributed data.",
                    )
                elif tokens == t_tokens:
                    flag(
                        uuid_, "unverified", "same_name",
                        f"Same full name as {node_labels.get(target)}; "
                        "possible duplicate or wrong-person data.",
                    )
                break

    # Record documents that failed person verification stay leads.
    for uuid_ in delta["new_nodes"]:
        props = after.get(uuid_) or {}
        verification = props.get("identity_verification")
        if isinstance(verification, str):
            try:
                verification = json.loads(verification)
            except ValueError:
                verification = None
        if isinstance(verification, dict):
            status = str(verification.get("status") or "").lower()
            if status and status != "verified":
                checked += 1
                flag(
                    uuid_, "unverified", "unverified_record",
                    "Record did not pass person verification; "
                    "treat as leads only, not facts about the "
                    "target.",
                )

    return {
        "checked": checked,
        "corroborated": corroborated,
        "flags": flags,
    }


def extract_significance(
    job: Any,
    delta: Dict[str, Any],
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
    node_types: Dict[str, str],
    node_labels: Dict[str, str],
    new_edges: Sequence[Tuple[str, str, str]],
) -> List[Dict[str, Any]]:
    """Deterministic significance items from one delta.

    Each item: {kind, target_uuid, text, property_update?} —
    new identifiers, addresses, court events, photos, relatives,
    and employer facts the investigator should see recorded.
    """
    items: List[Dict[str, Any]] = []
    targets = [str(t) for t in (job.target_node_uuids or []) if t]
    enricher = str(job.enricher_name or "enricher")

    # Which person each new node attaches to (via new edges).
    attached: Dict[str, str] = {}
    for src, tgt, _label in new_edges:
        if src in targets:
            attached[tgt] = src
        elif tgt in targets:
            attached[src] = tgt
    default_target = targets[0] if targets else None

    def note_target(uuid_: str) -> Optional[str]:
        return attached.get(uuid_) or default_target

    for uuid_ in delta["new_nodes"]:
        node_type = node_types.get(uuid_, "").lower()
        label = node_labels.get(uuid_, uuid_)
        target = note_target(uuid_)
        if target is None:
            continue
        props = after.get(uuid_) or {}
        if node_type == "phone":
            verdict = str(
                props.get("temporal_verdict") or props.get("relevance") or ""
            ).strip()
            text = f"New phone {label} found via {enricher}."
            if verdict:
                text += f" Temporal note: {verdict[:160]}"
            items.append({
                "kind": "new_phone", "target_uuid": target,
                "text": text,
                "property_append": {"field": "phones", "value": label},
            })
        elif node_type == "email":
            items.append({
                "kind": "new_email", "target_uuid": target,
                "text": f"New email {label} found via {enricher}.",
                "property_append": {"field": "emails", "value": label},
            })
        elif node_type in ("username", "socialaccount"):
            items.append({
                "kind": "new_username", "target_uuid": target,
                "text": f"New account/username {label} found via {enricher}.",
            })
        elif node_type == "location":
            period = str(
                props.get("reported_period")
                or props.get("valid_from")
                or ""
            ).strip()
            text = f"New address {label} found via {enricher}."
            if period:
                text += f" Reported: {period[:80]}."
            items.append({
                "kind": "new_address", "target_uuid": target, "text": text,
            })
        elif node_type == "courtcase":
            items.append({
                "kind": "court_event", "target_uuid": target,
                "text": f"Court case {label} found via {enricher}.",
            })
        elif node_type == "image":
            items.append({
                "kind": "photo", "target_uuid": target,
                "text": f"Photo collected via {enricher}.",
            })
        elif node_type == "individual":
            kinship = next(
                (
                    lbl for src, tgt, lbl in new_edges
                    if uuid_ in (src, tgt) and lbl in _KINSHIP_EDGE_LABELS
                ),
                None,
            )
            if kinship:
                items.append({
                    "kind": "new_relative", "target_uuid": target,
                    "text": (
                        f"New relative {label} ({kinship}) "
                        f"surfaced via {enricher}."
                    ),
                })
        employer = str(props.get("employer") or "").strip()
        if employer and node_type == "individual" and uuid_ != target:
            items.append({
                "kind": "employer", "target_uuid": uuid_,
                "text": f"Employer {employer} recorded via {enricher}.",
            })

    # Employer facts landing directly on a target.
    for target in targets:
        old = before.get(target) or {}
        new = after.get(target) or {}
        employer = str(new.get("employer") or "").strip()
        if employer and employer != str(old.get("employer") or "").strip():
            items.append({
                "kind": "employer", "target_uuid": target,
                "text": f"Employer {employer} recorded via {enricher}.",
                "property_update": {
                    "field": "employer", "value": employer,
                    "evidence": f"{enricher} run",
                },
            })
    return items[:25]


def _apply_review_writes(
    session: Session,
    job: Any,
    graph_service: Any,
    graph: Any,
    validation: Dict[str, Any],
    significance: List[Dict[str, Any]],
    llm_notes: List[Dict[str, Any]],
    llm_updates: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Write validation flags, notes, and property updates to nodes.

    Every write carries provenance (job id + enricher + time) in
    ``ai_notes`` / ``ai_property_updates`` props and is audit-
    logged by the caller. Seeded identity fields are never
    overwritten; property updates fill empty fields only.

    Returns:
        {"notes_written": int, "property_updates": [...],
         "flags_applied": int}
    """
    try:
        from .provenance_service import seeded_fields_for
    except Exception:  # noqa: BLE001 - fall back to identity-field guard
        def seeded_fields_for(props: Dict[str, Any]) -> set:  # type: ignore[misc]
            """Fallback: protect identity fields on seeded nodes."""
            if props.get("seed_anchors") or props.get("seeded_fields"):
                return {
                    "full_name", "first_name", "last_name",
                    "middle_name", "birth_date", "birth_year",
                }
            return set()

    node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
    notes_written = 0
    applied_updates: List[Dict[str, Any]] = []
    flags_applied = 0
    now = _now_iso()
    today = now[:10]

    def load_props(node: Any) -> Dict[str, Any]:
        return node_props_dict(node)

    def write_node(node: Any, props: Dict[str, Any], note_text: Optional[str]) -> None:
        updates: Dict[str, Any] = {"nodeProperties": props}
        if note_text:
            metadata = {}
            current_meta = getattr(node, "nodeMetadata", None)
            if current_meta is not None:
                metadata = (
                    current_meta.model_dump(mode="json")
                    if hasattr(current_meta, "model_dump")
                    else dict(current_meta)
                )
            existing = str(metadata.get("notes") or "").rstrip()
            line = f"[AI review {today}] {note_text}"
            metadata["notes"] = f"{existing}\n{line}".strip() if existing else line
            updates["nodeMetadata"] = metadata
        graph_service.update_node(element_id=node.id, updates=updates)

    # Validation flags → attribution_status + ai_flags.
    for flag_item in validation.get("flags") or []:
        node = node_by_uuid.get(flag_item["node_uuid"])
        if node is None:
            continue
        props = load_props(node)
        props["attribution_status"] = flag_item["status"]
        flags = props.get("ai_flags")
        if isinstance(flags, str):
            try:
                flags = json.loads(flags)
            except ValueError:
                flags = []
        if not isinstance(flags, list):
            flags = []
        flags.append({
            "kind": flag_item["kind"], "detail": flag_item["detail"],
            "status": flag_item["status"], "job_id": str(job.id),
            "enricher": job.enricher_name, "at": now,
        })
        props["ai_flags"] = json.dumps(flags[-20:])
        write_node(node, props, None)
        flags_applied += 1

    # Significance + LLM notes → node notes with provenance.
    note_items: List[Dict[str, Any]] = [
        {"target_uuid": i["target_uuid"], "text": i["text"],
         "kind": i["kind"]}
        for i in significance
    ] + [
        {"target_uuid": n.get("target_uuid"), "text": n["text"],
         "kind": "llm_note"}
        for n in llm_notes if n.get("target_uuid")
    ]
    notes_by_target: Dict[str, List[Dict[str, Any]]] = {}
    for item in note_items:
        if item.get("target_uuid"):
            notes_by_target.setdefault(item["target_uuid"], []).append(item)
    for target_uuid, items in notes_by_target.items():
        node = node_by_uuid.get(target_uuid)
        if node is None:
            continue
        props = load_props(node)
        ai_notes = props.get("ai_notes")
        if isinstance(ai_notes, str):
            try:
                ai_notes = json.loads(ai_notes)
            except ValueError:
                ai_notes = []
        if not isinstance(ai_notes, list):
            ai_notes = []
        combined_text = " ".join(i["text"] for i in items)
        for item in items:
            ai_notes.append({
                "text": item["text"], "kind": item["kind"],
                "job_id": str(job.id), "enricher": job.enricher_name,
                "at": now,
            })
        props["ai_notes"] = json.dumps(ai_notes[-30:])
        write_node(node, props, combined_text)
        notes_written += len(items)

    # Property updates: deterministic appends/fills + LLM proposals.
    update_items: List[Dict[str, Any]] = []
    for item in significance:
        if item.get("property_append"):
            update_items.append({
                "target_uuid": item["target_uuid"],
                "append": item["property_append"],
                "evidence": item["text"],
            })
        if item.get("property_update"):
            update_items.append({
                "target_uuid": item["target_uuid"],
                **item["property_update"],
            })
    for update in llm_updates:
        if update.get("target_uuid"):
            update_items.append({
                "target_uuid": update["target_uuid"],
                "field": update["field"], "value": update["value"],
                "evidence": update["evidence"],
            })

    for update in update_items:
        node = node_by_uuid.get(update["target_uuid"])
        if node is None:
            continue
        props = load_props(node)
        seeded = seeded_fields_for(props)
        provenance = props.get("ai_property_updates")
        if isinstance(provenance, str):
            try:
                provenance = json.loads(provenance)
            except ValueError:
                provenance = []
        if not isinstance(provenance, list):
            provenance = []
        changed = False
        if update.get("append"):
            field_name = update["append"]["field"]
            value = update["append"]["value"]
            current = props.get(field_name)
            values = current if isinstance(current, list) else (
                [current] if current else []
            )
            if value not in values:
                values.append(value)
                props[field_name] = values
                changed = True
                provenance.append({
                    "field": field_name, "value": value,
                    "evidence": update.get("evidence") or "",
                    "job_id": str(job.id), "at": now,
                })
        else:
            field_name = update["field"]
            value = update["value"]
            if field_name in seeded:
                continue
            if str(props.get(field_name) or "").strip():
                continue  # fill-empty only; never overwrite
            props[field_name] = value
            changed = True
            provenance.append({
                "field": field_name, "value": value,
                "evidence": update.get("evidence") or "",
                "job_id": str(job.id), "at": now,
            })
        if changed:
            props["ai_property_updates"] = json.dumps(provenance[-30:])
            write_node(node, props, None)
            applied_updates.append({
                "target_uuid": update["target_uuid"],
                "field": update.get("field")
                or update["append"]["field"],
                "value": update.get("value")
                or update["append"]["value"],
            })

    return {
        "notes_written": notes_written,
        "property_updates": applied_updates,
        "flags_applied": flags_applied,
    }


def _sanitize_review(
    parsed: Optional[Dict[str, Any]],
    allowed_enrichers: set,
    node_labels: Dict[str, str],
) -> Dict[str, Any]:
    """Validate LLM review output against registry + graph labels."""
    inferences: List[Dict[str, Any]] = []
    next_tools: List[Dict[str, Any]] = []
    notes: List[Dict[str, Any]] = []
    property_updates: List[Dict[str, Any]] = []
    if not parsed:
        return {
            "inferences": inferences, "next_tools": next_tools,
            "notes": notes, "property_updates": property_updates,
        }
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
    for item in parsed.get("notes") or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("target") or "")
        text = str(item.get("text") or "").strip()
        if target not in label_set or not text:
            continue
        notes.append({
            "target": target,
            "target_uuid": next(
                (u for u, lbl in node_labels.items() if lbl == target), None
            ),
            "text": text[:500],
            "evidence": str(item.get("evidence") or "")[:400],
        })
    for item in parsed.get("property_updates") or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("target") or "")
        field_name = str(item.get("field") or "").strip().lower()
        value = str(item.get("value") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        # Server-side allowlist: the model may only propose
        # non-identity fields, and only with cited evidence.
        if target not in label_set or not value or not evidence:
            continue
        if field_name not in _AI_UPDATABLE_FIELDS:
            continue
        property_updates.append({
            "target": target,
            "target_uuid": next(
                (u for u, lbl in node_labels.items() if lbl == target), None
            ),
            "field": field_name,
            "value": value[:200],
            "evidence": evidence[:400],
        })
    return {
        "inferences": inferences[:10],
        "next_tools": next_tools[:10],
        "notes": notes[:10],
        "property_updates": property_updates[:10],
    }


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
    ledger: Optional[Dict[Tuple[str, str], Any]] = None,
    aliases: Optional[Dict[str, str]] = None,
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

        # No-rerun guard (Track H1): any executed pair is
        # settled forever, whatever its last status. The model
        # cannot re-suggest it — including after new inputs
        # appear or a prerequisite completes.
        if ledger:
            from .run_ledger import resolve_canonical

            entry = ledger.get((
                str(rec.get("enricher") or ""),
                resolve_canonical(target_uuid, aliases or {}),
            ))
            if entry is not None:
                dropped.append({
                    "enricher": rec.get("enricher"),
                    "target": label,
                    "target_uuid": target_uuid or None,
                    "reason": (
                        f"Already executed on {label} "
                        f"({str(entry.last_run_at or '')[:10]}, "
                        f"{entry.last_status or 'recorded'}); "
                        "executed pairs never re-run."
                        + (
                            " The failed job can be retried only "
                            "by the investigator."
                            if entry.retryable else ""
                        )
                    ),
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


class _ReconciliationSkipped(Exception):
    """Internal control flow: no person in delta, skip reconcile."""


def review_enrichment_delta(
    session: Session,
    job: Any,
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
    edges_before: Dict[str, Tuple[str, str, str]],
    edges_after: Dict[str, Tuple[str, str, str]],
) -> Optional[Dict[str, Any]]:
    """Review one job's graph delta and persist the findings.

    Runs deterministic merge checks on new people, validates the
    new data against the correct person, writes significance
    notes and allowlisted property updates on the nodes, asks the
    LLM for assumptions + next-tool recommendations, and records
    the structured review on the job outcome and in Activity.
    No Analysis document is created (Mat, 2026-12-07); Analyses
    are explicit-request only. Returns the review record, or
    None when the delta is empty.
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

    # Track I4: partial-data reconciliation + property sync.
    # Fuller values absorb lesser ones (a partial address
    # matching a known full becomes evidence, never a second
    # node), then affected people's props are recomputed from
    # the reconciled graph — before validation/facts, so the
    # review judges the graph as it now stands. Scoped to the
    # people this job touched (delta people + their identifier/
    # address neighbors). Fail-soft: a reconciliation failure
    # is recorded and never fails the enrichment job.
    reconciliation_summary: Dict[str, Any] = {
        "actions_applied": 0, "ambiguous_count": 0,
        "people_resynced": 0, "seed_conflicts": 0,
    }
    try:
        touched = set(delta["new_nodes"]) | set(delta["changed_nodes"].keys())
        uuid_by_element = {n.id: n.uuid for n in graph.nodes if n.uuid}
        # Person detection includes Individual-derived custom
        # types (custom_base_type), matching property_sync.
        person_uuid_set = set()
        for n in graph.nodes:
            if not n.uuid:
                continue
            if (n.nodeType or "").lower() == "individual":
                person_uuid_set.add(n.uuid)
                continue
            props = node_props_dict(n)
            if str(props.get("custom_base_type") or "").lower() == "individual":
                person_uuid_set.add(n.uuid)
        scoped_people: set = {u for u in touched if u in person_uuid_set}
        for edge in graph.edges:
            src_uuid = uuid_by_element.get(edge.source)
            tgt_uuid = uuid_by_element.get(edge.target)
            for mine, other in ((src_uuid, tgt_uuid), (tgt_uuid, src_uuid)):
                if mine in touched and other in person_uuid_set:
                    scoped_people.add(other)
        if not scoped_people:
            # No person touched: post-job reconciliation is
            # person-scoped by design; sketch-wide dedup is the
            # investigator's dedup_partials command, never a
            # side effect of an unrelated job.
            reconciliation_summary["skipped"] = "no person in job delta"
            raise _ReconciliationSkipped()
        from .partial_reconciliation import reconcile_sketch

        reconciliation = reconcile_sketch(
            graph_service,
            person_uuids=sorted(scoped_people),
            session=session,
            sketch_id=job.sketch_id,
            actor="post_enrichment_review",
        )
        sync_info = reconciliation.get("property_sync") or {}
        reconciliation_summary = {
            "actions_applied": reconciliation.get("actions_applied", 0),
            "actions_by_kind": _count_by_kind(reconciliation.get("applied") or []),
            "ambiguous_count": len(reconciliation.get("ambiguous") or []),
            "people_resynced": sync_info.get("people_changed", 0),
            "seed_conflicts": sync_info.get("seed_conflicts", 0),
            "warnings": (reconciliation.get("warnings") or [])[:10],
        }
        if reconciliation.get("actions_applied") or sync_info.get("people_changed"):
            # Reload so validation, significance, and LLM facts
            # see the reconciled graph, not the duplicates.
            graph = graph_service.get_sketch_graph()
            node_labels = {n.uuid: (n.nodeLabel or "") for n in graph.nodes if n.uuid}
            node_types = {n.uuid: (n.nodeType or "") for n in graph.nodes if n.uuid}
            element_by_uuid = {n.uuid: n.id for n in graph.nodes if n.uuid}
            after = {
                n.uuid: node_props_dict(n) for n in graph.nodes if n.uuid
            }
            uuid_by_element = {n.id: n.uuid for n in graph.nodes if n.uuid}
            edges_after = {
                e.id: (
                    uuid_by_element.get(e.source, e.source),
                    uuid_by_element.get(e.target, e.target),
                    e.label or "",
                )
                for e in graph.edges
            }
            delta = compute_delta(before, after, edges_before, edges_after)
            if not delta["new_nodes"] and not delta["changed_nodes"] \
                    and not delta["new_edges"]:
                # The job's whole delta was duplicate lesser
                # forms, now reconciled away. Still record the
                # reconciliation on the job outcome.
                create_enrichment_job_service(session).merge_outcome(
                    job.id, {"reconciliation": reconciliation_summary}
                )
                record_activity(
                    job.sketch_id,
                    ActivityKind.AI_REVIEW,
                    "ai_assistant",
                    f"Reconciliation after {job.enricher_name}",
                    detail=(
                        "The run's new data duplicated fuller values "
                        "already in the graph; lesser forms were "
                        "folded in as evidence and properties "
                        "resynced. No new facts remained to review."
                    ),
                    meta={"reconciliation": reconciliation_summary},
                    job_id=job.id,
                    status=ActivityStatus.DONE,
                )
                return {"reconciliation": reconciliation_summary}
    except _ReconciliationSkipped:
        pass
    except Exception as exc:  # noqa: BLE001 - never fail the job
        reconciliation_summary["error"] = str(exc)[:300]
        Logger.error(
            sketch_id,
            {"message": f"Partial reconciliation failed: {exc}"},
        )

    # Deterministic duplicate checks on new people.
    merge_checks: List[Dict[str, Any]] = []
    new_people = [
        u for u in delta["new_nodes"]
        if node_types.get(u, "").lower() == "individual"
    ]
    requester_email: Optional[str] = None
    requester_profile: Optional[Any] = None
    if getattr(job, "created_by", None):
        try:
            from ..models import Profile

            # Job-owner profile from the database (never request
            # input): its email is the legacy body field and the
            # subject of the X-Flowsint-Token JWT.
            requester_profile = session.get(Profile, job.created_by)
            if requester_profile is not None:
                requester_email = getattr(requester_profile, "email", None)
        except Exception:  # noqa: BLE001 - merge check still runs
            requester_email = None
            requester_profile = None
    for node_uuid in new_people[:MAX_MERGE_CHECKS]:
        try:
            result = _host_merge_check(
                sketch_id, element_by_uuid[node_uuid],
                requester_email=requester_email,
                requester_profile=requester_profile,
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

    # Mat's post-enrichment duties (2026-12-02), in order:
    # 1) validate the new data references the correct person,
    # 2) record what is significant (notes + property updates),
    # 3) derive next steps from gaps, filtered by the run ledger
    #    so a tool that already ran is never re-suggested.
    ledger, ledger_aliases = _ledger_for_sketch(session, sketch_id)
    from .run_ledger import executed_summary

    validation = validate_delta(
        job, delta, before, after, node_types, node_labels,
        delta["new_edges"],
    )
    significance = extract_significance(
        job, delta, before, after, node_types, node_labels,
        delta["new_edges"],
    )

    facts = {
        "enricher": job.enricher_name,
        "targets": list(job.target_labels or []),
        "primary_subjects": subjects,
        "ranked_next_targets": ranked_next_targets,
        "validation": {
            "checked": validation["checked"],
            "corroborated": validation["corroborated"],
            "flags": [
                {
                    "node": node_labels.get(f["node_uuid"], f["node_uuid"]),
                    "status": f["status"], "kind": f["kind"],
                    "detail": f["detail"],
                }
                for f in validation["flags"]
            ],
        },
        "significance": [
            {
                "kind": item["kind"],
                "target": node_labels.get(
                    item["target_uuid"], item["target_uuid"]
                ),
                "text": item["text"],
            }
            for item in significance
        ],
        # Executed pairs per node ("already ran — do not call");
        # already_run kept as a same-value alias for consumers.
        "executed_pairs": executed_summary(ledger, phasing_nodes),
        "already_run": executed_summary(ledger, phasing_nodes),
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
    review = _rerank_next_tools(
        review, phasing_nodes, phasing_edges,
        ledger=ledger, aliases=ledger_aliases,
    )

    # Apply validation flags, notes, and property updates.
    # Best-effort: a write failure is recorded, never fatal.
    writes: Dict[str, Any] = {
        "notes_written": 0, "property_updates": [], "flags_applied": 0,
    }
    try:
        writes = _apply_review_writes(
            session, job, graph_service, graph, validation,
            significance, review.get("notes") or [],
            review.get("property_updates") or [],
        )
    except Exception as exc:  # noqa: BLE001
        writes["error"] = str(exc)[:300]
        Logger.error(
            sketch_id, {"message": f"AI review writes failed: {exc}"}
        )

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
        "reconciliation": reconciliation_summary,
        "validation": {
            "checked": validation["checked"],
            "corroborated": validation["corroborated"],
            "flags": validation["flags"],
            "flags_applied": writes.get("flags_applied", 0),
        },
        "significance": significance,
        "notes_written": writes.get("notes_written", 0),
        "property_updates": writes.get("property_updates") or [],
        "inferences": review["inferences"],
        "next_tools": review["next_tools"],
        "dropped_next_tools": review.get("dropped_next_tools") or [],
        # Explicit markers for consumers written against the old
        # per-run Analysis: no document is created here. Analyses
        # are explicit-request only (Create Analysis command /
        # dossier builder); earlier per-run Analyses are untouched.
        "analysis_created": False,
        "analysis_id": None,
    }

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
            "reconciliation": reconciliation_summary,
            "validation_checked": validation["checked"],
            "validation_flags": len(validation["flags"]),
            "notes_written": writes.get("notes_written", 0),
            "property_updates": writes.get("property_updates") or [],
            "analysis_created": False,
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
            f"Validated {validation['checked']} fact(s) "
            f"({len(validation['flags'])} flagged), wrote "
            f"{writes.get('notes_written', 0)} note(s), updated "
            f"{len(writes.get('property_updates') or [])} "
            f"propertie(s), {len(review['inferences'])} "
            f"assumption(s), {len(review['next_tools'])} next "
            "step(s)"
            + (f", {flagged} possible duplicate(s) flagged" if flagged else "")
            + (
                f", reconciled {reconciliation_summary.get('actions_applied', 0)} "
                "partial/duplicate form(s) into fuller values and "
                f"resynced {reconciliation_summary.get('people_resynced', 0)} "
                "person propertie(s)"
                if reconciliation_summary.get("actions_applied")
                or reconciliation_summary.get("people_resynced")
                else ""
            )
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
            "validation": record["validation"],
            "notes_written": writes.get("notes_written", 0),
            "property_updates": writes.get("property_updates") or [],
            "analysis_created": False,
            "delta": record["delta"],
        },
        job_id=job.id,
        status=(
            ActivityStatus.FAILED if merge_check_errors else ActivityStatus.DONE
        ),
    )
    return record
