"""Shared graph helpers for Location imagery enrichers.

The Bird's Eye (T164) and historic-satellite (T166) enrichers
need the same sketch-graph plumbing as location_to_imagery:
match an input Location to its graph node, read which imagery
already exists, resolve the storage uuid, and geocode inline
when coordinates are missing. Kept here so the two new
enrichers stay thin and location_to_imagery is untouched.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from flowsint_core.core.logger import Logger
from flowsint_types import Location

from flowsint_enrichers.geocoding import geocode_address
from flowsint_enrichers.location.location_to_geocode import (
    LocationToGeocodeEnricher,
)
from flowsint_enrichers.report_builder import normalize_graph


def graph_context(enricher: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
    """Normalized (nodes, edges, element-id → uuid) for the sketch."""
    if not enricher._graph_service:
        return [], [], {}
    try:
        graph = enricher._graph_service.get_sketch_graph()
        nodes, edges = normalize_graph(graph)
        uuid_by_id: Dict[str, str] = {}
        raw_nodes = (
            graph.get("nodes") if isinstance(graph, dict)
            else getattr(graph, "nodes", [])
        )
        for raw in raw_nodes or []:
            if isinstance(raw, dict):
                element_id = raw.get("id") or raw.get("element_id")
                uuid = raw.get("uuid")
            else:
                element_id = getattr(raw, "id", None)
                uuid = getattr(raw, "uuid", None)
            if element_id and uuid:
                uuid_by_id[str(element_id)] = str(uuid)
        return nodes, edges, uuid_by_id
    except Exception as exc:  # noqa: BLE001
        Logger.error(
            enricher.sketch_id,
            {"message": f"[Imagery] graph read failed: {exc}"},
        )
        return [], [], {}


def find_location_node(
    nodes: List[Dict[str, Any]], loc: Location
) -> Optional[Dict[str, Any]]:
    """Match an input Location to its graph node."""
    label = (loc.nodeLabel or "").strip().lower()
    address = (loc.address or "").strip().lower()
    city = (loc.city or "").strip().lower()
    for node in nodes:
        if "location" not in node["type"]:
            continue
        props = node["props"]
        node_label = str(props.get("nodeLabel") or "").strip().lower()
        if label and node_label == label:
            return node
        if (
            str(props.get("address") or "").strip().lower() == address
            and str(props.get("city") or "").strip().lower() == city
        ):
            return node
    return None


def location_storage_uuid(
    graph_node: Optional[Dict[str, Any]],
    uuid_by_id: Dict[str, str],
    loc: Location,
) -> str:
    """Storage key for a Location's imagery folder.

    Prefers the graph node uuid; falls back to a label-derived
    key for fresh inputs with no graph node yet.
    """
    uuid = str(
        uuid_by_id.get(str((graph_node or {}).get("id") or ""), "")
        or (graph_node or {}).get("props", {}).get("uuid")
        or getattr(loc, "uuid", "")
        or ""
    )
    if uuid:
        return uuid
    label = loc.nodeLabel or loc.address or "location"
    return (
        "label-" + "".join(
            ch if ch.isalnum() else "-" for ch in label.lower()
        ).strip("-")[:80]
    )


def existing_imagery(
    node: Optional[Dict[str, Any]],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Tuple[Set[str], Set[str]]:
    """(imagery kinds, historic capture dates) already on a Location."""
    if node is None:
        return set(), set()
    by_id = {n["id"]: n for n in nodes}
    kinds: Set[str] = set()
    historic_dates: Set[str] = set()
    for edge in edges:
        if edge["label"] != "HAS_IMAGE" or edge["source"] != node["id"]:
            continue
        props = (by_id.get(edge["target"]) or {}).get("props") or {}
        kind = str(props.get("imagery_kind") or "")
        if kind:
            kinds.add(kind)
        if kind == "historic_satellite" and props.get("capture_date"):
            historic_dates.add(str(props["capture_date"]))
    return kinds, historic_dates


def ensure_coordinates(enricher: Any, loc: Location) -> Optional[str]:
    """Geocode inline when coordinates are missing.

    Returns:
        None when coordinates are available afterwards, else
        the geocode failure reason.
    """
    if loc.latitude is not None and loc.longitude is not None:
        return None
    result, reason = geocode_address(
        loc.address,
        city=loc.city,
        state=getattr(loc, "state", ""),
        zip_code=loc.zip,
        country=loc.country,
    )
    if result is None:
        return reason or "geocoding failed"
    LocationToGeocodeEnricher.apply_geocode(loc, result)
    Logger.info(
        enricher.sketch_id,
        {"message": (
            f"[Imagery] Geocoded {loc.nodeLabel} -> "
            f"({result['latitude']:.6f}, {result['longitude']:.6f}) "
            f"via {result['source']}"
        )},
    )
    return None


def truthy(value: Any) -> bool:
    """Parse a params-schema string flag ("true"/"1"/"yes")."""
    return str(value or "").strip().lower() in {"true", "1", "yes"}
