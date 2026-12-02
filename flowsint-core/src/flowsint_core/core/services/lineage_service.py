"""Derivation lineage for sketch graphs.

Lineage answers "which node produced this node, and through which
enricher run?" for every node in a sketch. It powers the top-down
flow layout (primary subject at the top, derived nodes layered
below) and the enricher tree view (enricher -> run/target ->
created nodes).

Parent assignment runs in priority order:

1. **Recorded** — jobs finalized after delta recording shipped
   carry ``outcome.graph_delta.created_node_ids``; those ids are
   attributed to the job, with the parent resolved inside the
   job's created subgraph (a created node linked to another
   created node hangs below it; otherwise below the run target).
2. **Reconstructed** — historical jobs: a node belongs to a job
   when its provenance sources include the enricher's source tag
   (or an incident edge carries that tag), its ``collected_at``
   falls inside the job window, and it is reachable from a run
   target through same-job nodes. A second tier allows
   time-window + adjacency attribution when no source-tag match
   exists for the node.
3. **BFS fallback** — breadth-first from the primary subject(s)
   and investigator-seeded roots over graph edges ordered by
   ``collected_at``; the discoverer becomes the parent.

Nodes unreachable from any root are orphans: parentless, placed
in a final bottom layer by the flow layout.
"""
from __future__ import annotations

import re
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..graph.types import GraphData, node_props_dict
from ..repositories import (
    EnrichmentJobRepository,
    InvestigationRepository,
    PrimarySubjectRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService

# Grace added after a job's completion when matching node
# collected_at timestamps to the job window (graph writes and
# job bookkeeping are not perfectly simultaneous).
WINDOW_GRACE = timedelta(minutes=15)
WINDOW_SKEW = timedelta(seconds=30)

# Enricher-name suffix -> normalized provenance source tags.
# Tags are compared with [-_] removed, so "indiana_mycase" and
# "indiana-mycase" both normalize to "indianamycase".
_SOURCE_TAG_ALIASES: Dict[str, Set[str]] = {
    "tps": {"truepeoplesearch"},
    "mycase": {"indianamycase"},
    "imll": {"indianamarriagelicenses"},
    "ftn": {"familytreenow"},
    "photos": {"photocollector", "photos"},
    "fps": {"fastpeoplesearch"},
    "fastpeoplesearch": {"fastpeoplesearch"},
    "judyrecords": {"judyrecords"},
    "findagrave": {"findagrave"},
    "legacy": {"legacy"},
    "emailpermutations": {"emailpermutations"},
    "githubemails": {"githubemails", "github"},
    "behindtheemail": {"behindtheemail"},
}

_RECORD_DOC_MARKERS = ("record", "leads", "search", "review", "coverage")


def _parse_dt(value: Any) -> Optional[datetime]:
    """Parse an ISO timestamp / datetime into an aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    """Serialize a datetime as ISO-8601 (or None)."""
    return value.isoformat() if value else None


def _normalize_tag(value: Any) -> str:
    """Normalize a provenance tag for comparison (lowercase, no -/_)."""
    return re.sub(r"[-_\s]+", "", str(value or "").lower())


def _node_sources(props: Dict[str, Any]) -> Set[str]:
    """Normalized provenance source tags from node properties."""
    tags: Set[str] = set()
    raw_source = props.get("source")
    if isinstance(raw_source, str) and raw_source:
        tags.add(_normalize_tag(raw_source))
    for entry in props.get("sources") or []:
        if isinstance(entry, str) and entry:
            tags.add(_normalize_tag(entry))
    return tags


def enricher_source_tags(enricher_name: str) -> Set[str]:
    """Provenance source tags an enricher's output nodes carry.

    Derived from the enricher name suffix (``individual_to_tps``
    -> ``tps``) plus known aliases (``tps`` ->
    ``truepeoplesearch``). Compared in normalized form.
    """
    name = str(enricher_name or "")
    suffix = name.rsplit("_to_", 1)[-1] if "_to_" in name else name
    normalized = _normalize_tag(suffix)
    tags = {normalized, _normalize_tag(name)}
    tags |= _SOURCE_TAG_ALIASES.get(normalized, set())
    return {t for t in tags if t}


def is_record_document(node: Dict[str, Any]) -> bool:
    """True for enricher record/leads documents (bookkeeping nodes).

    Record documents are provenance artifacts an enricher writes
    about its own run (search records, candidate leads, coverage
    notes), not investigation entities. The enricher tree counts
    them separately from created entities.
    """
    if str(node.get("type") or "").lower() != "document":
        return False
    props = node.get("props") or {}
    doc_type = str(props.get("doc_type") or "").lower()
    if doc_type == "evidence_capture":
        return False
    label = str(node.get("label") or "").lower()
    return any(m in doc_type for m in _RECORD_DOC_MARKERS) or any(
        m in label for m in ("record:", "leads", "search:")
    )


def normalize_graph(graph: GraphData) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Normalize GraphData into plain node/edge dicts keyed by uuid.

    Nodes without a durable uuid are keyed by element id so they
    still participate in lineage (uuid-less nodes cannot be job
    targets, but BFS can still place them).
    """
    nodes: List[Dict[str, Any]] = []
    uuid_by_element: Dict[str, str] = {}
    for node in graph.nodes:
        key = node.uuid or node.id
        if not key:
            continue
        uuid_by_element[node.id] = key
        props = node_props_dict(node)
        nodes.append({
            "uuid": key,
            "element_id": node.id,
            "label": node.nodeLabel or key,
            "type": node.nodeType or "",
            "props": props,
            "sources": _node_sources(props),
            "collected_at": _parse_dt(props.get("collected_at")),
        })
    edges: List[Dict[str, Any]] = []
    for edge in graph.edges:
        source = uuid_by_element.get(edge.source)
        target = uuid_by_element.get(edge.target)
        if not source or not target:
            continue
        props = dict(edge.properties or {})
        edges.append({
            "id": edge.uuid or edge.id,
            "element_id": edge.id,
            "source": source,
            "target": target,
            "label": edge.label or "",
            "props": props,
            "source_tag": _normalize_tag(props.get("source")),
            "collected_at": _parse_dt(props.get("collected_at")),
        })
    return nodes, edges


def normalize_job(job: Any) -> Dict[str, Any]:
    """Normalize an EnrichmentJob row into a plain dict."""
    outcome = dict(getattr(job, "outcome", None) or {})
    delta = outcome.get("graph_delta") or {}
    created_node_ids = [
        str(u) for u in (delta.get("created_node_ids") or []) if u
    ]
    created_edge_ids = [
        str(e) for e in (delta.get("created_edge_ids") or []) if e
    ]
    started = _parse_dt(getattr(job, "started_at", None)) or _parse_dt(
        getattr(job, "created_at", None)
    )
    completed = _parse_dt(getattr(job, "completed_at", None))
    status = str(getattr(getattr(job, "status", None), "value", getattr(job, "status", "")) or "")
    return {
        "id": str(job.id),
        "enricher": str(getattr(job, "enricher_name", "") or ""),
        "targets": [str(u) for u in (getattr(job, "target_node_uuids", None) or []) if u],
        "target_labels": list(getattr(job, "target_labels", None) or []),
        "status": status,
        "started_at": started,
        "completed_at": completed,
        "created_at": _parse_dt(getattr(job, "created_at", None)),
        "nodes_before": getattr(job, "nodes_before", None),
        "nodes_after": getattr(job, "nodes_after", None),
        "outcome": outcome,
        "recorded": "graph_delta" in outcome,
        "created_node_ids": created_node_ids,
        "created_edge_ids": created_edge_ids,
    }


def _job_window(job: Dict[str, Any]) -> Tuple[Optional[datetime], Optional[datetime]]:
    """(start, end) matching window for a job, with grace/skew."""
    start = job.get("started_at") or job.get("created_at")
    end = job.get("completed_at")
    if start is None:
        return None, None
    if end is None:
        end = start + timedelta(hours=2)
    return start - WINDOW_SKEW, end + WINDOW_GRACE


def _in_window(moment: Optional[datetime], window: Tuple[Optional[datetime], Optional[datetime]]) -> bool:
    start, end = window
    if moment is None or start is None or end is None:
        return False
    return start <= moment <= end


def _is_seed_root(node: Dict[str, Any], primary_uuids: Set[str]) -> bool:
    """True when a node is a lineage root (primary or investigator seed)."""
    if node["uuid"] in primary_uuids:
        return True
    props = node.get("props") or {}
    if str(props.get("investigation_role") or "") == "primary_subject":
        return True
    if props.get("seed_anchors"):
        return True
    return "investigatorseed" in (node.get("sources") or set())


def _bfs_assign_with_distance(
    roots: List[str],
    candidates: Set[str],
    adjacency: Dict[str, List[str]],
    node_by_uuid: Dict[str, Dict[str, Any]],
) -> Dict[str, Tuple[str, int]]:
    """BFS from roots through candidates; returns child -> (parent, distance)."""
    result: Dict[str, Tuple[str, int]] = {}
    visited: Set[str] = set(roots)
    queue: deque[Tuple[str, int]] = deque((r, 0) for r in roots)

    def sort_key(uuid_value: str) -> Tuple[float, str, str]:
        node = node_by_uuid.get(uuid_value) or {}
        collected = node.get("collected_at")
        stamp = collected.timestamp() if collected else float("inf")
        return (stamp, str(node.get("label") or ""), uuid_value)

    while queue:
        current, distance = queue.popleft()
        for neighbor in sorted(adjacency.get(current, []), key=sort_key):
            if neighbor in visited or neighbor not in candidates:
                continue
            visited.add(neighbor)
            result[neighbor] = (current, distance + 1)
            queue.append((neighbor, distance + 1))
    return result


def _bfs_assign(
    roots: List[str],
    candidates: Set[str],
    adjacency: Dict[str, List[str]],
    node_by_uuid: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    """BFS from roots through candidates; returns child -> parent.

    Neighbors are visited in collected_at order so the earliest
    placed neighbor becomes the parent (deterministic).
    """
    return {
        child: parent
        for child, (parent, _dist) in _bfs_assign_with_distance(
            roots, candidates, adjacency, node_by_uuid
        ).items()
    }


def _reparent_under_records(
    parents: Dict[str, Tuple[str, int]],
    targets: List[str],
    job: Dict[str, Any],
    edges: List[Dict[str, Any]],
    node_by_uuid: Dict[str, Dict[str, Any]],
) -> Dict[str, Tuple[str, int]]:
    """Hang record-discovered nodes below the record that named them.

    A spouse created by the marriage-license job is linked
    directly to the target (MARRIED_TO) but was discovered
    through the license record; a co-party named by a court case
    likewise belongs below the case. When a created node's
    parent is a run target but it also connects (through this
    job's edges) to a same-job record node (license/courtcase)
    via a record edge (HOLDS_LICENSE / INVOLVED_IN), the record
    becomes the parent.
    """
    record_types = {"license", "courtcase"}
    record_labels = {"HOLDS_LICENSE", "INVOLVED_IN"}
    recorded_ids = set(job.get("created_edge_ids") or [])
    tags = enricher_source_tags(job.get("enricher") or "")
    pair_labels: Dict[Tuple[str, str], Set[str]] = {}
    for edge in edges:
        if recorded_ids:
            if edge["id"] not in recorded_ids and edge.get("element_id") not in recorded_ids:
                continue
        elif edge.get("source_tag") not in tags:
            continue
        key = tuple(sorted((edge["source"], edge["target"])))
        pair_labels.setdefault(key, set()).add((edge.get("label") or "").upper())
    target_set = set(targets)
    created = set(parents)
    adjusted = dict(parents)
    for child, (parent, distance) in parents.items():
        if parent not in target_set:
            continue
        for other in created:
            if other == child:
                continue
            node = node_by_uuid.get(other) or {}
            if str(node.get("type") or "").lower() not in record_types:
                continue
            labels = pair_labels.get(tuple(sorted((child, other))), set())
            if labels & record_labels:
                adjusted[child] = (other, distance + 1)
                break
    return adjusted


def _job_adjacency(
    job: Dict[str, Any],
    edges: List[Dict[str, Any]],
    full_adjacency: Dict[str, List[str]],
) -> Dict[str, List[str]]:
    """Adjacency restricted to edges this job plausibly created.

    Recorded jobs use their recorded created_edge_ids; other jobs
    use edges carrying the enricher's provenance source tag. This
    keeps a node discovered through a case hanging below that
    case even when a different job later linked it directly to
    the target (e.g. a spouse found via a dissolution case, then
    linked MARRIED_TO by the marriage-license job). Falls back to
    full adjacency when the restriction yields no edges.
    """
    recorded_ids = set(job.get("created_edge_ids") or [])
    tags = enricher_source_tags(job.get("enricher") or "")
    adjacency: Dict[str, List[str]] = {}
    matched = False
    for edge in edges:
        if recorded_ids:
            if edge["id"] not in recorded_ids and edge.get("element_id") not in recorded_ids:
                continue
        elif edge.get("source_tag") not in tags:
            continue
        matched = True
        adjacency.setdefault(edge["source"], []).append(edge["target"])
        adjacency.setdefault(edge["target"], []).append(edge["source"])
    return adjacency if matched else full_adjacency


def compute_lineage(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    jobs: List[Dict[str, Any]],
    primary_uuids: Iterable[str] = (),
) -> Dict[str, Any]:
    """Compute parent/depth lineage for every node in a sketch.

    Args:
        nodes: Normalized node dicts (see ``normalize_graph``).
        edges: Normalized edge dicts.
        jobs: Normalized job dicts (see ``normalize_job``).
        primary_uuids: Durable uuids designated primary_subject.

    Returns:
        Dict with ``nodes`` (uuid -> lineage entry), ``roots``,
        ``orphans``, and ``stats``.
    """
    node_by_uuid = {n["uuid"]: n for n in nodes}
    primary_set = {str(u) for u in primary_uuids if u}
    adjacency: Dict[str, List[str]] = {n["uuid"]: [] for n in nodes}
    incident_edges: Dict[str, List[Dict[str, Any]]] = {n["uuid"]: [] for n in nodes}
    for edge in edges:
        if edge["source"] in adjacency and edge["target"] in adjacency:
            adjacency[edge["source"]].append(edge["target"])
            adjacency[edge["target"]].append(edge["source"])
            incident_edges[edge["source"]].append(edge)
            incident_edges[edge["target"]].append(edge)

    roots = [n["uuid"] for n in nodes if _is_seed_root(n, primary_set)]
    if not roots and nodes:
        earliest = min(
            nodes,
            key=lambda n: (
                n["collected_at"].timestamp() if n.get("collected_at") else float("inf"),
                str(n.get("label") or ""),
                n["uuid"],
            ),
        )
        roots = [earliest["uuid"]]
    root_set = set(roots)

    lineage: Dict[str, Dict[str, Any]] = {
        uuid_value: {
            "parent_uuid": None,
            "via_enricher": None,
            "via_job_id": None,
            "basis": "seed",
        }
        for uuid_value in roots
    }

    def assign(child: str, parent: str, job: Dict[str, Any], basis: str) -> None:
        if child in lineage or child == parent or child in root_set:
            return
        if parent not in node_by_uuid:
            return
        lineage[child] = {
            "parent_uuid": parent,
            "via_enricher": job.get("enricher") or None,
            "via_job_id": job.get("id"),
            "basis": basis,
        }

    ordered_jobs = sorted(
        jobs,
        key=lambda j: (
            (j.get("started_at") or j.get("created_at") or datetime.max.replace(tzinfo=timezone.utc)),
            j.get("id") or "",
        ),
    )

    # 1. Recorded deltas.
    for job in ordered_jobs:
        if not job.get("recorded"):
            continue
        created = [
            u for u in job.get("created_node_ids") or []
            if u in node_by_uuid and u not in root_set and u not in job.get("targets", [])
        ]
        if not created:
            continue
        targets = [t for t in job.get("targets", []) if t in node_by_uuid]
        found = _bfs_assign_with_distance(
            targets, set(created), _job_adjacency(job, edges, adjacency), node_by_uuid
        )
        found = _reparent_under_records(found, targets, job, edges, node_by_uuid)
        parents = {child: parent for child, (parent, _d) in found.items()}
        for child in created:
            parent = parents.get(child)
            if parent is None and targets:
                parent = targets[0]
            if parent is not None:
                assign(child, parent, job, "recorded")

    # 2. Reconstruction (tier 1: source tag; tier 2: time+adjacency).
    # Per tier, every eligible job proposes parents for its
    # candidate nodes; each node goes to the best proposal:
    # strict-window match (collected inside [start, completed])
    # beats grace-window match, then BFS distance, then earliest
    # job start. This keeps back-to-back runs of one enricher
    # from stealing each other's nodes through the grace window.
    for tier in (1, 2):
        proposals: Dict[str, List[Tuple[Tuple[int, int, float, str], str, Dict[str, Any]]]] = {}
        for job in ordered_jobs:
            if job.get("recorded"):
                continue
            targets = [t for t in job.get("targets", []) if t in node_by_uuid]
            if not targets:
                continue
            window = _job_window(job)
            tags = enricher_source_tags(job.get("enricher") or "")
            candidates: Set[str] = set()
            node_tag_match: Set[str] = set()
            for node in nodes:
                uuid_value = node["uuid"]
                if uuid_value in lineage or uuid_value in root_set:
                    continue
                if uuid_value in targets:
                    continue
                if not _in_window(node.get("collected_at"), window):
                    continue
                own_tag = bool((node.get("sources") or set()) & tags)
                tag_match = own_tag or any(
                    e.get("source_tag") in tags for e in incident_edges.get(uuid_value, [])
                )
                if tier == 1 and not tag_match:
                    continue
                if tier == 2:
                    if tag_match:
                        continue  # tier 1 already had its chance
                    before = job.get("nodes_before")
                    after = job.get("nodes_after")
                    if before is not None and after is not None and after <= before:
                        continue
                candidates.add(uuid_value)
                if own_tag:
                    node_tag_match.add(uuid_value)
            if not candidates:
                continue
            job_adjacency = (
                _job_adjacency(job, edges, adjacency) if tier == 1 else adjacency
            )
            found = _bfs_assign_with_distance(
                targets, candidates, job_adjacency, node_by_uuid
            )
            if tier == 1:
                found = _reparent_under_records(
                    found, targets, job, edges, node_by_uuid
                )
            job_start = job.get("started_at") or job.get("created_at")
            job_start_ts = job_start.timestamp() if job_start else float("inf")
            strict_end = job.get("completed_at")
            for child, (parent, distance) in found.items():
                collected = node_by_uuid[child].get("collected_at")
                strict = bool(
                    collected and job_start and strict_end
                    and job_start - WINDOW_SKEW <= collected <= strict_end + WINDOW_SKEW
                )
                # The node's own provenance tag outranks a match
                # that only comes from an incident edge (a later
                # job linking an existing node must not steal it
                # from the job that created it).
                score = (
                    0 if child in node_tag_match else 1,
                    0 if strict else 1,
                    distance,
                    job_start_ts,
                    job.get("id") or "",
                )
                proposals.setdefault(child, []).append((score, parent, job))
        for child, options in proposals.items():
            _score, parent, job = min(options, key=lambda o: o[0])
            assign(child, parent, job, "reconstructed")

    # 3. BFS fallback from roots over all edges.
    remaining = {n["uuid"] for n in nodes if n["uuid"] not in lineage}
    if remaining:
        parents = _bfs_assign(roots, remaining, adjacency, node_by_uuid)
        for child, parent in parents.items():
            lineage[child] = {
                "parent_uuid": parent,
                "via_enricher": None,
                "via_job_id": None,
                "basis": "bfs",
            }

    orphans = sorted(u for u in node_by_uuid if u not in lineage)
    for uuid_value in orphans:
        lineage[uuid_value] = {
            "parent_uuid": None,
            "via_enricher": None,
            "via_job_id": None,
            "basis": "bfs",
        }

    # Depths via parent chains (cycle-safe). Orphans form the
    # bottom layer; nodes derived from an orphan (e.g. created
    # by a job whose target is disconnected from the roots) hang
    # below it, so orphan-subtree depths build on the orphan base.
    depths: Dict[str, int] = {}

    def chain_depth(uuid_value: str, seen: Set[str]) -> int:
        if uuid_value in depths:
            return depths[uuid_value]
        if uuid_value in seen:
            return 0
        entry = lineage.get(uuid_value) or {}
        parent = entry.get("parent_uuid")
        if not parent or parent not in lineage:
            depths[uuid_value] = 0
            return 0
        seen.add(uuid_value)
        value = chain_depth(parent, seen) + 1
        depths[uuid_value] = value
        return value

    orphan_set = set(orphans)
    for uuid_value in list(lineage):
        if uuid_value not in orphan_set:
            chain_depth(uuid_value, set())
    # Nodes whose chain reaches an orphan got a placeholder depth
    # (orphan counted as 0); recompute them on the orphan base.
    def reaches_orphan(uuid_value: str) -> bool:
        seen: Set[str] = set()
        current: Optional[str] = uuid_value
        while current and current not in seen:
            if current in orphan_set:
                return True
            seen.add(current)
            current = (lineage.get(current) or {}).get("parent_uuid")
        return False

    anchored = {
        u: d for u, d in depths.items() if not reaches_orphan(u)
    }
    max_depth = max(anchored.values(), default=0)
    orphan_base = max_depth + 1
    for uuid_value in orphans:
        depths[uuid_value] = orphan_base
    for uuid_value in list(lineage):
        if uuid_value in orphan_set or not reaches_orphan(uuid_value):
            continue
        # Distance from the orphan ancestor, on the orphan base.
        distance = 0
        current = uuid_value
        seen = set()
        while current not in orphan_set and current not in seen:
            seen.add(current)
            parent = (lineage.get(current) or {}).get("parent_uuid")
            if not parent:
                break
            distance += 1
            current = parent
        depths[uuid_value] = orphan_base + distance

    children: Dict[str, List[str]] = {u: [] for u in lineage}
    for uuid_value, entry in lineage.items():
        parent = entry.get("parent_uuid")
        if parent and parent in children:
            children[parent].append(uuid_value)

    def child_sort_key(uuid_value: str) -> Tuple[float, str, str]:
        node = node_by_uuid.get(uuid_value) or {}
        collected = node.get("collected_at")
        stamp = collected.timestamp() if collected else float("inf")
        return (stamp, str(node.get("label") or ""), uuid_value)

    result_nodes: Dict[str, Dict[str, Any]] = {}
    basis_counts: Dict[str, int] = {}
    for uuid_value, entry in lineage.items():
        basis_counts[entry["basis"]] = basis_counts.get(entry["basis"], 0) + 1
        result_nodes[uuid_value] = {
            "parent_uuid": entry.get("parent_uuid"),
            "depth": depths.get(uuid_value, 0),
            "via_enricher": entry.get("via_enricher"),
            "via_job_id": entry.get("via_job_id"),
            "basis": entry["basis"],
            "children": sorted(children.get(uuid_value, []), key=child_sort_key),
            "orphan": uuid_value in orphans,
        }

    return {
        "nodes": result_nodes,
        "roots": sorted(roots),
        "orphans": orphans,
        "stats": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "job_count": len(jobs),
            "max_depth": max(depths.values(), default=0),
            "orphan_count": len(orphans),
            "basis_counts": basis_counts,
        },
    }


def _node_summary(node: Dict[str, Any], basis: Optional[str] = None) -> Dict[str, Any]:
    """Compact node summary for tree payloads."""
    summary = {
        "uuid": node["uuid"],
        "label": node.get("label") or node["uuid"],
        "type": node.get("type") or "",
        "is_record_document": is_record_document(node),
    }
    if basis:
        summary["basis"] = basis
    return summary


def build_enricher_tree(
    jobs: List[Dict[str, Any]],
    lineage: Dict[str, Any],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Aggregate jobs into enricher -> run/target -> created nodes.

    Multi-target jobs expand into one run entry per target;
    created nodes partition by the target reached through their
    lineage parent chain. Record documents (search records,
    leads) are listed but excluded from ``created_count``.
    """
    node_by_uuid = {n["uuid"]: n for n in nodes}
    lineage_nodes = lineage.get("nodes") or {}
    edge_by_id = {e["id"]: e for e in edges}
    edge_by_element = {e.get("element_id"): e for e in edges if e.get("element_id")}

    created_by_job: Dict[str, List[str]] = {}
    for uuid_value, entry in lineage_nodes.items():
        job_id = entry.get("via_job_id")
        if job_id:
            created_by_job.setdefault(str(job_id), []).append(uuid_value)

    def target_for(child: str, targets: List[str]) -> Optional[str]:
        if not targets:
            return None
        seen: Set[str] = set()
        current: Optional[str] = child
        while current and current not in seen:
            if current in targets:
                return current
            seen.add(current)
            current = (lineage_nodes.get(current) or {}).get("parent_uuid")
        return targets[0]

    def created_edge_ids(job: Dict[str, Any], created: List[str]) -> List[str]:
        if job.get("recorded"):
            found = []
            for edge_id in job.get("created_edge_ids") or []:
                edge = edge_by_id.get(edge_id) or edge_by_element.get(edge_id)
                if edge is not None:
                    found.append(edge["id"])
            return sorted(set(found))
        created_set = set(created)
        targets = set(job.get("targets") or [])
        found = []
        for edge in edges:
            src, tgt = edge["source"], edge["target"]
            if src not in created_set and tgt not in created_set:
                continue
            other = tgt if src in created_set else src
            if other in created_set or other in targets:
                found.append(edge["id"])
                continue
            child = src if src in created_set else tgt
            parent = (lineage_nodes.get(child) or {}).get("parent_uuid")
            if parent == other:
                found.append(edge["id"])
        return sorted(set(found))

    by_enricher: Dict[str, Dict[str, Any]] = {}
    for job in jobs:
        enricher = job.get("enricher") or "unknown"
        group = by_enricher.setdefault(enricher, {
            "enricher": enricher,
            "runs_count": 0,
            "total_created": 0,
            "total_record_documents": 0,
            "runs": [],
        })
        group["runs_count"] += 1
        created = [
            u for u in created_by_job.get(job["id"], [])
            if u in node_by_uuid
        ]
        if job.get("recorded"):
            recorded_created = [
                u for u in job.get("created_node_ids") or []
                if u in node_by_uuid and u not in (job.get("targets") or [])
            ]
            for uuid_value in recorded_created:
                if uuid_value not in created:
                    created.append(uuid_value)
        targets = [t for t in job.get("targets") or [] if t in node_by_uuid]
        labels = job.get("target_labels") or []
        run_targets: List[Optional[str]] = list(targets) if targets else [None]
        edge_ids = created_edge_ids(job, created)
        basis = "recorded" if job.get("recorded") else "reconstructed"

        for index, target_uuid in enumerate(run_targets):
            if len(run_targets) == 1:
                run_created = list(created)
            else:
                run_created = [
                    u for u in created if target_for(u, targets) == target_uuid
                ]
            run_created_sorted = sorted(
                run_created,
                key=lambda u: (
                    node_by_uuid[u]["collected_at"].timestamp()
                    if node_by_uuid[u].get("collected_at") else float("inf"),
                    str(node_by_uuid[u].get("label") or ""),
                    u,
                ),
            )
            created_summaries = [
                _node_summary(
                    node_by_uuid[u],
                    basis=(lineage_nodes.get(u) or {}).get("basis") or basis,
                )
                for u in run_created_sorted
            ]
            entity_count = sum(
                1 for s in created_summaries if not s["is_record_document"]
            )
            record_count = len(created_summaries) - entity_count
            if len(run_targets) == 1:
                run_edges = edge_ids
            else:
                run_created_set = set(run_created)
                run_edges = [
                    eid for eid in edge_ids
                    if edge_by_id[eid]["source"] in run_created_set
                    or edge_by_id[eid]["target"] in run_created_set
                ]
            target_summary = None
            if target_uuid:
                target_summary = _node_summary(node_by_uuid[target_uuid])
            elif labels:
                target_summary = {
                    "uuid": None,
                    "label": labels[0],
                    "type": "",
                    "is_record_document": False,
                }
            group["runs"].append({
                "job_id": job["id"],
                "target": target_summary,
                "status": job.get("status") or "",
                "started_at": _iso(job.get("started_at") or job.get("created_at")),
                "finished_at": _iso(job.get("completed_at")),
                "created_nodes": created_summaries,
                "created_count": entity_count,
                "created_total": len(created_summaries),
                "record_documents": record_count,
                "created_edges": len(run_edges),
                "created_edge_ids": run_edges,
                "basis": basis,
            })
            group["total_created"] += entity_count
            group["total_record_documents"] += record_count

    result = sorted(by_enricher.values(), key=lambda g: g["enricher"])
    for group in result:
        group["runs"].sort(
            key=lambda r: (r.get("started_at") or "", r.get("job_id") or ""),
            reverse=True,
        )
    return result


class LineageService(SketchScopedService):
    """Read derivation lineage + enricher tree for a sketch."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        job_repo: EnrichmentJobRepository,
        subject_repo: PrimarySubjectRepository,
        graph_service_factory=None,
        **kwargs,
    ):
        super().__init__(
            db, sketch_repo, investigation_repo,
            graph_service_factory=graph_service_factory, **kwargs,
        )
        self._job_repo = job_repo
        self._subject_repo = subject_repo

    def _load(self, sketch_id: UUID, user_id: UUID):
        """Permission-check and load graph/jobs/subjects."""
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
        return nodes, edges, jobs, primary_uuids

    def get_lineage(self, sketch_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Parent map + depths for the flow layout."""
        nodes, edges, jobs, primary_uuids = self._load(sketch_id, user_id)
        lineage = compute_lineage(nodes, edges, jobs, primary_uuids)
        return {"sketch_id": str(sketch_id), **lineage}

    def get_enricher_tree(self, sketch_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Enricher -> run/target -> created nodes tree."""
        nodes, edges, jobs, primary_uuids = self._load(sketch_id, user_id)
        lineage = compute_lineage(nodes, edges, jobs, primary_uuids)
        tree = build_enricher_tree(jobs, lineage, nodes, edges)
        return {
            "sketch_id": str(sketch_id),
            "enrichers": tree,
            "stats": lineage["stats"],
        }


def create_lineage_service(db: Session) -> LineageService:
    """Factory mirroring the other sketch-scoped services."""
    return LineageService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        EnrichmentJobRepository(db),
        PrimarySubjectRepository(db),
    )
