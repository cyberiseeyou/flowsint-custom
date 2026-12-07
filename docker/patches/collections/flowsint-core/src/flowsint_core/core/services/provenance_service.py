"""Provenance aggregation for the inspector (Details | Evidence | History).

The inspector answers three questions about one node or edge:

- **Details** — what is it now (type, role, grading, seed markers)?
- **Evidence** — where did each value come from (which enricher/job/
  source, when, with what verification)?
- **History** — what has happened to it (coverage summary: which
  enrichers ran, which sources were checked or left unchecked, and
  the chronological audit of enrichments, merges, role changes,
  exclusions, and AI reviews)?

Coverage summaries lead because intelligence hand-off research
(Block et al.) shows data-coverage provenance supports analyst
confidence better than raw interaction history; the full event list
is still included underneath.

All aggregation is pure functions over normalized dicts (the same
shapes ``lineage_service`` produces) so it is unit-testable without
Neo4j or Postgres; the service class only loads and permission-
checks.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ActivityKind
from ..models import (
    ActivityEvent,
    CandidateExclusion,
    ContradictionReview,
    EvidenceLink,
    EvidenceRecord,
    MergeCandidate,
    Observation,
    PrimarySubject,
    RelationshipClassification,
)
from ..repositories import (
    EnrichmentJobRepository,
    InvestigationRepository,
    ObservationRepository,
    PrimarySubjectRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService
from .exceptions import NotFoundError
from .lineage_service import (
    compute_lineage,
    enricher_source_tags,
    is_record_document,
    normalize_graph,
    normalize_job,
)

# Identity fields protected for investigator-seeded nodes (mirrors
# GraphService._SEED_IDENTITY_FIELDS); values in these fields on a
# seeded node are investigator-stated, not enricher-collected.
SEED_IDENTITY_FIELDS = (
    "full_name",
    "first_name",
    "middle_name",
    "last_name",
    "birth_date",
    "place_of_residence",
)

_SEED_SOURCES = {"investigator", "investigatorseed", "investigator_seed"}

_MAX_HISTORY_EVENTS = 120


def _iso(value: Any) -> Optional[str]:
    """Serialize a datetime (or pass through a string) as ISO text."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _parse_json_prop(value: Any) -> Any:
    """Parse a JSON-string node property; return the raw value on failure."""
    if isinstance(value, str) and value.strip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return value
    return value


def _value_key(value: Any) -> str:
    """Stable string key for comparing collected values."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip().lower()
    return json.dumps(value, default=str, sort_keys=True).lower()


def _node_summary(node: Dict[str, Any]) -> Dict[str, Any]:
    """Compact node reference for cross-links in the inspector."""
    return {
        "uuid": node.get("uuid"),
        "element_id": node.get("element_id"),
        "label": node.get("label"),
        "type": node.get("type"),
    }


def seeded_fields_for(props: Dict[str, Any]) -> Set[str]:
    """Property names whose values are investigator-seeded on this node.

    A field counts as seeded when the node carries investigator-seed
    provenance and the field is a protected identity field, an
    anchor-mapped field, or explicitly listed in ``seeded_fields``.
    """
    props = props or {}
    seeded: Set[str] = set()
    explicit = _parse_json_prop(props.get("seeded_fields"))
    if isinstance(explicit, list):
        seeded.update(str(f) for f in explicit if f)
    sources = {
        str(s).lower().replace(" ", "").replace("-", "_")
        for s in (props.get("sources") or [])
    }
    single = str(props.get("source") or "").lower()
    if single:
        sources.add(single)
    is_seeded = bool(sources & _SEED_SOURCES) or bool(props.get("seed_anchors"))
    if is_seeded:
        seeded.update(SEED_IDENTITY_FIELDS)
        anchors = _parse_json_prop(props.get("seed_anchors"))
        if isinstance(anchors, dict):
            if anchors.get("middle_name"):
                seeded.add("middle_name")
            if anchors.get("known_addresses"):
                seeded.update({"address", "addresses", "current_address"})
            if anchors.get("prior_cities"):
                seeded.update({"prior_cities", "cities"})
            if anchors.get("employment"):
                seeded.update({"employment", "employer"})
    return seeded


def build_property_provenance(
    props: Dict[str, Any],
    observations: List[Dict[str, Any]],
    jobs_by_id: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Per-property provenance: current value + every supporting observation.

    Args:
        props: The node's current property dict.
        observations: Normalized observation dicts for the node.
        jobs_by_id: Normalized jobs keyed by job id (for enricher names).

    Returns:
        One entry per observed or present property, sorted with
        conflicted properties first, then alphabetically. Each entry
        carries ``seeded`` (investigator-stated), ``conflict`` (more
        than one distinct collected value), and the observation list
        newest-first.
    """
    seeded = seeded_fields_for(props)
    by_property: Dict[str, List[Dict[str, Any]]] = {}
    for obs in observations:
        by_property.setdefault(str(obs.get("property_name") or ""), []).append(obs)

    entries: List[Dict[str, Any]] = []
    property_names = set(by_property) | {
        k for k in (props or {}) if k not in ("uuid", "sketch_id")
    }
    for name in property_names:
        if not name:
            continue
        obs_list = sorted(
            by_property.get(name, []),
            key=lambda o: str(o.get("collected_at") or ""),
            reverse=True,
        )
        distinct = {
            _value_key(o.get("value")) for o in obs_list if o.get("value") is not None
        }
        current = (props or {}).get(name)
        entries.append({
            "property": name,
            "current_value": current,
            "seeded": name in seeded,
            "conflict": len(distinct) > 1,
            "observation_count": len(obs_list),
            "sources": sorted({str(o.get("source") or "") for o in obs_list if o.get("source")}),
            "observations": [
                {
                    "value": o.get("value"),
                    "source": o.get("source"),
                    "classification": o.get("classification"),
                    "collected_at": o.get("collected_at"),
                    "source_reported_at": o.get("source_reported_at"),
                    "job_id": o.get("job_id"),
                    "enricher": (
                        (jobs_by_id.get(str(o.get("job_id"))) or {}).get("enricher")
                        if o.get("job_id") else None
                    ),
                    "evidence_id": o.get("evidence_id"),
                    "seeded": str(o.get("source") or "").lower() in _SEED_SOURCES,
                }
                for o in obs_list
            ],
        })
    entries.sort(key=lambda e: (not e["conflict"], e["property"]))
    return entries


def build_coverage(
    node_uuid: str,
    jobs: List[Dict[str, Any]],
    observations: List[Dict[str, Any]],
    history_events: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Coverage summary: what was run/checked for this entity, what was not.

    Jobs count as covering the node when they targeted it or their
    recorded delta created/changed it. Sources checked/unchecked
    come from job outcomes (top-level ``sources_checked`` /
    ``sources_unchecked``); a source checked by any covering job is
    never reported unchecked.
    """
    covering: List[Dict[str, Any]] = []
    for job in jobs:
        outcome = job.get("outcome") or {}
        delta = outcome.get("graph_delta") or {}
        changed = {str(u) for u in (delta.get("changed_node_ids") or [])}
        if (
            node_uuid in (job.get("targets") or [])
            or node_uuid in (job.get("created_node_ids") or [])
            or node_uuid in changed
        ):
            covering.append(job)

    enrichers = sorted({j.get("enricher") for j in covering if j.get("enricher")})
    checked: Set[str] = set()
    unchecked: Set[str] = set()
    for job in covering:
        outcome = job.get("outcome") or {}
        for src in outcome.get("sources_checked") or []:
            checked.add(str(src))
        for src in outcome.get("sources_unchecked") or []:
            unchecked.add(str(src))
    unchecked -= checked

    def _job_time(job: Dict[str, Any]) -> str:
        return str(job.get("completed_at") or job.get("started_at") or "")

    last_run = max((_job_time(j) for j in covering), default=None) or None
    review_times = [
        str(e.get("at") or "")
        for e in history_events
        if e.get("kind") in ("ai_review", "contradiction_review") and e.get("at")
    ]
    return {
        "enrichers_run": enrichers,
        "enrichers_run_count": len(enrichers),
        "runs": len(covering),
        "incomplete_runs": sum(
            1 for j in covering if str(j.get("status") or "") == "incomplete"
        ),
        "failed_runs": sum(
            1 for j in covering if str(j.get("status") or "") in ("failed", "error")
        ),
        "sources_checked": sorted(checked),
        "sources_checked_count": len(checked),
        "sources_unchecked": sorted(unchecked),
        "sources_unchecked_count": len(unchecked),
        "observations": len(observations),
        "last_run_at": last_run,
        "last_reviewed_at": max(review_times) if review_times else None,
        "covering_job_ids": [j.get("id") for j in covering],
    }


def build_history(
    node: Dict[str, Any],
    lineage_entry: Optional[Dict[str, Any]],
    jobs: List[Dict[str, Any]],
    observations: List[Dict[str, Any]],
    activity_events: List[Dict[str, Any]],
    exclusions: List[Dict[str, Any]],
    merge_candidates: List[Dict[str, Any]],
    contradiction_reviews: List[Dict[str, Any]],
    subject: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Chronological audit of everything that happened to one node.

    Returns events newest-first, capped at ``_MAX_HISTORY_EVENTS``.
    Every event carries ``kind``, ``at``, ``title``, and optional
    ``detail``/``job_id``/``actor`` so the UI can render and link it.
    """
    node_uuid = str(node.get("uuid") or "")
    events: List[Dict[str, Any]] = []

    created_at = _iso(node.get("collected_at"))
    if lineage_entry:
        via = lineage_entry.get("via_enricher")
        basis = lineage_entry.get("basis")
        if basis == "seed":
            title = "Seeded by investigator"
        elif via:
            title = f"Created by {via}"
        else:
            title = "Created"
        events.append({
            "kind": "created",
            "at": created_at,
            "title": title,
            "detail": f"Lineage basis: {basis}" if basis else None,
            "job_id": lineage_entry.get("via_job_id"),
            "actor": via or "investigator",
        })
    elif created_at:
        events.append({
            "kind": "created", "at": created_at, "title": "Created",
            "detail": None, "job_id": None, "actor": "system",
        })

    covering_ids: Set[str] = set()
    for job in jobs:
        outcome = job.get("outcome") or {}
        delta = outcome.get("graph_delta") or {}
        changed = {str(u) for u in (delta.get("changed_node_ids") or [])}
        created_here = node_uuid in (job.get("created_node_ids") or [])
        targeted = node_uuid in (job.get("targets") or [])
        if not (targeted or created_here or node_uuid in changed):
            continue
        covering_ids.add(str(job.get("id")))
        status = str(job.get("status") or "")
        relation = (
            "created this entity" if created_here
            else "updated this entity" if node_uuid in changed
            else "ran on this entity"
        )
        events.append({
            "kind": "enrichment",
            "at": _iso(job.get("completed_at") or job.get("started_at")),
            "title": f"{job.get('enricher') or 'Enricher'} {status or 'ran'} — {relation}",
            "detail": (outcome.get("summary") or outcome.get("message") or None),
            "job_id": job.get("id"),
            "actor": job.get("enricher"),
            "status": status,
        })

    # Observations grouped by job+source so one retrieval is one event.
    obs_groups: Dict[str, Dict[str, Any]] = {}
    for obs in observations:
        key = f"{obs.get('job_id') or ''}|{obs.get('source') or ''}|{str(obs.get('collected_at') or '')[:19]}"
        group = obs_groups.setdefault(key, {
            "kind": "observation",
            "at": obs.get("collected_at"),
            "source": obs.get("source"),
            "job_id": obs.get("job_id"),
            "count": 0,
            "properties": set(),
        })
        group["count"] += 1
        group["properties"].add(str(obs.get("property_name") or ""))
    for group in obs_groups.values():
        props_list = sorted(p for p in group["properties"] if p)
        events.append({
            "kind": "observation",
            "at": group["at"],
            "title": (
                f"{group['count']} value(s) recorded from "
                f"{group['source'] or 'unknown source'}"
            ),
            "detail": ", ".join(props_list[:8]) or None,
            "job_id": group["job_id"],
            "actor": group["source"],
        })

    merged_from = _parse_json_prop((node.get("props") or {}).get("merged_from"))
    if isinstance(merged_from, list):
        for entry in merged_from:
            if isinstance(entry, dict):
                events.append({
                    "kind": "merge",
                    "at": entry.get("merged_at"),
                    "title": f"Merged in '{entry.get('label') or entry.get('uuid')}'",
                    "detail": f"Merge operation {entry.get('merge_operation_id') or ''}".strip(),
                    "job_id": None,
                    "actor": "investigator",
                })
    for cand in merge_candidates:
        events.append({
            "kind": "merge",
            "at": cand.get("decided_at") or cand.get("created_at"),
            "title": (
                f"Merge candidate {cand.get('status') or ''}: "
                f"{cand.get('node_a_label') or ''} / {cand.get('node_b_label') or ''}"
            ).strip(),
            "detail": cand.get("decision_source"),
            "job_id": None,
            "actor": cand.get("decision_source") or "system",
        })

    for excl in exclusions:
        events.append({
            "kind": "exclusion",
            "at": excl.get("created_at"),
            "title": (
                "Wrong-person exclusion recorded"
                if excl.get("status") == "active"
                else "Wrong-person exclusion revoked"
            ),
            "detail": excl.get("reason"),
            "job_id": None,
            "actor": "investigator",
        })

    if subject:
        events.append({
            "kind": "role",
            "at": subject.get("created_at"),
            "title": f"Designated {subject.get('role')}",
            "detail": (
                "Enrichment allowed" if subject.get("enrichment_allowed")
                else "Enrichment restricted"
            ),
            "job_id": None,
            "actor": "investigator",
        })

    for review in contradiction_reviews:
        events.append({
            "kind": "contradiction_review",
            "at": review.get("resolved_at") or review.get("created_at"),
            "title": f"Contradiction review: {review.get('kind') or 'identity'}",
            "detail": review.get("resolved_action"),
            "job_id": None,
            "actor": review.get("model") or "ai_assistant",
        })

    for event in activity_events:
        meta = event.get("meta") or {}
        job_id = str(event.get("job_id") or meta.get("job_id") or "")
        references_node = (
            str(meta.get("node_uuid") or "") == node_uuid
            or node_uuid in [str(u) for u in (meta.get("node_uuids") or [])]
        )
        if not (references_node or job_id in covering_ids):
            continue
        if event.get("kind") in ("job_queued", "job_running"):
            continue  # lifecycle noise; terminal job events suffice
        events.append({
            "kind": str(event.get("kind") or "info"),
            "at": event.get("created_at"),
            "title": event.get("title") or "Activity",
            "detail": event.get("detail"),
            "job_id": job_id or None,
            "actor": event.get("actor"),
        })

    events.sort(key=lambda e: str(e.get("at") or ""), reverse=True)
    return events[:_MAX_HISTORY_EVENTS]


def build_edge_provenance_entry(
    edge: Dict[str, Any],
    nodes_by_uuid: Dict[str, Dict[str, Any]],
    jobs: List[Dict[str, Any]],
    classification: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Provenance summary for one edge (creating job, grade, validity)."""
    edge_id = str(edge.get("id") or "")
    element_id = str(edge.get("element_id") or "")
    creating_job: Optional[Dict[str, Any]] = None
    basis = "unknown"
    for job in jobs:
        created = {str(e) for e in (job.get("created_edge_ids") or [])}
        if edge_id in created or element_id in created:
            creating_job = job
            basis = "recorded"
            break
    if creating_job is None and edge.get("source_tag"):
        for job in jobs:
            if edge["source_tag"] in enricher_source_tags(str(job.get("enricher") or "")):
                creating_job = job
                basis = "reconstructed"
                break
    source_node = nodes_by_uuid.get(str(edge.get("source") or ""), {})
    target_node = nodes_by_uuid.get(str(edge.get("target") or ""), {})
    grade = None
    if classification and (
        classification.get("confidence_source")
        or classification.get("confidence_credibility")
    ):
        grade = (
            f"{classification.get('confidence_source') or '?'}"
            f"{classification.get('confidence_credibility') or '?'}"
        )
    return {
        "edge_id": edge_id,
        "element_id": element_id,
        "label": edge.get("label"),
        "source": _node_summary(source_node) if source_node else {"uuid": edge.get("source")},
        "target": _node_summary(target_node) if target_node else {"uuid": edge.get("target")},
        "source_tag": edge.get("source_tag") or None,
        "collected_at": _iso(edge.get("collected_at")),
        "properties": edge.get("props") or {},
        "created_by": (
            {
                "enricher": creating_job.get("enricher"),
                "job_id": creating_job.get("id"),
                "basis": basis,
                "at": _iso(creating_job.get("completed_at") or creating_job.get("started_at")),
            }
            if creating_job else None
        ),
        "classification": classification,
        "grade": grade,
    }


def build_node_provenance(
    node: Dict[str, Any],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    lineage: Dict[str, Any],
    jobs: List[Dict[str, Any]],
    observations: List[Dict[str, Any]],
    classifications_by_edge_uuid: Dict[str, Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    activity_events: List[Dict[str, Any]],
    exclusions: List[Dict[str, Any]],
    merge_candidates: List[Dict[str, Any]],
    contradiction_reviews: List[Dict[str, Any]],
    subject: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Assemble the full node provenance payload for the inspector."""
    node_uuid = str(node.get("uuid") or "")
    props = node.get("props") or {}
    nodes_by_uuid = {str(n.get("uuid")): n for n in nodes}
    jobs_by_id = {str(j.get("id")): j for j in jobs}
    lineage_entry = (lineage.get("nodes") or {}).get(node_uuid)

    parent = None
    if lineage_entry and lineage_entry.get("parent_uuid"):
        parent_node = nodes_by_uuid.get(str(lineage_entry["parent_uuid"]))
        if parent_node:
            parent = _node_summary(parent_node)
    creating_job = None
    if lineage_entry and lineage_entry.get("via_job_id"):
        creating_job = jobs_by_id.get(str(lineage_entry["via_job_id"]))

    incident = [
        e for e in edges
        if str(e.get("source")) == node_uuid or str(e.get("target")) == node_uuid
    ]
    edge_entries = [
        build_edge_provenance_entry(
            e, nodes_by_uuid, jobs,
            classifications_by_edge_uuid.get(str(e.get("id") or "")),
        )
        for e in incident
    ]

    history = build_history(
        node, lineage_entry, jobs, observations, activity_events,
        exclusions, merge_candidates, contradiction_reviews, subject,
    )
    coverage = build_coverage(node_uuid, jobs, observations, history)

    seed_conflicts = _parse_json_prop(props.get("seed_conflicts"))
    identity_verification = _parse_json_prop(props.get("identity_verification"))
    partials = {
        "partial_phones": _parse_json_prop(props.get("partial_phones")) or [],
        "partial_emails": _parse_json_prop(props.get("partial_emails")) or [],
        "completed_partials": _parse_json_prop(props.get("completed_partials")) or [],
    }
    grades = [
        {"edge_id": e["edge_id"], "label": e["label"], "grade": e["grade"]}
        for e in edge_entries if e.get("grade")
    ]

    return {
        "node": {
            **_node_summary(node),
            "collected_at": _iso(node.get("collected_at")),
            "investigation_role": (
                (subject or {}).get("role")
                or props.get("investigation_role")
            ),
            "enrichment_allowed": (
                (subject or {}).get("enrichment_allowed")
                if subject else props.get("enrichment_allowed")
            ),
            "is_record_document": is_record_document(node),
            "seeded_fields": sorted(seeded_fields_for(props)),
            "seed_anchors": _parse_json_prop(props.get("seed_anchors")),
            "sources": sorted(node.get("sources") or []),
        },
        "created_by": {
            "enricher": (lineage_entry or {}).get("via_enricher"),
            "job_id": (lineage_entry or {}).get("via_job_id"),
            "basis": (lineage_entry or {}).get("basis"),
            "depth": (lineage_entry or {}).get("depth"),
            "at": _iso(node.get("collected_at")),
            "parent": parent,
            "job_status": (creating_job or {}).get("status"),
        },
        "properties": build_property_provenance(props, observations, jobs_by_id),
        "edges": edge_entries,
        "grading": {"edge_grades": grades},
        "identity_verification": identity_verification,
        "seed_conflicts": seed_conflicts if isinstance(seed_conflicts, list) else [],
        "partials": partials,
        "evidence": evidence,
        "coverage": coverage,
        "history": history,
    }


def _normalize_observation(row: Observation) -> Dict[str, Any]:
    """Normalize an Observation row into the builder's dict shape."""
    value: Any = row.value_json if row.value_json is not None else row.value_text
    return {
        "property_name": row.property_name,
        "value": value,
        "source": row.source,
        "classification": str(
            getattr(row.classification, "value", row.classification) or ""
        ),
        "collected_at": _iso(row.collected_at),
        "source_reported_at": _iso(row.source_reported_at),
        "job_id": str(row.enrichment_job_id) if row.enrichment_job_id else None,
        "evidence_id": str(row.evidence_id) if row.evidence_id else None,
    }


def _normalize_classification(row: RelationshipClassification) -> Dict[str, Any]:
    """Normalize a RelationshipClassification row for the inspector."""
    return {
        "label": row.label,
        "classification": str(
            getattr(row.classification, "value", row.classification) or ""
        ),
        "custom_type": row.custom_type,
        "verification_status": str(
            getattr(row.verification_status, "value", row.verification_status) or ""
        ),
        "confidence_source": row.confidence_source,
        "confidence_credibility": row.confidence_credibility,
        "valid_from": _iso(row.valid_from),
        "valid_until": _iso(row.valid_until),
        "notes": row.notes,
        "classified_by": str(row.classified_by) if row.classified_by else None,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


class ProvenanceService(SketchScopedService):
    """Read-only provenance aggregation for nodes and edges."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        job_repo: EnrichmentJobRepository,
        observation_repo: ObservationRepository,
        subject_repo: PrimarySubjectRepository,
        graph_service_factory=None,
        **kwargs,
    ):
        super().__init__(
            db, sketch_repo, investigation_repo,
            graph_service_factory=graph_service_factory, **kwargs,
        )
        self._job_repo = job_repo
        self._observation_repo = observation_repo
        self._subject_repo = subject_repo

    def _load_graph_and_jobs(self, sketch_id: UUID, user_id: UUID):
        """Permission-check and load normalized graph + jobs + lineage."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        graph = self._get_graph(sketch_id)
        nodes, edges = normalize_graph(graph)
        jobs = [
            normalize_job(job)
            for job in self._job_repo.get_by_sketch(sketch_id, limit=10000)
        ]
        primary_uuids = {
            str(subject.node_uuid)
            for subject in self._subject_repo.get_by_sketch(sketch_id)
            if str(getattr(subject.role, "value", subject.role)) == "primary_subject"
        }
        lineage = compute_lineage(nodes, edges, jobs, primary_uuids)
        return nodes, edges, jobs, lineage

    def _classifications(self, sketch_id: UUID) -> Dict[str, Dict[str, Any]]:
        """Relationship classifications keyed by relationship uuid."""
        rows = (
            self._db.query(RelationshipClassification)
            .filter(RelationshipClassification.sketch_id == sketch_id)
            .all()
        )
        return {
            str(row.relationship_uuid): _normalize_classification(row)
            for row in rows
        }

    def _evidence_for(self, sketch_id: UUID, target_uuid: str) -> List[Dict[str, Any]]:
        """Evidence records linked to one node/edge uuid.

        Automatic run evidence (Track I3) carries its outcome,
        source URLs, payload reference, and the link type that
        ties it to this target (created_by_run / updated_by_run /
        retrieval_target) so the Details panel can show how the
        run relates to the node.
        """
        rows = (
            self._db.query(EvidenceRecord, EvidenceLink.link_type)
            .join(EvidenceLink, EvidenceLink.evidence_id == EvidenceRecord.id)
            .filter(
                EvidenceLink.target_uuid == target_uuid,
                (EvidenceRecord.sketch_id == sketch_id)
                | (EvidenceRecord.sketch_id.is_(None)),
            )
            .all()
        )
        return [
            {
                "id": str(row.id),
                "title": row.title,
                "source_type": row.source_type,
                "source_url": row.source_url,
                "source_urls": list(getattr(row, "source_urls", None) or []),
                "payload_ref": getattr(row, "payload_ref", None),
                "outcome": getattr(row, "outcome", None),
                "description": row.description,
                "collected_at": _iso(row.collected_at),
                "enrichment_job_id": (
                    str(row.enrichment_job_id) if row.enrichment_job_id else None
                ),
                "link_type": link_type,
            }
            for row, link_type in rows
        ]

    def get_node_provenance(
        self, sketch_id: UUID, user_id: UUID, node_id: str
    ) -> Dict[str, Any]:
        """Full provenance payload for one node (uuid or element id)."""
        nodes, edges, jobs, lineage = self._load_graph_and_jobs(sketch_id, user_id)
        node = next(
            (
                n for n in nodes
                if str(n.get("uuid")) == str(node_id)
                or str(n.get("element_id")) == str(node_id)
            ),
            None,
        )
        if node is None:
            raise NotFoundError("Node not found in sketch")
        node_uuid = str(node.get("uuid") or "")

        observations = [
            _normalize_observation(row)
            for row in self._observation_repo.get_by_node(sketch_id, node_uuid)
        ]
        activity_rows = (
            self._db.query(ActivityEvent)
            .filter(ActivityEvent.sketch_id == sketch_id)
            .order_by(ActivityEvent.created_at.desc())
            .limit(500)
            .all()
        )
        activity_events = [
            {
                "kind": str(getattr(r.kind, "value", r.kind) or ""),
                "actor": r.actor,
                "title": r.title,
                "detail": r.detail,
                "meta": r.meta or {},
                "job_id": str(r.job_id) if r.job_id else None,
                "created_at": _iso(r.created_at),
            }
            for r in activity_rows
        ]
        exclusions = [
            {
                "status": r.status,
                "reason": r.reason,
                "created_at": _iso(r.created_at),
            }
            for r in self._db.query(CandidateExclusion)
            .filter(
                CandidateExclusion.sketch_id == sketch_id,
                CandidateExclusion.node_uuid == node_uuid,
            )
            .all()
        ]
        merge_candidates = [
            {
                "status": str(getattr(r.status, "value", r.status) or ""),
                "node_a_label": r.node_a_label,
                "node_b_label": r.node_b_label,
                "decision_source": r.decision_source,
                "created_at": _iso(r.created_at),
                "decided_at": _iso(getattr(r, "decided_at", None)),
            }
            for r in self._db.query(MergeCandidate)
            .filter(
                MergeCandidate.sketch_id == sketch_id,
                (MergeCandidate.node_a_uuid == node_uuid)
                | (MergeCandidate.node_b_uuid == node_uuid),
            )
            .all()
        ]
        reviews = [
            {
                "kind": r.kind,
                "model": r.model,
                "resolved_action": r.resolved_action,
                "created_at": _iso(r.created_at),
                "resolved_at": _iso(getattr(r, "resolved_at", None)),
            }
            for r in self._db.query(ContradictionReview)
            .filter(
                ContradictionReview.sketch_id == sketch_id,
                ContradictionReview.contradiction_key.contains(node_uuid),
            )
            .all()
        ] if node_uuid else []
        subject_row = (
            self._db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == node_uuid,
            )
            .first()
        )
        subject = (
            {
                "role": str(getattr(subject_row.role, "value", subject_row.role)),
                "enrichment_allowed": bool(subject_row.enrichment_allowed),
                "created_at": _iso(getattr(subject_row, "created_at", None)),
            }
            if subject_row else None
        )

        payload = build_node_provenance(
            node, nodes, edges, lineage, jobs, observations,
            self._classifications(sketch_id),
            self._evidence_for(sketch_id, node_uuid),
            activity_events, exclusions, merge_candidates, reviews, subject,
        )
        payload["sketch_id"] = str(sketch_id)
        return payload

    def get_edge_provenance(
        self, sketch_id: UUID, user_id: UUID, edge_id: str
    ) -> Dict[str, Any]:
        """Full provenance payload for one edge (uuid or element id)."""
        nodes, edges, jobs, _lineage = self._load_graph_and_jobs(sketch_id, user_id)
        edge = next(
            (
                e for e in edges
                if str(e.get("id")) == str(edge_id)
                or str(e.get("element_id")) == str(edge_id)
            ),
            None,
        )
        if edge is None:
            raise NotFoundError("Edge not found in sketch")
        nodes_by_uuid = {str(n.get("uuid")): n for n in nodes}
        classifications = self._classifications(sketch_id)
        classification = classifications.get(str(edge.get("id") or ""))
        entry = build_edge_provenance_entry(edge, nodes_by_uuid, jobs, classification)

        history: List[Dict[str, Any]] = []
        if entry.get("created_by"):
            history.append({
                "kind": "created",
                "at": entry["created_by"].get("at") or entry.get("collected_at"),
                "title": f"Created by {entry['created_by'].get('enricher')}",
                "detail": f"Basis: {entry['created_by'].get('basis')}",
                "job_id": entry["created_by"].get("job_id"),
                "actor": entry["created_by"].get("enricher"),
            })
        elif entry.get("collected_at"):
            history.append({
                "kind": "created",
                "at": entry["collected_at"],
                "title": "Created",
                "detail": f"Source: {entry.get('source_tag') or 'investigator'}",
                "job_id": None,
                "actor": entry.get("source_tag") or "investigator",
            })
        if classification:
            history.append({
                "kind": "classification",
                "at": classification.get("updated_at") or classification.get("created_at"),
                "title": (
                    f"Classified as {classification.get('classification')}"
                    + (f" (grade {entry['grade']})" if entry.get("grade") else "")
                ),
                "detail": classification.get("notes"),
                "job_id": None,
                "actor": "investigator",
            })
        history.sort(key=lambda e: str(e.get("at") or ""), reverse=True)

        return {
            "sketch_id": str(sketch_id),
            "edge": entry,
            "evidence": self._evidence_for(sketch_id, str(edge.get("id") or "")),
            "history": history,
            "coverage": {
                "classified": classification is not None,
                "grade": entry.get("grade"),
                "verification_status": (classification or {}).get("verification_status"),
                "valid_from": (classification or {}).get("valid_from"),
                "valid_until": (classification or {}).get("valid_until"),
            },
        }


def create_provenance_service(db: Session) -> ProvenanceService:
    """Factory mirroring the other sketch-scoped services."""
    return ProvenanceService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        EnrichmentJobRepository(db),
        ObservationRepository(db),
        PrimarySubjectRepository(db),
    )
