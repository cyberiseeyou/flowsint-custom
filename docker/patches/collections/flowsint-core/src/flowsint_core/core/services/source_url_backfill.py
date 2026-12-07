"""Backfill node source URLs from existing record Documents (Track I1).

Sketches built before source-URL persistence carry the record
URL only on their record Documents (``source_url``, or a
``detail_url``/``record_url`` inside the description JSON).
This backfill derives per-node URL properties from those
Documents so direct-fetch works on old sketches without
re-running enrichers (H1 settles executed pairs; a backfill
is a data migration, not a re-run).

The derivation is a pure function over normalized graph dicts
(nodes: ``{id, type, props}``; edges: ``{source, target,
label}``) so it is unit-testable without Neo4j. It is
idempotent: URLs union through
:func:`flowsint_core.core.source_url.attach_source_url`, and
a node appears in the update set only when its URL properties
actually change, so re-running writes nothing.

Rules:

* A Document's record URL is its description-JSON
  ``record_url``/``detail_url`` when present, else its
  ``source_url`` prop. Search URLs (``/search``, ``query=``)
  are never treated as record URLs.
* ``HAS_RECORD`` / ``HAS_MEMORIAL`` / ``HAS_OBITUARY`` /
  ``HAS_REPUTATION`` edges make the edge source (the subject)
  the record's owner: the URL attaches as its own record for
  the owning enricher.
* ``DOCUMENTS`` edges (Document -> CourtCase) attach the URL
  to the case as its own record.
* CourtCase ``url`` props and legacy Individual ``tps_url``
  props attach directly.
* The owning enricher comes from the Document's source
  (``sources`` prop or ``author``), falling back to a host
  match against the known source hosts.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from flowsint_core.core.source_url import (
    ENRICHER_BY_SOURCE,
    SOURCE_HOSTS,
    attach_source_url,
    normalize_source_url,
    url_matches_source,
)

# Edge labels meaning "this Document is the source node's record".
_RECORD_EDGE_LABELS = {
    "HAS_RECORD",
    "HAS_MEMORIAL",
    "HAS_OBITUARY",
    "HAS_REPUTATION",
}

_SEARCH_MARKERS = ("/search", "query=", "?q=", "search?")


def _is_search_url(url: str) -> bool:
    """True when a URL is a search-results page, not a record."""
    lowered = url.lower()
    return any(marker in lowered for marker in _SEARCH_MARKERS)


def _description_record_url(description: Any) -> Optional[str]:
    """Record URL from a Document description JSON, if present."""
    if not isinstance(description, str) or not description.strip():
        return None
    try:
        parsed = json.loads(description)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    for key in ("record_url", "detail_url", "profile_url", "url"):
        url = normalize_source_url(parsed.get(key))
        if url:
            return url
    return None


def _document_record_url(props: Dict[str, Any]) -> Optional[str]:
    """Canonical record URL carried by a Document's props."""
    url = _description_record_url(props.get("description"))
    if url and not _is_search_url(url):
        return url
    url = normalize_source_url(props.get("source_url"))
    if url and not _is_search_url(url):
        return url
    return None


def _source_of(props: Dict[str, Any], url: str) -> Optional[str]:
    """Source id for a Document: its sources/author, else host."""
    sources = props.get("sources")
    if isinstance(sources, (list, tuple)):
        for entry in sources:
            if isinstance(entry, str) and entry.strip():
                return entry.strip()
    elif isinstance(sources, str) and sources.strip():
        return sources.strip()
    author = props.get("author")
    if isinstance(author, str) and author.strip():
        return author.strip()
    for source in SOURCE_HOSTS:
        if url_matches_source(url, source):
            return source
    return None


def _enricher_for(source: Optional[str]) -> Optional[str]:
    """Owning enricher name for a source id, when known."""
    if not source:
        return None
    return ENRICHER_BY_SOURCE.get(source, source)


def derive_source_url_updates(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Derive source-URL property updates for a normalized graph.

    Args:
        nodes: Normalized nodes (``{id, type, props}``).
        edges: Normalized edges (``{source, target, label}``).

    Returns:
        ``(updates, report)`` where ``updates`` maps node id to
        the URL property dict to write (only changed nodes),
        and ``report`` counts what was derived and skipped.
    """
    by_id: Dict[str, Dict[str, Any]] = {}
    for node in nodes:
        node_id = str(
            node.get("id") or node.get("uuid") or node.get("element_id") or ""
        )
        if node_id:
            by_id[node_id] = node

    working: Dict[str, Dict[str, Any]] = {
        node_id: dict(node.get("props") or {})
        for node_id, node in by_id.items()
    }
    report: Dict[str, Any] = {
        "documents_with_record_url": 0,
        "documents_skipped_search_url": 0,
        "edges_applied": 0,
        "direct_props_applied": 0,
        "by_source": {},
    }

    def _apply(
        node_id: str,
        url: str,
        source: Optional[str],
        own_record: bool = True,
    ) -> None:
        props = working.get(node_id)
        if props is None:
            return
        attach_source_url(
            props,
            url,
            enricher=_enricher_for(source),
            source=source,
            own_record=own_record,
        )
        key = source or "unknown"
        report["by_source"][key] = report["by_source"].get(key, 0) + 1

    # Document-carried record URLs, keyed by document id.
    doc_urls: Dict[str, Tuple[str, Optional[str]]] = {}
    for node_id, node in by_id.items():
        if "document" not in str(node.get("type") or "").lower():
            continue
        props = node.get("props") or {}
        url = _document_record_url(props)
        if url:
            doc_urls[node_id] = (url, _source_of(props, url))
            report["documents_with_record_url"] += 1
        elif normalize_source_url(props.get("source_url")):
            report["documents_skipped_search_url"] += 1

    for edge in edges:
        label = str(edge.get("label") or "").upper()
        source_id = str(edge.get("source") or "")
        target_id = str(edge.get("target") or "")
        if label in _RECORD_EDGE_LABELS and target_id in doc_urls:
            url, source = doc_urls[target_id]
            _apply(source_id, url, source, own_record=True)
            report["edges_applied"] += 1
        elif label == "DOCUMENTS" and source_id in doc_urls:
            url, source = doc_urls[source_id]
            _apply(target_id, url, source, own_record=True)
            report["edges_applied"] += 1

    # Direct props already on nodes (CourtCase url, legacy tps_url).
    for node_id, node in by_id.items():
        props = node.get("props") or {}
        ntype = str(node.get("type") or "").lower()
        if "courtcase" in ntype or "court_case" in ntype:
            url = normalize_source_url(props.get("url"))
            if url and not _is_search_url(url):
                _apply(node_id, url, _source_of(props, url))
                report["direct_props_applied"] += 1
        tps_url = normalize_source_url(props.get("tps_url"))
        if tps_url:
            _apply(node_id, tps_url, "truepeoplesearch")
            report["direct_props_applied"] += 1

    updates: Dict[str, Dict[str, Any]] = {}
    url_keys = (
        "source_url",
        "source_urls",
        "source_url_by_enricher",
        "source_url_suspect",
        "source_url_suspect_url",
        "source_url_suspect_reason",
        "source_url_suspect_at",
    )
    for node_id, props in working.items():
        original = by_id[node_id].get("props") or {}
        changed = {
            key: props[key]
            for key in url_keys
            if key in props and props.get(key) != original.get(key)
        }
        if changed:
            # update_node addresses nodes by element id; the
            # lineage normalizer keys by uuid, so prefer the
            # element id when the node carries one.
            write_id = str(
                by_id[node_id].get("element_id") or node_id
            )
            updates[write_id] = changed
    report["nodes_updated"] = len(updates)
    return updates, report


def backfill_sketch_source_urls(
    graph_service: Any, dry_run: bool = False
) -> Dict[str, Any]:
    """Run the backfill against one sketch's graph service.

    Reads the sketch graph, derives updates, and writes them
    through ``update_node`` (skipped on ``dry_run``). Returns
    the derivation report plus the node ids written.
    """
    from flowsint_core.core.services.lineage_service import normalize_graph

    graph = graph_service.get_sketch_graph()
    nodes, edges = normalize_graph(graph)
    updates, report = derive_source_url_updates(nodes, edges)
    written: List[str] = []
    if not dry_run:
        for node_id, props in updates.items():
            graph_service.update_node(node_id, props)
            written.append(node_id)
    report["dry_run"] = dry_run
    report["nodes_written"] = written
    return report
