"""Cross-investigation entity search (Ctrl+P quick open).

Searches node labels and property values (names, phones, emails,
addresses, identifiers) across every sketch in every investigation
the user can read. Results are grouped by investigation/sketch so
the UI can deep-link straight to the node.

Permission scoping is structural: the sketch list is derived from
``InvestigationRepository.get_accessible_by_user``, so an
investigation the user cannot read is never scanned and can never
leak through result counts.

Matching runs as ONE batched Cypher query scoped to the accessible
sketch ids (``sketch_id IN $sketch_ids AND deleted_at IS NULL``);
only candidate rows are hydrated and scored in Python. If the
batched query fails (older Neo4j, driver down), search falls back
to the legacy per-sketch hydration scan. Phone queries match on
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

# Flattened storage keys never worth matching in Cypher (bare +
# nodeProperties.-prefixed forms of _SKIP_PROPERTIES).
_CYPHER_SKIP_KEYS = sorted(
    set(_SKIP_PROPERTIES)
    | {f"nodeProperties.{k}" for k in _SKIP_PROPERTIES}
    | {"sketch_id", "deleted_at", "uuid", "nodeLabel", "nodeType"}
)

# Labels that carry searchable text; fulltext indexes are per-label
# in Neo4j, so the helper creates one index per known node label.
FULLTEXT_LABELS = (
    "Individual", "Phone", "Email", "Username", "Location",
    "Document", "CourtCase", "SocialAccount", "Organization",
    "Website", "Domain",
)
FULLTEXT_PROPERTIES = ("nodeLabel",)


def phone_digit_regex(digits: str) -> str:
    """Build a Cypher regex matching digits with any separators.

    Args:
        digits: Digit-only query fragment (length >= 4 to be used).

    Returns:
        Regex like ``.*8\\D*1\\D*2.*`` for ``=~`` full-match use,
        or empty string when there are no digits.
    """
    if not digits:
        return ""
    return ".*" + r"\D*".join(digits) + ".*"


def build_search_cypher() -> str:
    """Return the single batched, permission-scoped search query.

    Binds ``$sketch_ids`` (accessible sketches only), ``$q``
    (lowercase query), ``$phone_regex`` (may be empty), ``$skip_keys``
    and ``$fetch_limit``. Soft-deleted nodes are excluded in-query.

    Returns:
        Cypher query string.
    """
    return """
    MATCH (n)
    WHERE n.sketch_id IN $sketch_ids
      AND n.deleted_at IS NULL
      AND (
        toLower(coalesce(n.nodeLabel, '')) CONTAINS $q
        OR any(k IN keys(n) WHERE NOT k IN $skip_keys
               AND (n[k] IS :: STRING OR n[k] IS :: INTEGER
                    OR n[k] IS :: FLOAT)
               AND toLower(toString(n[k])) CONTAINS $q)
        OR ($phone_regex <> '' AND any(k IN keys(n)
               WHERE NOT k IN $skip_keys AND n[k] IS :: STRING
               AND n[k] =~ $phone_regex))
        OR ($phone_regex <> '' AND coalesce(n.nodeLabel, '') =~ $phone_regex)
      )
    RETURN n.sketch_id AS sketch_id, elementId(n) AS element_id,
           labels(n) AS labels, properties(n) AS data
    LIMIT $fetch_limit
    """


def fulltext_index_statements(
    labels: Any = FULLTEXT_LABELS,
    properties: Any = FULLTEXT_PROPERTIES,
) -> List[str]:
    """Idempotent fulltext-index DDL, one index per node label.

    Args:
        labels: Neo4j labels to index (validated identifiers).
        properties: Node properties to index.

    Returns:
        ``CREATE FULLTEXT INDEX ... IF NOT EXISTS`` statements.
        Safe to run repeatedly / at startup.

    Raises:
        ValueError: On a label/property that is not a plain
            identifier (DDL cannot bind parameters).
    """
    statements = []
    for label in labels:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", str(label)):
            raise ValueError(f"invalid label for DDL: {label!r}")
        for prop in properties:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]*", str(prop)):
                raise ValueError(f"invalid property for DDL: {prop!r}")
        props = ", ".join(f"n.`{p}`" for p in properties)
        statements.append(
            f"CREATE FULLTEXT INDEX flowsint_search_{str(label).lower()} "
            f"IF NOT EXISTS FOR (n:{label}) ON EACH [{props}]"
        )
    return statements


def ensure_fulltext_indexes(query_runner: Callable[..., Any]) -> List[str]:
    """Create fulltext indexes best-effort; CONTAINS is the fallback.

    Args:
        query_runner: Callable(cypher, params) executing a statement.

    Returns:
        Statements that executed without error. Failures are
        swallowed per-statement: search keeps working via the
        CONTAINS query whether or not indexes exist.
    """
    done = []
    for statement in fulltext_index_statements():
        try:
            query_runner(statement, {})
            done.append(statement)
        except Exception:  # noqa: BLE001 - index is an optimization
            continue
    return done


def normalize_search_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one batched-Cypher row to the scored node shape.

    Args:
        row: ``{sketch_id, element_id, labels, data}`` from Cypher.

    Returns:
        Node dict ``{uuid, element_id, label, type, props}`` with
        ``nodeProperties.`` prefixes stripped from prop keys.
    """
    data = dict(row.get("data") or {})
    props: Dict[str, Any] = {}
    for key, value in data.items():
        if key.startswith("nodeMetadata."):
            continue
        if not key.startswith("nodeProperties."):
            props[key] = value
    for key, value in data.items():
        if key.startswith("nodeProperties."):
            props[key[len("nodeProperties."):]] = value
    labels = row.get("labels") or []
    return {
        "uuid": data.get("uuid") or row.get("element_id"),
        "element_id": row.get("element_id"),
        "label": data.get("nodeLabel") or props.get("full_name") or "",
        "type": data.get("nodeType") or (labels[0] if labels else ""),
        "props": props,
        "sketch_id": row.get("sketch_id") or data.get("sketch_id"),
    }


class GlobalSearchService(BaseService):
    """Search entities across all investigations the user can read."""

    def __init__(
        self,
        db: Session,
        investigation_repo: InvestigationRepository,
        sketch_repo: SketchRepository,
        graph_service_factory: Optional[Callable[..., Any]] = None,
        query_runner: Optional[Callable[..., Any]] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._investigation_repo = investigation_repo
        self._sketch_repo = sketch_repo
        self._graph_service_factory = graph_service_factory
        self._query_runner = query_runner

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


    def _run_cypher(self, cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Execute Cypher via the injected runner or the repository.

        Args:
            cypher: Query string.
            params: Bound parameters.

        Returns:
            Result rows as dicts.
        """
        if self._query_runner is not None:
            return list(self._query_runner(cypher, params) or [])
        from ..graph import Neo4jGraphRepository

        return Neo4jGraphRepository().query(cypher, params) or []

    def _batched_search(
        self,
        sketch_meta: List[Dict[str, Any]],
        q: str,
        limit: int,
    ) -> Dict[str, Any]:
        """One-query search over all accessible sketches.

        Args:
            sketch_meta: Accessible sketches with investigation info.
            q: Trimmed query.
            limit: Maximum total results.

        Returns:
            Same shape as :meth:`search`. Raises on Cypher failure
            so the caller can fall back to hydration.
        """
        sketch_ids = [m["sketch_id"] for m in sketch_meta]
        q_digits = _digits(q)
        fetch_limit = min(2000, max(200, limit * 10))
        rows = self._run_cypher(build_search_cypher(), {
            "sketch_ids": sketch_ids,
            "q": q.lower(),
            "phone_regex": phone_digit_regex(q_digits) if len(q_digits) >= 4 else "",
            "skip_keys": _CYPHER_SKIP_KEYS,
            "fetch_limit": fetch_limit,
        })
        meta_by_sketch = {m["sketch_id"]: m for m in sketch_meta}
        nodes_by_sketch: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            node = normalize_search_row(row)
            sid = str(node.get("sketch_id") or "")
            if sid not in meta_by_sketch:
                continue  # defense in depth: never leak out-of-scope rows
            nodes_by_sketch.setdefault(sid, []).append(node)
        groups: List[Dict[str, Any]] = []
        total = 0
        for meta in sketch_meta:
            if total >= limit:
                break
            nodes = nodes_by_sketch.get(meta["sketch_id"], [])
            if not nodes:
                continue
            results = search_nodes_in_graph(
                nodes, q, limit=min(MAX_RESULTS_PER_SKETCH, limit - total)
            )
            if not results:
                continue
            total += len(results)
            groups.append({
                "investigation_id": meta["investigation_id"],
                "investigation_title": meta["investigation_title"],
                "sketch_id": meta["sketch_id"],
                "sketch_title": meta["sketch_title"],
                "results": results,
            })
        return {
            "query": q,
            "groups": groups,
            "total": total,
            "sketches_scanned": len(sketch_meta),
            "truncated": len(rows) >= fetch_limit or total >= limit,
        }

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
        sketch_meta: List[Dict[str, Any]] = []
        for investigation in investigations:
            for sketch in self._sketch_repo.get_by_investigation(investigation.id):
                if len(sketch_meta) >= MAX_SKETCHES_SCANNED:
                    break
                sketch_meta.append({
                    "investigation_id": str(investigation.id),
                    "investigation_title": getattr(investigation, "title", None),
                    "sketch_id": str(sketch.id),
                    "sketch_title": getattr(sketch, "title", None),
                })
        if sketch_meta and (self._query_runner is not None or self._graph_service_factory is None):
            try:
                return self._batched_search(sketch_meta, q, limit)
            except Exception:  # noqa: BLE001 - fall back to hydration
                pass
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
