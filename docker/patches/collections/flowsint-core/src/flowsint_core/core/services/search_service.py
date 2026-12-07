"""Cross-investigation entity search (Ctrl+P quick open).

Searches node labels and property values (names, phones, emails,
addresses, identifiers) across every sketch in every investigation
the user can read. Results are grouped by investigation/sketch so
the UI can deep-link straight to the node.

Permission scoping is structural: the sketch list is derived from
``InvestigationRepository.get_accessible_by_user``, so an
investigation the user cannot read is never scanned and can never
leak through result counts.

Matching is in-Python over the normalized graph (sketches hold
hundreds of nodes; the scan is capped). Phone queries match on
digits so "(812) 555-0100", "8125550100", and "555-0100" all find
the same Phone node.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..custom_type_projection import project_serialized_entity
from ..graph import create_graph_service
from ..repositories import InvestigationRepository, SketchRepository
from .base import BaseService
from .lineage_service import normalize_graph

MAX_SKETCHES_SCANNED = 60
MAX_RESULTS_PER_SKETCH = 10
MAX_RESULTS_TOTAL = 50
_MIN_QUERY_LEN = 2

# Property keys that are bookkeeping, never worth matching.
_SKIP_PROPERTIES = {
    "uuid", "sketch_id", "collected_at", "source", "sources",
    "x", "y", "position", "deleted_at", "nodeType", "nodeLabel",
    "nodeMetadata", "nodeSize", "nodeColor", "nodeIcon", "nodeImage",
    "nodeFlag", "nodeShape", "seed_anchors", "seed_conflicts",
    "ai_observations", "analyst_summary", "investigator_notes",
    "semantic_map", "custom_type_name", "custom_base_type",
}

_DIGITS_RE = re.compile(r"\D+")


def _digits(value: str) -> str:
    """Strip everything but digits (phone matching)."""
    return _DIGITS_RE.sub("", value or "")


def _text_values(value: Any) -> List[str]:
    """Flatten a property value into matchable text fragments."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (int, float, bool)):
        return [str(value)]
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for item in value:
            out.extend(_text_values(item))
        return out
    if isinstance(value, dict):
        out = []
        for item in value.values():
            out.extend(_text_values(item))
        return out
    return [str(value)]


def score_node(node: Dict[str, Any], query: str) -> Optional[Dict[str, Any]]:
    """Score one normalized node against a query; None when no match.

    Scoring (higher is better): label exact 100, label prefix 80,
    label contains 60, property exact 50, property prefix 40,
    property contains 30, phone-digit match 45. The returned dict
    names the matched field and a short snippet for display.
    """
    q = (query or "").strip().lower()
    if len(q) < _MIN_QUERY_LEN:
        return None
    q_digits = _digits(q)
    label = str(node.get("label") or "")
    label_l = label.lower()

    best: Optional[Dict[str, Any]] = None

    def consider(score: int, field: str, snippet: str) -> None:
        nonlocal best
        if best is None or score > best["score"]:
            best = {"score": score, "matched_field": field, "snippet": snippet[:120]}

    if label_l == q:
        consider(100, "label", label)
    elif label_l.startswith(q):
        consider(80, "label", label)
    elif q in label_l:
        consider(60, "label", label)
    if q_digits and len(q_digits) >= 4 and q_digits in _digits(label):
        consider(45, "label", label)

    props = node.get("props") or {}
    # Semantically mapped custom fields are also matched under
    # their canonical names (a "cell" field mapped to phone is
    # found as phone_numbers, a "dob" as birth_date), so search
    # behaves identically across code and custom types.
    if props.get("semantic_map") or props.get("custom_base_type"):
        props = project_serialized_entity(dict(props))

    for name, value in props.items():
        if name in _SKIP_PROPERTIES:
            continue
        for text in _text_values(value):
            text_l = text.lower()
            if text_l == q:
                consider(50, name, text)
            elif text_l.startswith(q):
                consider(40, name, text)
            elif q in text_l:
                consider(30, name, text)
            elif q_digits and len(q_digits) >= 4 and q_digits in _digits(text):
                consider(45, name, text)
    return best


def search_nodes_in_graph(
    nodes: List[Dict[str, Any]], query: str, limit: int = MAX_RESULTS_PER_SKETCH
) -> List[Dict[str, Any]]:
    """Ranked node matches within one sketch's normalized nodes."""
    matches: List[Dict[str, Any]] = []
    for node in nodes:
        scored = score_node(node, query)
        if scored is None:
            continue
        matches.append({
            "node_uuid": node.get("uuid"),
            "element_id": node.get("element_id"),
            "label": node.get("label"),
            "type": node.get("type"),
            **scored,
        })
    matches.sort(key=lambda m: (-m["score"], str(m.get("label") or "")))
    return matches[:limit]


class GlobalSearchService(BaseService):
    """Search entities across all investigations the user can read."""

    def __init__(
        self,
        db: Session,
        investigation_repo: InvestigationRepository,
        sketch_repo: SketchRepository,
        graph_service_factory: Optional[Callable[..., Any]] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._investigation_repo = investigation_repo
        self._sketch_repo = sketch_repo
        self._graph_service_factory = graph_service_factory

    def _sketch_nodes(self, sketch_id: UUID) -> List[Dict[str, Any]]:
        """Normalized nodes for one sketch (empty on graph failure)."""
        factory = self._graph_service_factory or create_graph_service
        try:
            graph = factory(
                sketch_id=str(sketch_id), enable_batching=False
            ).get_sketch_graph()
            nodes, _edges = normalize_graph(graph)
            return nodes
        except Exception:  # noqa: BLE001 - one bad sketch must not sink search
            return []

    def search(
        self, user_id: UUID, query: str, limit: int = MAX_RESULTS_TOTAL
    ) -> Dict[str, Any]:
        """Run a permission-scoped search across accessible sketches.

        Args:
            user_id: The searching user.
            query: Free-text query (name, phone, email, address...).
            limit: Maximum total node results across all sketches.

        Returns:
            ``{query, groups: [{investigation_id, investigation_title,
            sketch_id, sketch_title, results: [...]}], total,
            sketches_scanned, truncated}``.
        """
        q = (query or "").strip()
        if len(q) < _MIN_QUERY_LEN:
            return {
                "query": q, "groups": [], "total": 0,
                "sketches_scanned": 0, "truncated": False,
            }
        investigations = self._investigation_repo.get_accessible_by_user(user_id)
        groups: List[Dict[str, Any]] = []
        total = 0
        scanned = 0
        truncated = False
        for investigation in investigations:
            sketches = self._sketch_repo.get_by_investigation(investigation.id)
            for sketch in sketches:
                if scanned >= MAX_SKETCHES_SCANNED or total >= limit:
                    truncated = True
                    break
                scanned += 1
                nodes = self._sketch_nodes(sketch.id)
                if not nodes:
                    continue
                remaining = limit - total
                results = search_nodes_in_graph(
                    nodes, q, limit=min(MAX_RESULTS_PER_SKETCH, remaining)
                )
                if not results:
                    continue
                total += len(results)
                groups.append({
                    "investigation_id": str(investigation.id),
                    "investigation_title": getattr(investigation, "title", None),
                    "sketch_id": str(sketch.id),
                    "sketch_title": getattr(sketch, "title", None),
                    "results": results,
                })
            if truncated:
                break
        return {
            "query": q,
            "groups": groups,
            "total": total,
            "sketches_scanned": scanned,
            "truncated": truncated,
        }


def create_global_search_service(db: Session) -> GlobalSearchService:
    """Factory mirroring the other services."""
    return GlobalSearchService(
        db, InvestigationRepository(db), SketchRepository(db)
    )
