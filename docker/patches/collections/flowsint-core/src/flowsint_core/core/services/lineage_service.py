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

import bisect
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

try:
    from .run_ledger import canonical_uuid_map, resolve_canonical
except Exception:  # noqa: BLE001 - standalone test loaders

    def canonical_uuid_map(nodes: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
        """Map merged-away uuids to survivors via ``merged_from``."""
        aliases: Dict[str, str] = {}
        for uuid_, node in nodes.items():
            merged_from = (node.get("props") or {}).get("merged_from") or []
            if isinstance(merged_from, dict):
                merged_from = [merged_from]
            for entry in merged_from:
                if isinstance(entry, dict) and entry.get("uuid"):
                    aliases[str(entry["uuid"])] = uuid_
        return aliases

    def resolve_canonical(uuid_: str, aliases: Dict[str, str]) -> str:
        """Follow the merge alias chain to the surviving uuid."""
        seen: Set[str] = set()
        current = str(uuid_ or "")
        while current in aliases and current not in seen:
            seen.add(current)
            current = aliases[current]
        return current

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


def _normalize_sources_checked(value: Any) -> List[str]:
    """Normalize outcome sources_checked into source-name strings."""
    names: List[str] = []
    for entry in value or []:
        if isinstance(entry, dict):
            name = str(entry.get("source") or entry.get("name") or "").strip()
        else:
            name = str(entry or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _normalize_sources_unchecked(value: Any) -> List[Dict[str, Any]]:
    """Normalize outcome sources_unchecked into {source, reason}."""
    normalized: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for entry in value or []:
        if isinstance(entry, dict):
            source = str(entry.get("source") or entry.get("name") or "").strip()
            reason = entry.get("reason")
            reason = str(reason).strip() if reason else None
        else:
            source = str(entry or "").strip()
            reason = None
        if source and source not in seen:
            seen.add(source)
            normalized.append({"source": source, "reason": reason})
    return normalized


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
    changed_node_ids = [
        str(u) for u in (delta.get("changed_node_ids") or []) if u
    ]
    started = _parse_dt(getattr(job, "started_at", None)) or _parse_dt(
        getattr(job, "created_at", None)
    )
    completed = _parse_dt(getattr(job, "completed_at", None))
    status = str(getattr(getattr(job, "status", None), "value", getattr(job, "status", "")) or "")
    error = getattr(job, "error", None) or outcome.get("error")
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
        "records_returned": getattr(job, "records_returned", None),
        "error": str(error) if error else None,
        "outcome": outcome,
        "outcome_reason": (
            str(outcome["reason"]) if outcome.get("reason") else None
        ),
        "sources_checked": _normalize_sources_checked(
            outcome.get("sources_checked")
        ),
        "sources_unchecked": _normalize_sources_unchecked(
            outcome.get("sources_unchecked")
        ),
        "suggested_prerequisites": list(
            outcome.get("suggested_prerequisites") or []
        ),
        "recorded": "graph_delta" in outcome,
        "created_node_ids": created_node_ids,
        "created_edge_ids": created_edge_ids,
        "changed_node_ids": changed_node_ids,
        # Filled by LineageService from the evidence table.
        "evidence_id": None,
    }


def canonicalize_jobs(
    jobs: List[Dict[str, Any]], nodes: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Canonicalize job targets/deltas through merge history.

    A run recorded against a since-merged duplicate belongs to
    the surviving node: targets, created ids, and changed ids
    resolve through ``merged_from`` aliases so settled state
    and attribution never orphan on the merged-away uuid.
    Idempotent — canonicalizing canonical jobs is a no-op.
    """
    nodes_by_uuid = {
        n["uuid"]: {
            "label": n.get("label") or "",
            "type": n.get("type") or "",
            "props": n.get("props") or {},
        }
        for n in nodes
    }
    aliases = canonical_uuid_map(nodes_by_uuid)
    if not aliases:
        return jobs

    def canon(values: List[str]) -> List[str]:
        resolved: List[str] = []
        for value in values or []:
            target = resolve_canonical(str(value), aliases)
            if target and target not in resolved:
                resolved.append(target)
        return resolved

    canonical_jobs: List[Dict[str, Any]] = []
    for job in jobs:
        updated = dict(job)
        updated["targets"] = canon(job.get("targets") or [])
        updated["created_node_ids"] = canon(job.get("created_node_ids") or [])
        updated["changed_node_ids"] = canon(job.get("changed_node_ids") or [])
        canonical_jobs.append(updated)
    return canonical_jobs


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


def _edge_belongs_to_job(
    edge: Dict[str, Any],
    recorded_ids: Set[str],
    tags: Set[str],
) -> bool:
    """True when an edge is one this job plausibly created."""
    if recorded_ids:
        return (
            edge["id"] in recorded_ids
            or edge.get("element_id") in recorded_ids
        )
    return edge.get("source_tag") in tags


def _reparent_under_records(
    parents: Dict[str, Tuple[str, int]],
    targets: List[str],
    job: Dict[str, Any],
    node_by_uuid: Dict[str, Dict[str, Any]],
    incident_edges: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Tuple[str, int]]:
    """Hang record-discovered nodes below the record that named them.

    A spouse created by the marriage-license job is linked
    directly to the target (MARRIED_TO) but was discovered
    through the license record; a co-party named by a court case
    likewise belongs below the case. When a created node's
    parent is a run target but it also connects (through this
    job's edges) to a same-job record node (license/courtcase)
    via a record edge (HOLDS_LICENSE / INVOLVED_IN), the record
    becomes the parent. Uses the precomputed incident-edge
    index, so the cost is proportional to each child's degree,
    not the square of the created set.
    """
    record_types = {"license", "courtcase"}
    record_labels = {"HOLDS_LICENSE", "INVOLVED_IN"}
    recorded_ids = set(job.get("created_edge_ids") or [])
    tags = enricher_source_tags(job.get("enricher") or "")
    target_set = set(targets)
    created = set(parents)
    adjusted = dict(parents)
    for child, (parent, distance) in parents.items():
        if parent not in target_set:
            continue
        for edge in incident_edges.get(child, []):
            if (edge.get("label") or "").upper() not in record_labels:
                continue
            if not _edge_belongs_to_job(edge, recorded_ids, tags):
                continue
            other = edge["target"] if edge["source"] == child else edge["source"]
            if other == child or other not in created:
                continue
            node = node_by_uuid.get(other) or {}
            if str(node.get("type") or "").lower() not in record_types:
                continue
            adjusted[child] = (other, distance + 1)
            break
    return adjusted


def _job_adjacency(
    job: Dict[str, Any],
    edges: List[Dict[str, Any]],
    full_adjacency: Dict[str, List[str]],
    edge_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    edge_by_element: Optional[Dict[str, Dict[str, Any]]] = None,
    tag_adjacency_cache: Optional[Dict[frozenset, Dict[str, List[str]]]] = None,
) -> Dict[str, List[str]]:
    """Adjacency restricted to edges this job plausibly created.

    Recorded jobs use their recorded created_edge_ids (resolved
    through the edge indexes, not a full edge scan); other jobs
    use edges carrying the enricher's provenance source tag
    (cached per tag set across jobs). This keeps a node
    discovered through a case hanging below that case even when
    a different job later linked it directly to the target
    (e.g. a spouse found via a dissolution case, then linked
    MARRIED_TO by the marriage-license job). Falls back to full
    adjacency when the restriction yields no edges.
    """
    recorded_ids = set(job.get("created_edge_ids") or [])
    adjacency: Dict[str, List[str]] = {}
    if recorded_ids and edge_by_id is not None:
        matched = False
        for edge_id in recorded_ids:
            edge = edge_by_id.get(edge_id) or (edge_by_element or {}).get(edge_id)
            if edge is None:
                continue
            matched = True
            adjacency.setdefault(edge["source"], []).append(edge["target"])
            adjacency.setdefault(edge["target"], []).append(edge["source"])
        return adjacency if matched else full_adjacency
    tags = enricher_source_tags(job.get("enricher") or "")
    cache_key = frozenset(tags)
    if tag_adjacency_cache is not None and cache_key in tag_adjacency_cache:
        cached = tag_adjacency_cache[cache_key]
        return cached if cached else full_adjacency
    matched = False
    for edge in edges:
        if edge.get("source_tag") not in tags:
            continue
        matched = True
        adjacency.setdefault(edge["source"], []).append(edge["target"])
        adjacency.setdefault(edge["target"], []).append(edge["source"])
    if tag_adjacency_cache is not None:
        tag_adjacency_cache[cache_key] = adjacency if matched else {}
    return adjacency if matched else full_adjacency


def _compute_depths(
    lineage: Dict[str, Dict[str, Any]], orphans: List[str]
) -> Dict[str, int]:
    """Iterative parent-chain depths (cycle-safe, memoized).

    Orphans form the bottom layer: anchored nodes keep their
    chain depth, orphans sit one below the deepest anchored
    node, and nodes whose chain reaches an orphan hang below
    it by their distance to that orphan. Iterative walks with
    memoization keep deep chains (thousands of levels) off the
    Python call stack.
    """
    orphan_set = set(orphans)
    # memo[uuid] = ("depth", anchored_depth) | ("orphan", distance)
    # where distance counts parent steps to the orphan ancestor.
    memo: Dict[str, Tuple[str, int]] = {}

    def resolve_clean(start: str) -> Tuple[str, int]:
        """Memoized iterative walk to the chain's anchor.

        Terminals: an orphan ancestor (distance base 0), a
        memoized node (its value), or a parentless/cyclic node
        (depth base -1, so the anchor itself unwinds to 0).
        """
        if start in memo:
            return memo[start]
        path: List[str] = []
        seen: Set[str] = set()
        current: Optional[str] = start
        result: Tuple[str, int]
        while True:
            if current is None:
                result = ("depth", -1)
                break
            if current in orphan_set:
                result = ("orphan", 0)
                break
            if current in memo:
                result = memo[current]
                break
            if current in seen:
                result = ("depth", -1)
                break
            seen.add(current)
            path.append(current)
            parent = (lineage.get(current) or {}).get("parent_uuid")
            if not parent or parent not in lineage:
                result = ("depth", -1)
                break
            current = parent
        kind, base = result
        for offset, uuid_value in enumerate(reversed(path)):
            memo[uuid_value] = (kind, base + offset + 1)
        return memo[start]

    for uuid_value in lineage:
        if uuid_value not in orphan_set:
            resolve_clean(uuid_value)
    anchored_depths = [
        value for kind, value in memo.values() if kind == "depth"
    ]
    orphan_base = (max(anchored_depths) + 1) if anchored_depths else 0
    depths: Dict[str, int] = {}
    for uuid_value in lineage:
        if uuid_value in orphan_set:
            depths[uuid_value] = orphan_base
            continue
        kind, value = memo.get(uuid_value, ("depth", 0))
        depths[uuid_value] = (
            orphan_base + value if kind == "orphan" else value
        )
    return depths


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
    # Canonicalize through merge history first: runs recorded
    # against merged-away duplicates attribute to the survivor.
    jobs = canonicalize_jobs(jobs, nodes)
    aliases = canonical_uuid_map(
        {
            n["uuid"]: {
                "label": n.get("label") or "",
                "type": n.get("type") or "",
                "props": n.get("props") or {},
            }
            for n in nodes
        }
    )
    primary_set = {
        resolve_canonical(str(u), aliases) for u in primary_uuids if u
    }
    adjacency: Dict[str, List[str]] = {n["uuid"]: [] for n in nodes}
    incident_edges: Dict[str, List[Dict[str, Any]]] = {n["uuid"]: [] for n in nodes}
    edge_by_id = {e["id"]: e for e in edges}
    edge_by_element = {
        e.get("element_id"): e for e in edges if e.get("element_id")
    }
    tag_adjacency_cache: Dict[frozenset, Dict[str, List[str]]] = {}
    for edge in edges:
        if edge["source"] in adjacency and edge["target"] in adjacency:
            adjacency[edge["source"]].append(edge["target"])
            adjacency[edge["target"]].append(edge["source"])
            incident_edges[edge["source"]].append(edge)
            incident_edges[edge["target"]].append(edge)
    # Nodes sorted by collected_at for window-sliced candidate
    # scans (reconstruction never scans the whole graph per job).
    timed_nodes = sorted(
        (n for n in nodes if n.get("collected_at") is not None),
        key=lambda n: n["collected_at"].timestamp(),
    )
    timed_stamps = [n["collected_at"].timestamp() for n in timed_nodes]

    def window_nodes(window) -> List[Dict[str, Any]]:
        """Nodes collected inside a job window (bisect slice)."""
        start, end = window
        if start is None or end is None:
            return []
        lo = bisect.bisect_left(timed_stamps, start.timestamp())
        hi = bisect.bisect_right(timed_stamps, end.timestamp())
        return timed_nodes[lo:hi]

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

    # 1. Recorded deltas. Every recorded job proposes parents
    # for its created nodes; each node goes to the best
    # proposal (BFS distance, then earliest job start) instead
    # of first-wins assignment order.
    recorded_proposals: Dict[
        str, List[Tuple[Tuple[int, float, str], str, Dict[str, Any]]]
    ] = {}
    for job in ordered_jobs:
        if not job.get("recorded"):
            continue
        created = [
            u for u in job.get("created_node_ids") or []
            if u in node_by_uuid and u not in root_set
            and u not in (job.get("targets") or [])
        ]
        if not created:
            continue
        targets = [t for t in (job.get("targets") or []) if t in node_by_uuid]
        found = _bfs_assign_with_distance(
            targets,
            set(created),
            _job_adjacency(
                job, edges, adjacency,
                edge_by_id, edge_by_element, tag_adjacency_cache,
            ),
            node_by_uuid,
        )
        found = _reparent_under_records(
            found, targets, job, node_by_uuid, incident_edges
        )
        job_start = job.get("started_at") or job.get("created_at")
        job_start_ts = job_start.timestamp() if job_start else float("inf")
        for child in created:
            if child in found:
                parent, distance = found[child]
            elif targets:
                parent, distance = targets[0], 10**6
            else:
                continue
            score = (distance, job_start_ts, job.get("id") or "")
            recorded_proposals.setdefault(child, []).append((score, parent, job))
    for child, options in recorded_proposals.items():
        _score, parent, job = min(options, key=lambda o: o[0])
        assign(child, parent, job, "recorded")

    # 2. Reconstruction (tier 1: source tag; tier 2: time+adjacency).
    # Per tier, every eligible job proposes parents for its
    # candidate nodes; each node goes to the best proposal:
    # strict-window match (collected inside [start, completed])
    # beats grace-window match, then BFS distance, then earliest
    # job start. This keeps back-to-back runs of one enricher
    # from stealing each other's nodes through the grace window.
    for tier in (1, 2):
        proposals: Dict[str, List[Tuple[Tuple[int, int, int, int, float, str], str, Dict[str, Any]]]] = {}
        for job in ordered_jobs:
            if job.get("recorded"):
                continue
            targets = [t for t in (job.get("targets") or []) if t in node_by_uuid]
            if not targets:
                continue
            window = _job_window(job)
            tags = enricher_source_tags(job.get("enricher") or "")
            target_set = set(targets)
            # Tier-2 growth evidence: a job whose node count did
            # not grow may still have created nodes (merges or
            # deletions offset them), so non-growth demotes its
            # proposals instead of disqualifying the job outright
            # (update-only runs surface via changed_node_ids in
            # the tree either way).
            before_count = job.get("nodes_before")
            after_count = job.get("nodes_after")
            growth_penalty = (
                1
                if tier == 2
                and before_count is not None
                and after_count is not None
                and after_count <= before_count
                else 0
            )
            candidates: Set[str] = set()
            node_tag_match: Set[str] = set()
            for node in window_nodes(window):
                uuid_value = node["uuid"]
                if uuid_value in lineage or uuid_value in root_set:
                    continue
                if uuid_value in target_set:
                    continue
                own_tag = bool((node.get("sources") or set()) & tags)
                tag_match = own_tag or any(
                    e.get("source_tag") in tags for e in incident_edges.get(uuid_value, [])
                )
                if tier == 1 and not tag_match:
                    continue
                if tier == 2 and tag_match:
                    continue  # tier 1 already had its chance
                candidates.add(uuid_value)
                if own_tag:
                    node_tag_match.add(uuid_value)
            if not candidates:
                continue
            job_adjacency = (
                _job_adjacency(
                    job, edges, adjacency,
                    edge_by_id, edge_by_element, tag_adjacency_cache,
                )
                if tier == 1 else adjacency
            )
            found = _bfs_assign_with_distance(
                targets, candidates, job_adjacency, node_by_uuid
            )
            if tier == 1:
                found = _reparent_under_records(
                    found, targets, job, node_by_uuid, incident_edges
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
                    growth_penalty,
                    distance,
                    job_start_ts,
                    job.get("id") or "",
                )
                proposals.setdefault(child, []).append((score, parent, job))
        for child, options in proposals.items():
            _score, parent, job = min(options, key=lambda o: o[0])
            assign(child, parent, job, "reconstructed")

    # 3. BFS fallback from roots over all edges. BFS nodes keep
    # basis "bfs" for layout, but still attribute to a job when
    # the evidence supports it (parent's job, or a job targeting
    # the parent, corroborated by source tag or time window) so
    # they appear in the enricher tree instead of dropping out.
    jobs_by_id = {job.get("id"): job for job in ordered_jobs}
    jobs_by_target: Dict[str, List[Dict[str, Any]]] = {}
    for job in ordered_jobs:
        for target in job.get("targets") or []:
            if target in node_by_uuid:
                jobs_by_target.setdefault(target, []).append(job)

    def attribute_bfs(child: str, parent: str) -> Optional[Dict[str, Any]]:
        """Best job attribution for a BFS-placed node, or None."""
        candidates: List[Dict[str, Any]] = []
        parent_job_id = (lineage.get(parent) or {}).get("via_job_id")
        if parent_job_id and parent_job_id in jobs_by_id:
            candidates.append(jobs_by_id[parent_job_id])
        for job in jobs_by_target.get(parent, []):
            if job not in candidates:
                candidates.append(job)
        if not candidates:
            return None
        node = node_by_uuid[child]
        scored: List[Tuple[Tuple[int, int, float, str], Dict[str, Any]]] = []
        for job in candidates:
            tags = enricher_source_tags(job.get("enricher") or "")
            tag_match = bool((node.get("sources") or set()) & tags) or any(
                e.get("source_tag") in tags
                for e in incident_edges.get(child, [])
            )
            in_window = _in_window(node.get("collected_at"), _job_window(job))
            if not tag_match and not in_window:
                continue
            job_start = job.get("started_at") or job.get("created_at")
            scored.append((
                (
                    0 if tag_match else 1,
                    0 if in_window else 1,
                    job_start.timestamp() if job_start else float("inf"),
                    job.get("id") or "",
                ),
                job,
            ))
        if not scored:
            return None
        return min(scored, key=lambda item: item[0])[1]

    remaining = {n["uuid"] for n in nodes if n["uuid"] not in lineage}
    if remaining:
        # Traverse through already-assigned nodes too: a chain
        # root -> assigned -> unassigned must still place the
        # unassigned node below its assigned parent instead of
        # orphaning it. Only remaining nodes get new entries.
        found = _bfs_assign_with_distance(
            roots, set(node_by_uuid) - root_set, adjacency, node_by_uuid
        )
        # Parents before children so attribution can inherit the
        # parent's job.
        for child, (parent, _distance) in sorted(
            (
                (child, value)
                for child, value in found.items()
                if child in remaining
            ),
            key=lambda item: item[1][1],
        ):
            job = attribute_bfs(child, parent)
            lineage[child] = {
                "parent_uuid": parent,
                "via_enricher": job.get("enricher") if job else None,
                "via_job_id": job.get("id") if job else None,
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

    # Depths via iterative parent chains (see _compute_depths):
    # deep derivation chains must not hit the recursion limit.
    depths = _compute_depths(lineage, orphans)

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
        # Graph element id: the frontend focus fallback when the
        # durable uuid does not resolve in the graph store.
        "element_id": node.get("element_id"),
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
    evidence_by_job: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Aggregate jobs into enricher -> run/target -> created nodes.

    Multi-target jobs expand into one run entry per target;
    created and updated nodes partition by the target reached
    through their lineage parent chain. Record documents
    (search records, leads) are listed but excluded from
    ``created_count``.

    Every run carries its Track H1 settled state: ``state`` is
    always ``executed`` (a job row exists), ``last_status`` is
    the job's terminal status, ``retryable`` is true only for
    failed jobs, and ``run_count`` counts jobs for the
    (enricher, canonical target) pair. ``runs_count`` counts
    the expanded run entries; ``jobs_count`` counts distinct
    jobs. Update-only runs surface their ``updated_nodes``
    from the recorded graph delta.
    """
    jobs = canonicalize_jobs(jobs, nodes)
    evidence_by_job = evidence_by_job or {}
    node_by_uuid = {n["uuid"]: n for n in nodes}
    lineage_nodes = lineage.get("nodes") or {}
    edge_by_id = {e["id"]: e for e in edges}
    edge_by_element = {e.get("element_id"): e for e in edges if e.get("element_id")}
    incident_edge_ids: Dict[str, List[str]] = {}
    for edge in edges:
        incident_edge_ids.setdefault(edge["source"], []).append(edge["id"])
        incident_edge_ids.setdefault(edge["target"], []).append(edge["id"])

    created_by_job: Dict[str, List[str]] = {}
    for uuid_value, entry in lineage_nodes.items():
        job_id = entry.get("via_job_id")
        if job_id:
            created_by_job.setdefault(str(job_id), []).append(uuid_value)

    # Settled-pair stats: (enricher, canonical target) -> jobs.
    pair_jobs: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for job in jobs:
        enricher = job.get("enricher") or "unknown"
        pair_targets = [
            t for t in (job.get("targets") or []) if t in node_by_uuid
        ] or [""]
        for target in pair_targets:
            pair_jobs.setdefault((enricher, target), []).append(job)
    pair_latest: Dict[Tuple[str, str], str] = {}
    for pair, pair_job_list in pair_jobs.items():
        latest = max(
            pair_job_list,
            key=lambda j: (
                (
                    j.get("completed_at")
                    or j.get("started_at")
                    or j.get("created_at")
                    or datetime.min.replace(tzinfo=timezone.utc)
                ),
                j.get("id") or "",
            ),
        )
        pair_latest[pair] = latest.get("id") or ""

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
        found: Set[str] = set()
        for child in created:
            for edge_id in incident_edge_ids.get(child, []):
                edge = edge_by_id[edge_id]
                other = (
                    edge["target"] if edge["source"] == child else edge["source"]
                )
                if other in created_set or other in targets:
                    found.add(edge_id)
                    continue
                parent = (lineage_nodes.get(child) or {}).get("parent_uuid")
                if parent == other:
                    found.add(edge_id)
        return sorted(found)

    def node_sort_key(uuid_value: str) -> Tuple[float, str, str]:
        node = node_by_uuid[uuid_value]
        return (
            node["collected_at"].timestamp()
            if node.get("collected_at") else float("inf"),
            str(node.get("label") or ""),
            uuid_value,
        )

    by_enricher: Dict[str, Dict[str, Any]] = {}
    for job in jobs:
        enricher = job.get("enricher") or "unknown"
        group = by_enricher.setdefault(enricher, {
            "enricher": enricher,
            "runs_count": 0,
            "jobs_count": 0,
            "total_created": 0,
            "total_updated": 0,
            "total_record_documents": 0,
            "settled_pairs": 0,
            "retryable_pairs": 0,
            "runs": [],
        })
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
        created_set = set(created)
        updated = [
            u for u in (job.get("changed_node_ids") or [])
            if u in node_by_uuid and u not in created_set
        ]
        targets = [t for t in job.get("targets") or [] if t in node_by_uuid]
        labels = job.get("target_labels") or []
        run_targets: List[Optional[str]] = list(targets) if targets else [None]
        edge_ids = created_edge_ids(job, created)
        basis = "recorded" if job.get("recorded") else "reconstructed"
        status = job.get("status") or ""
        evidence_id = job.get("evidence_id") or evidence_by_job.get(job["id"])

        for target_uuid in run_targets:
            if len(run_targets) == 1:
                run_created = list(created)
                run_updated = list(updated)
            else:
                run_created = [
                    u for u in created if target_for(u, targets) == target_uuid
                ]
                run_updated = [
                    u for u in updated if target_for(u, targets) == target_uuid
                ]
            created_summaries = [
                _node_summary(
                    node_by_uuid[u],
                    basis=(lineage_nodes.get(u) or {}).get("basis") or basis,
                )
                for u in sorted(run_created, key=node_sort_key)
            ]
            updated_summaries = [
                _node_summary(
                    node_by_uuid[u],
                    basis=(lineage_nodes.get(u) or {}).get("basis") or basis,
                )
                for u in sorted(run_updated, key=node_sort_key)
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
                    "element_id": None,
                    "label": labels[0],
                    "type": "",
                    "is_record_document": False,
                }
            pair = (enricher, target_uuid or "")
            group["runs"].append({
                "job_id": job["id"],
                "target": target_summary,
                "canonical_target_uuid": target_uuid,
                "status": status,
                # Track H1 settled state for this pair.
                "state": "executed",
                "last_status": status,
                "retryable": status == "failed",
                "run_count": len(pair_jobs.get(pair, [])) or 1,
                "is_latest": pair_latest.get(pair) == job["id"],
                "evidence_id": evidence_id,
                "records_returned": job.get("records_returned"),
                "outcome_reason": job.get("outcome_reason"),
                "error": job.get("error"),
                "sources_checked": job.get("sources_checked") or [],
                "sources_unchecked": job.get("sources_unchecked") or [],
                "suggested_prerequisites": (
                    job.get("suggested_prerequisites") or []
                ),
                "started_at": _iso(job.get("started_at") or job.get("created_at")),
                "finished_at": _iso(job.get("completed_at")),
                "created_nodes": created_summaries,
                "created_count": entity_count,
                "created_total": len(created_summaries),
                "record_documents": record_count,
                "updated_nodes": updated_summaries,
                "updated_count": len(updated_summaries),
                "created_edges": len(run_edges),
                "created_edge_ids": run_edges,
                "basis": basis,
            })
            group["total_created"] += entity_count
            group["total_updated"] += len(updated_summaries)
            group["total_record_documents"] += record_count

    result = sorted(by_enricher.values(), key=lambda g: g["enricher"])
    for group in result:
        group["runs"].sort(
            key=lambda r: (r.get("started_at") or "", r.get("job_id") or ""),
            reverse=True,
        )
        # runs_count counts expanded run entries (what the UI
        # lists); jobs_count counts distinct jobs behind them.
        group["runs_count"] = len(group["runs"])
        group["jobs_count"] = len({r["job_id"] for r in group["runs"]})
        enricher_pairs = {
            pair: pair_job_list
            for pair, pair_job_list in pair_jobs.items()
            if pair[0] == group["enricher"]
        }
        group["settled_pairs"] = len(enricher_pairs)
        group["retryable_pairs"] = sum(
            1
            for pair in enricher_pairs
            if any(
                (j.get("status") or "") == "failed"
                and j.get("id") == pair_latest.get(pair)
                for j in enricher_pairs[pair]
            )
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

    def _load(self, sketch_id: UUID, user_id: UUID, limit: int = 10000):
        """Permission-check and load graph/jobs/subjects.

        Fetches ``limit + 1`` jobs so truncation at the limit is
        detected and reported instead of silently dropping the
        oldest runs from lineage and the tree.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        graph = self._get_graph(sketch_id)
        nodes, edges = normalize_graph(graph)
        job_rows = self._job_repo.get_by_sketch(sketch_id, limit=limit + 1)
        truncated = len(job_rows) > limit
        jobs = [normalize_job(job) for job in job_rows[:limit]]
        primary_uuids = {
            str(subject.node_uuid)
            for subject in self._subject_repo.get_by_sketch(sketch_id)
            if str(getattr(subject.role, "value", subject.role)) == "primary_subject"
        }
        return nodes, edges, jobs, primary_uuids, truncated

    def _evidence_by_job(self, jobs: List[Dict[str, Any]]) -> Dict[str, str]:
        """Run-evidence ids by job id (fail-soft to empty)."""
        try:
            from ..repositories import EvidenceRepository

            job_ids = []
            for job in jobs:
                try:
                    job_ids.append(UUID(str(job["id"])))
                except (ValueError, TypeError):
                    continue
            return EvidenceRepository(self._db).get_ids_by_job_ids(job_ids)
        except Exception:
            return {}

    def get_lineage(
        self, sketch_id: UUID, user_id: UUID, limit: int = 10000
    ) -> Dict[str, Any]:
        """Parent map + depths for the flow layout."""
        nodes, edges, jobs, primary_uuids, truncated = self._load(
            sketch_id, user_id, limit=limit
        )
        lineage = compute_lineage(nodes, edges, jobs, primary_uuids)
        lineage["stats"]["truncated"] = truncated
        lineage["stats"]["job_limit"] = limit
        return {
            "sketch_id": str(sketch_id),
            "truncated": truncated,
            "job_limit": limit,
            **lineage,
        }

    def get_enricher_tree(
        self, sketch_id: UUID, user_id: UUID, limit: int = 10000
    ) -> Dict[str, Any]:
        """Enricher -> run/target -> created nodes tree."""
        nodes, edges, jobs, primary_uuids, truncated = self._load(
            sketch_id, user_id, limit=limit
        )
        lineage = compute_lineage(nodes, edges, jobs, primary_uuids)
        evidence_by_job = self._evidence_by_job(jobs)
        tree = build_enricher_tree(
            jobs, lineage, nodes, edges, evidence_by_job=evidence_by_job
        )
        stats = dict(lineage["stats"])
        stats["truncated"] = truncated
        stats["job_limit"] = limit
        stats["jobs_returned"] = len(jobs)
        return {
            "sketch_id": str(sketch_id),
            "enrichers": tree,
            "stats": stats,
            "truncated": truncated,
            "job_limit": limit,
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
