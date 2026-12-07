"""Node property sync: Individual props recomputed from the graph.

An Individual's denormalized properties (``current_address``,
``previous_addresses``, ``phones``, ``emails``, ``usernames``,
``aliases``) go stale the moment enrichment adds Location /
Phone / Email / Username nodes and edges: enrichers write the
graph, but the person's own props keep whatever the last
fan-out happened to set. This module recomputes those props
from the person's linked nodes, edge validity periods, and
observations, so every consumer that reads props (details
panel, dossier, entity resolution, chat summaries) sees the
graph's current truth.

Sync rules:

- **Addresses.** The current address is the Location neighbor
  whose residence period ranks latest: open-ended periods
  (``LIVES_AT`` / ``is_current`` with no ``valid_until``) rank
  above closed ones, then later ``valid_until``, then later
  ``valid_from``, then later collection time; fuller address
  forms break ties. Every other Location neighbor is a past
  address, newest first. Periods come from edge props
  (``valid_from``/``valid_until``/``first_reported``/
  ``last_reported``/``source_reported_at``/``collected_at``).
- **Phones/emails/usernames.** Values come from linked
  identifier nodes, unioned with full values already on the
  person's props and with non-sync observations (a value an
  investigator seeded as a prop, with no node yet, survives).
  Masked values never enter the full lists: sync collects
  them (partial nodes, masked strings in prop lists,
  observations), preserves them as structured
  ``partial_phones``/``partial_emails``, and completes a
  mask into ``completed_partials`` evidence when exactly one
  derived full satisfies it — a standalone resync never
  silently drops masked evidence.
- **Name variants.** ``aliases`` unions every observed name
  form (legal name, preferred name, prior aliases, observed
  full-name forms) except the node's own current full name.
- **Seed protection.** Investigator-seeded identity values are
  never overwritten. When the graph-derived current address
  disagrees with a seeded one, the seeded value stays
  canonical, the derived value lands in
  ``derived_current_address`` / ``derived_place_of_residence``,
  and a ``seed_conflicts`` entry records the disagreement —
  the same treatment enricher writes get in the graph service.
  ``derived_*`` mirrors are written on every sync so the
  graph-derived truth is always inspectable.
- **Provenance.** Every sync writes a ``property_sync`` JSON
  prop: when, by whom, which node/edge each value came from,
  and any seed conflicts raised. Writes happen only when a
  value actually changes, so observation history is not
  churned by no-op syncs.

The compute half is pure functions over normalized graph
dicts (unit-testable without Neo4j); the apply half writes
through the graph service's ``update_node`` seam.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

SYNC_SOURCE = "property_sync"

ADDRESS_EDGE_LABELS = frozenset({"LIVES_AT", "LIVED_AT", "RESIDES_AT"})
PHONE_EDGE_LABELS = frozenset({"HAS_PHONE"})
EMAIL_EDGE_LABELS = frozenset({"HAS_EMAIL"})
USERNAME_EDGE_LABELS = frozenset({"HAS_USERNAME", "HAS_ACCOUNT"})

#: Props sync owns. Canonical writes are seed-guarded where noted.
DERIVED_PROPS = (
    "current_address",
    "place_of_residence",
    "previous_addresses",
    "phones",
    "emails",
    "usernames",
    "aliases",
)

_SEED_SOURCES = {"investigator", "investigatorseed", "investigator_seed"}


def _pi() -> Any:
    """Load the shared partial_identifiers module (fail-soft)."""
    try:
        from flowsint_enrichers import partial_identifiers

        return partial_identifiers
    except Exception:
        try:
            import importlib.util
            import sys
            from pathlib import Path

            here = Path(__file__).resolve()
            candidates = [
                here.parents[5] / "flowsint-enrichers" / "src"
                / "flowsint_enrichers" / "partial_identifiers.py",
                here.parents[2] / "partial_identifiers.py",
            ]
            for path in candidates:
                if path.exists():
                    spec = importlib.util.spec_from_file_location(
                        "flowsint_enrichers.partial_identifiers", path
                    )
                    module = importlib.util.module_from_spec(spec)
                    sys.modules.setdefault(spec.name, module)
                    spec.loader.exec_module(module)  # type: ignore[union-attr]
                    return module
        except Exception:  # noqa: BLE001 - sync degrades, never crashes
            pass
    return None


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _props_of(node: Any) -> Dict[str, Any]:
    """Plain props dict for a GraphNode or normalized dict node."""
    if isinstance(node, dict):
        props = node.get("props")
        if isinstance(props, dict):
            return dict(props)
        raw = node.get("nodeProperties") or {}
        if isinstance(raw, dict):
            return dict(raw)
        if hasattr(raw, "model_dump"):
            return raw.model_dump(mode="json", serialize_as_any=True)
        return {}
    try:
        from ..graph.types import node_props_dict

        return node_props_dict(node)
    except Exception:  # noqa: BLE001
        raw = getattr(node, "nodeProperties", None)
        if hasattr(raw, "model_dump"):
            return raw.model_dump(mode="json", serialize_as_any=True)
        return dict(raw) if isinstance(raw, dict) else {}


def normalize_graph(graph: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Normalize GraphData (or dicts) into plain node/edge dicts.

    Returns:
        (nodes, edges) where nodes carry ``id`` (element id),
        ``uuid``, ``type`` (lowercase), ``label``, ``props``;
        edges carry ``id``, ``uuid``, ``source``, ``target``
        (element ids), ``label``, ``properties``.
    """
    raw_nodes = graph.get("nodes") if isinstance(graph, dict) else getattr(graph, "nodes", [])
    raw_edges = graph.get("edges") if isinstance(graph, dict) else getattr(graph, "edges", [])
    nodes: List[Dict[str, Any]] = []
    for node in raw_nodes or []:
        if isinstance(node, dict):
            nodes.append({
                "id": str(node.get("id") or node.get("element_id") or ""),
                "uuid": str(node.get("uuid") or ""),
                "type": str(node.get("type") or node.get("nodeType") or "").lower(),
                "label": str(node.get("label") or node.get("nodeLabel") or ""),
                "props": _props_of(node),
                "_node": node,
            })
        else:
            nodes.append({
                "id": str(getattr(node, "id", "") or ""),
                "uuid": str(getattr(node, "uuid", "") or ""),
                "type": str(getattr(node, "nodeType", "") or "").lower(),
                "label": str(getattr(node, "nodeLabel", "") or ""),
                "props": _props_of(node),
                "_node": node,
            })
    edges: List[Dict[str, Any]] = []
    for edge in raw_edges or []:
        if isinstance(edge, dict):
            edges.append({
                "id": str(edge.get("id") or ""),
                "uuid": str(edge.get("uuid") or (edge.get("properties") or {}).get("uuid") or ""),
                "source": str(edge.get("source") or ""),
                "target": str(edge.get("target") or ""),
                "label": str(edge.get("label") or edge.get("type") or ""),
                "properties": dict(edge.get("properties") or {}),
            })
        else:
            edges.append({
                "id": str(getattr(edge, "id", "") or ""),
                "uuid": str(getattr(edge, "uuid", "") or ""),
                "source": str(getattr(edge, "source", "") or ""),
                "target": str(getattr(edge, "target", "") or ""),
                "label": str(getattr(edge, "label", "") or ""),
                "properties": dict(getattr(edge, "properties", {}) or {}),
            })
    return nodes, edges


def is_person_node(node: Dict[str, Any]) -> bool:
    """True for Individuals and Individual-derived custom types."""
    if node.get("type") == "individual":
        return True
    return str((node.get("props") or {}).get("custom_base_type") or "").lower() == "individual"


def _month_index(value: Any) -> Optional[int]:
    """Month-precision index (year*12+month) for a date-ish value."""
    text = str(value or "").strip()
    match = re.match(r"^(\d{4})(?:[-/](\d{1,2}))?", text)
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2) or 1)
    if not 1 <= month <= 12:
        month = 1
    return year * 12 + month


def _edge_period(edge: Dict[str, Any]) -> Tuple[Optional[int], Optional[int], bool]:
    """(start_index, end_index, open_ended) for an address edge."""
    props = edge.get("properties") or {}
    start = _month_index(
        props.get("valid_from") or props.get("first_reported")
        or props.get("reported_from") or props.get("start_date")
    )
    end = _month_index(
        props.get("valid_until") or props.get("last_reported")
        or props.get("reported_until") or props.get("end_date")
    )
    is_current = (
        str(edge.get("label") or "").upper() == "LIVES_AT"
        or props.get("is_current") in (True, "true", "True", 1)
    )
    open_ended = end is None and is_current
    if start is None:
        start = _month_index(props.get("source_reported_at") or props.get("collected_at"))
    return start, end, open_ended


def _address_rank(edge: Dict[str, Any], components: Optional[Dict[str, Any]]) -> Tuple:
    """Sort key ranking residence edges, latest period first."""
    start, end, open_ended = _edge_period(edge)
    pi = _pi()
    fullness = pi.address_fullness(components) if (pi and components) else 0.0
    collected = _month_index((edge.get("properties") or {}).get("collected_at")) or 0
    return (
        1 if open_ended else 0,
        end if end is not None else (start or 0),
        start or 0,
        collected,
        fullness,
    )


def _location_dict(node: Dict[str, Any], edge: Dict[str, Any]) -> Dict[str, Any]:
    """Address dict for current/previous props from a Location node."""
    props = node.get("props") or {}
    edge_props = edge.get("properties") or {}
    return {
        "address": str(props.get("address") or props.get("street") or ""),
        "city": str(props.get("city") or ""),
        "state": str(props.get("state") or ""),
        "zip": str(props.get("zip") or ""),
        "country": str(props.get("country") or "US"),
        "valid_from": edge_props.get("valid_from") or props.get("valid_from"),
        "valid_until": edge_props.get("valid_until") or props.get("valid_until"),
        "location_uuid": node.get("uuid") or "",
        "address_partial": props.get("address_partial") in (True, "true", "True"),
    }


def _format_address_text(addr: Dict[str, Any]) -> str:
    """One-line text for an address dict (seed-conflict comparison)."""
    pi = _pi()
    if pi is not None:
        components = pi.parse_address_components(addr)
        if components:
            return pi.format_address(components)
    bits = [str(addr.get("address") or addr.get("street") or ""),
            str(addr.get("city") or ""),
            " ".join(x for x in (str(addr.get("state") or ""), str(addr.get("zip") or "")) if x)]
    return ", ".join(b for b in bits if b)


def _addresses_agree(a: Any, b: Any) -> bool:
    """True when two address values denote the same address."""
    pi = _pi()
    if pi is None:
        return _format_address_text(a if isinstance(a, dict) else {"address": a}).lower() == \
            _format_address_text(b if isinstance(b, dict) else {"address": b}).lower()
    comp_a = pi.parse_address_components(a)
    comp_b = pi.parse_address_components(b)
    if not comp_a or not comp_b:
        return False
    if comp_a.get("complete") and comp_b.get("complete"):
        return pi.addresses_equivalent(comp_a, comp_b)
    check = pi.address_partial_check(
        comp_a if not comp_a.get("complete") else comp_b,
        comp_b if comp_b.get("complete") else comp_a,
    )
    return check["verdict"] == "consistent"


def _identifier_values(value: Any, attr: str) -> List[str]:
    """Flatten identifier props (strings, objects, dicts) to strings."""
    out: List[str] = []
    if value is None:
        return out
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return _identifier_values(parsed, attr)
            except (ValueError, TypeError):
                pass
        return [text] if text else []
    if isinstance(value, dict):
        inner = value.get(attr) or value.get("value") or value.get("number") or value.get("email")
        return [str(inner)] if inner else []
    if isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_identifier_values(item, attr))
        return out
    inner = getattr(value, attr, None)
    return [str(inner)] if inner else []


def _is_seeded(props: Dict[str, Any]) -> bool:
    """True when the node carries investigator-seed provenance."""
    sources = props.get("sources")
    values = set()
    if isinstance(sources, (list, tuple)):
        values.update(str(s).lower() for s in sources if s)
    if props.get("source"):
        values.add(str(props.get("source")).lower())
    if values & _SEED_SOURCES:
        return True
    return bool(props.get("seed_anchors"))


def _seeded_current_address(props: Dict[str, Any]) -> Optional[Any]:
    """The investigator-seeded current address value, if any.

    The graph service protects ``current_address`` on seeded
    nodes at write time, so on a seeded node the stored prop
    IS the seed value. Seed anchors' first known address is
    the fallback when no prop was stored.
    """
    if not _is_seeded(props):
        return None
    current = props.get("current_address")
    if current not in (None, "", {}, []):
        return current
    anchors = props.get("seed_anchors")
    if isinstance(anchors, str):
        try:
            anchors = json.loads(anchors)
        except ValueError:
            anchors = {}
    if isinstance(anchors, dict):
        known = anchors.get("known_addresses") or []
        if isinstance(known, list) and known:
            return known[0]
    known = props.get("known_addresses")
    if isinstance(known, str):
        try:
            known = json.loads(known)
        except ValueError:
            known = []
    if isinstance(known, list) and known:
        return known[0]
    return None


def _observation_values(
    observations: Sequence[Dict[str, Any]], names: Sequence[str]
) -> List[Tuple[str, Dict[str, Any]]]:
    """(value, observation) pairs for the named observed properties.

    Sync's own observations are excluded: derived props are
    outputs, and feeding them back as inputs would make stale
    values immortal after their nodes are removed.
    """
    out: List[Tuple[str, Dict[str, Any]]] = []
    for obs in observations or []:
        if str(obs.get("source") or "") == SYNC_SOURCE:
            continue
        if str(obs.get("property_name") or "") not in names:
            continue
        for value in _identifier_values(obs.get("value"), "value"):
            out.append((value, obs))
    return out


def compute_derived_props(
    person: Dict[str, Any],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    observations: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute one person's derived props from the graph (pure).

    Args:
        person: Normalized person node dict.
        nodes: All normalized sketch nodes.
        edges: All normalized sketch edges.
        observations: Observation dicts for this person
            (property_name/value/source), optional.

    Returns:
        Dict with ``derived`` (canonical prop values),
        ``provenance`` (per-field basis), ``seed_conflicts``
        (new conflicts to append), and ``has_graph_addresses``.
    """
    pi = _pi()
    props = person.get("props") or {}
    by_id = {n["id"]: n for n in nodes if n.get("id")}
    person_id = person.get("id")

    address_links: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    phone_links: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    email_links: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    username_links: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for edge in edges:
        if edge.get("source") == person_id:
            other = by_id.get(edge.get("target") or "")
        elif edge.get("target") == person_id:
            other = by_id.get(edge.get("source") or "")
        else:
            continue
        if not other:
            continue
        label = str(edge.get("label") or "").upper()
        otype = str(other.get("type") or "")
        # Addresses require a residence edge: a Location linked
        # by OWNS (Beacon parcel) or MENTIONED_IN is not where
        # the person lives and must never become current_address.
        if label in ADDRESS_EDGE_LABELS and otype == "location":
            address_links.append((other, edge))
        elif label in PHONE_EDGE_LABELS or otype == "phone":
            phone_links.append((other, edge))
        elif label in EMAIL_EDGE_LABELS or otype == "email":
            email_links.append((other, edge))
        elif label in USERNAME_EDGE_LABELS or otype in ("username", "socialaccount"):
            username_links.append((other, edge))

    provenance: Dict[str, Any] = {}
    derived: Dict[str, Any] = {}

    # --- Addresses: current by latest period, rest past. ---
    # One Location can carry several residence edges (LIVES_AT
    # now + LIVED_AT earlier, or edges transferred by a merge).
    # Group by Location: rank by the best edge, display the
    # unioned period (earliest start, open-ended wins).
    grouped: Dict[str, Tuple[Dict[str, Any], List[Dict[str, Any]]]] = {}
    for loc_node, edge in address_links:
        key = str(loc_node.get("id") or loc_node.get("uuid") or "")
        grouped.setdefault(key, (loc_node, []))[1].append(edge)
    ranked: List[Tuple[Tuple, Dict[str, Any], Dict[str, Any]]] = []
    for loc_node, loc_edges in grouped.values():
        components = (
            pi.address_components_from_props(loc_node.get("props") or {})
            if pi is not None else None
        )
        best_edge = max(loc_edges, key=lambda e: _address_rank(e, components))
        merged_edge = dict(best_edge)
        merged_props = dict(best_edge.get("properties") or {})
        starts = [
            _edge_period(e)[0] for e in loc_edges if _edge_period(e)[0] is not None
        ]
        ends = [
            _edge_period(e)[1] for e in loc_edges if _edge_period(e)[1] is not None
        ]
        any_open = any(_edge_period(e)[2] for e in loc_edges)
        if starts:
            earliest = min(
                loc_edges,
                key=lambda e: _edge_period(e)[0] if _edge_period(e)[0] is not None else 10**9,
            )
            merged_props["valid_from"] = (
                (earliest.get("properties") or {}).get("valid_from")
                or merged_props.get("valid_from")
            )
        if any_open:
            merged_props["valid_until"] = None
        elif ends:
            latest = max(
                loc_edges,
                key=lambda e: _edge_period(e)[1] or 0,
            )
            merged_props["valid_until"] = (
                (latest.get("properties") or {}).get("valid_until")
                or merged_props.get("valid_until")
            )
        merged_edge["properties"] = merged_props
        ranked.append((_address_rank(best_edge, components), loc_node, merged_edge))
    ranked.sort(key=lambda item: item[0], reverse=True)
    has_graph_addresses = bool(ranked)
    if ranked:
        _rank, current_node, current_edge = ranked[0]
        current = _location_dict(current_node, current_edge)
        derived["current_address"] = current
        derived["place_of_residence"] = ", ".join(
            b for b in (current["city"], current["state"]) if b
        )
        derived["previous_addresses"] = [
            _location_dict(loc_node, edge) for _r, loc_node, edge in ranked[1:]
        ]
        provenance["current_address"] = {
            "location_uuid": current_node.get("uuid") or "",
            "edge_label": current_edge.get("label"),
            "valid_from": current.get("valid_from"),
            "valid_until": current.get("valid_until"),
            "sources": _source_list(current_node, current_edge),
        }
        provenance["previous_addresses"] = [
            {
                "location_uuid": loc_node.get("uuid") or "",
                "edge_label": edge.get("label"),
                "valid_from": (edge.get("properties") or {}).get("valid_from"),
                "valid_until": (edge.get("properties") or {}).get("valid_until"),
            }
            for _r, loc_node, edge in ranked[1:]
        ]

    # --- Phones: graph nodes + prop/observation fulls. ---
    # Masked values encountered anywhere (partial nodes, masked
    # strings in the full lists, observations) are collected and
    # preserved as structured partials below: a standalone resync
    # must never silently drop masked evidence just because it
    # recomputes the full lists.
    masked_phones: List[Dict[str, Any]] = []
    masked_emails: List[Dict[str, Any]] = []
    phone_entries: Dict[str, Dict[str, Any]] = {}
    for phone_node, edge in phone_links:
        raw = _first_value(phone_node.get("props") or {}, ("number", "phone", "value"))
        digits = pi.normalize_phone_digits(raw) if pi is not None else re.sub(r"\D", "", str(raw or ""))
        if len(digits) != 10:
            if pi is not None:
                parsed = pi.parse_partial_phone(raw)
                if parsed is not None and not parsed.get("complete"):
                    masked_phones.append(parsed)
            continue
        edge_props = edge.get("properties") or {}
        phone_entries[digits] = {
            "value": digits,
            "node_uuid": phone_node.get("uuid") or "",
            "possible_primary": edge_props.get("possible_primary") in (True, "true", "True"),
            "last_reported": edge_props.get("last_reported"),
            "sources": _source_list(phone_node, edge),
        }
    for raw in _identifier_values(props.get("phones"), "number") + \
            _identifier_values(props.get("phone_numbers"), "number"):
        digits = pi.normalize_phone_digits(raw) if pi is not None else ""
        if len(digits) == 10 and digits not in phone_entries:
            phone_entries[digits] = {"value": digits, "node_uuid": "",
                                     "possible_primary": False,
                                     "last_reported": None, "sources": ["node_props"]}
        elif pi is not None:
            parsed = pi.parse_partial_phone(raw)
            if parsed is not None and not parsed.get("complete"):
                masked_phones.append(parsed)
    for raw, obs in _observation_values(observations or [], ("phones", "phone_numbers", "phone")):
        digits = pi.normalize_phone_digits(raw) if pi is not None else ""
        if len(digits) == 10 and digits not in phone_entries:
            phone_entries[digits] = {"value": digits, "node_uuid": "",
                                     "possible_primary": False,
                                     "last_reported": None,
                                     "sources": [str(obs.get("source") or "observation")]}
        elif pi is not None:
            parsed = pi.parse_partial_phone(raw)
            if parsed is not None and not parsed.get("complete"):
                masked_phones.append(parsed)
    ordered_phones = sorted(
        phone_entries.values(),
        key=lambda e: (
            0 if e["possible_primary"] else 1,
            -(_month_index(e.get("last_reported")) or 0),
            e["value"],
        ),
    )
    derived["phones"] = [e["value"] for e in ordered_phones]
    provenance["phones"] = ordered_phones

    # --- Emails. ---
    email_entries: Dict[str, Dict[str, Any]] = {}
    for email_node, edge in email_links:
        raw = _first_value(email_node.get("props") or {}, ("email", "value", "address"))
        email = str(raw or "").strip().lower()
        if not email or "@" not in email:
            continue
        if pi is not None:
            parsed = pi.parse_partial_email(email)
            if parsed is not None and not parsed.get("complete"):
                masked_emails.append(parsed)
                continue
        email_entries[email] = {
            "value": email,
            "node_uuid": email_node.get("uuid") or "",
            "sources": _source_list(email_node, edge),
        }
    for raw in _identifier_values(props.get("emails"), "email") + \
            _identifier_values(props.get("email_addresses"), "email"):
        email = str(raw or "").strip().lower()
        if email and "@" in email and email not in email_entries:
            if pi is not None:
                parsed = pi.parse_partial_email(email)
                if parsed is not None and not parsed.get("complete"):
                    masked_emails.append(parsed)
                    continue
            email_entries[email] = {"value": email, "node_uuid": "",
                                    "sources": ["node_props"]}
    for raw, obs in _observation_values(observations or [], ("emails", "email_addresses", "email")):
        email = str(raw or "").strip().lower()
        if email and "@" in email and email not in email_entries:
            if pi is not None:
                parsed = pi.parse_partial_email(email)
                if parsed is not None and not parsed.get("complete"):
                    masked_emails.append(parsed)
                    continue
            email_entries[email] = {"value": email, "node_uuid": "",
                                    "sources": [str(obs.get("source") or "observation")]}
    derived["emails"] = sorted(email_entries.keys())
    provenance["emails"] = [email_entries[k] for k in derived["emails"]]

    # --- Masked values: preserve as partials, complete when a
    # unique derived full satisfies the mask. Ambiguous masks
    # (2+ consistent fulls) stay partial — never guessed. ---
    new_completions: List[Dict[str, Any]] = []
    if pi is not None:
        existing_pp, existing_pe = pi.partials_from_props(props)
        merged_pp = pi.merge_phone_partials(
            existing_pp, masked_phones, SYNC_SOURCE, _now_iso()
        )
        merged_pe = pi.merge_email_partials(
            existing_pe, masked_emails, SYNC_SOURCE, _now_iso()
        )
        remaining_pp: List[Dict[str, Any]] = []
        for partial in merged_pp:
            consistent = [
                d for d in derived["phones"]
                if pi.phone_partial_check(partial, d)["verdict"] == "consistent"
            ]
            if len(consistent) == 1:
                record = pi.complete_phone_partial(partial, consistent[0], SYNC_SOURCE)
                if record:
                    record["completed_at"] = _now_iso()
                    new_completions.append(record)
                    continue
            remaining_pp.append(partial)
        remaining_pe: List[Dict[str, Any]] = []
        for partial in merged_pe:
            consistent = [
                e for e in derived["emails"]
                if pi.email_partial_check(partial, e)["verdict"] == "consistent"
            ]
            if len(consistent) == 1:
                record = pi.complete_email_partial(partial, consistent[0], SYNC_SOURCE)
                if record:
                    record["completed_at"] = _now_iso()
                    new_completions.append(record)
                    continue
            remaining_pe.append(partial)
        derived["partial_phones"] = remaining_pp
        derived["partial_emails"] = remaining_pe
        provenance["partial_phones"] = [
            {"raw": p.get("raw"), "visible_digits": p.get("visible_digits")}
            for p in remaining_pp
        ]
        provenance["partial_emails"] = [
            {"raw": p.get("raw")} for p in remaining_pe
        ]
        if new_completions:
            provenance["partial_completions"] = new_completions
    derived["new_completions"] = new_completions

    # --- Usernames. ---
    username_entries: Dict[str, Dict[str, Any]] = {}
    for user_node, edge in username_links:
        raw = _first_value(
            user_node.get("props") or {},
            ("username", "value", "handle", "account_name"),
        )
        name = str(raw or "").strip()
        if not name:
            continue
        username_entries.setdefault(name.lower(), {
            "value": name,
            "node_uuid": user_node.get("uuid") or "",
            "sources": _source_list(user_node, edge),
        })
    for raw in _identifier_values(props.get("usernames"), "username"):
        name = str(raw or "").strip()
        if name:
            username_entries.setdefault(name.lower(), {
                "value": name, "node_uuid": "", "sources": ["node_props"],
            })
    for raw, obs in _observation_values(observations or [], ("usernames", "username")):
        name = str(raw or "").strip()
        if name:
            username_entries.setdefault(name.lower(), {
                "value": name, "node_uuid": "",
                "sources": [str(obs.get("source") or "observation")],
            })
    derived["usernames"] = [username_entries[k]["value"] for k in sorted(username_entries)]
    provenance["usernames"] = [username_entries[k] for k in sorted(username_entries)]

    # --- Name variants (aliases union, own full name excluded). ---
    full_name = str(props.get("full_name") or "").strip()
    variant_entries: Dict[str, Dict[str, Any]] = {}
    redundant_aliases: List[str] = []

    def _add_variant(value: Any, basis: str) -> None:
        name = re.sub(r"\s+", " ", str(value or "")).strip()
        if not name:
            return
        if name.lower() == full_name.lower():
            # Alias merely restating the full name: dropped from
            # the canonical list, recorded in provenance so the
            # removal is auditable, never silent.
            if name not in redundant_aliases:
                redundant_aliases.append(name)
            return
        variant_entries.setdefault(name.lower(), {"value": name, "basis": basis})

    for alias in _identifier_values(props.get("aliases"), "value"):
        _add_variant(alias, "existing_alias")
    _add_variant(props.get("legal_name"), "legal_name")
    _add_variant(props.get("preferred_name"), "preferred_name")
    for raw, _obs in _observation_values(
        observations or [], ("full_name", "legal_name", "preferred_name", "aliases")
    ):
        _add_variant(raw, "observation")
    derived["aliases"] = [variant_entries[k]["value"] for k in sorted(variant_entries)]
    provenance["aliases"] = [variant_entries[k] for k in sorted(variant_entries)]
    if redundant_aliases:
        provenance["aliases_removed_redundant"] = redundant_aliases

    # --- Seed guard for the current address. ---
    seed_conflicts: List[Dict[str, Any]] = []
    seeded_current = _seeded_current_address(props)
    if seeded_current is not None and derived.get("current_address"):
        if not _addresses_agree(seeded_current, derived["current_address"]):
            seed_conflicts.append({
                "field": "current_address",
                "seed_value": _format_address_text(
                    seeded_current if isinstance(seeded_current, dict)
                    else {"address": seeded_current}
                )[:500],
                "incoming_value": _format_address_text(derived["current_address"])[:500],
                "source": SYNC_SOURCE,
                "at": _now_iso(),
            })
    return {
        "derived": derived,
        "provenance": provenance,
        "seed_conflicts": seed_conflicts,
        "has_graph_addresses": has_graph_addresses,
    }


def _first_value(props: Dict[str, Any], keys: Sequence[str]) -> Any:
    """First non-empty prop value among keys."""
    for key in keys:
        value = props.get(key)
        if value not in (None, ""):
            return value
    return None


def _source_list(node: Dict[str, Any], edge: Dict[str, Any]) -> List[str]:
    """Distinct source tags from a node + edge provenance."""
    out: List[str] = []
    for holder in ((node.get("props") or {}), (edge.get("properties") or {})):
        sources = holder.get("sources")
        if isinstance(sources, (list, tuple)):
            out.extend(str(s) for s in sources if s)
        if holder.get("source"):
            out.append(str(holder.get("source")))
    seen: List[str] = []
    for item in out:
        if item not in seen:
            seen.append(item)
    return seen


def _values_equal(a: Any, b: Any) -> bool:
    """Deep-compare prop values via canonical JSON text."""
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(
        b, sort_keys=True, default=str
    )


def sync_person_props(
    graph_service: Any,
    person: Dict[str, Any],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    observations: Optional[Sequence[Dict[str, Any]]] = None,
    actor: str = SYNC_SOURCE,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Recompute and write one person's derived props.

    Writes through ``graph_service.update_node`` with the
    ``{"nodeProperties": props}`` shape the review writes use.
    Only changed fields are written (the full props dict rides
    along, as with review writes, so no unrelated prop is
    dropped). Seed-conflicting current addresses keep the
    seeded canonical value; the derived value is mirrored to
    ``derived_current_address`` and a ``seed_conflicts`` entry
    is appended.

    Returns:
        Summary: {person_uuid, changed_fields, seed_conflicts,
        derived} — ``derived`` is the computed canonical set.
    """
    computed = compute_derived_props(person, nodes, edges, observations)
    derived = computed["derived"]
    props = dict(person.get("props") or {})
    new_props = dict(props)
    changed: List[str] = []

    def _set(key: str, value: Any) -> None:
        if not _values_equal(new_props.get(key), value):
            new_props[key] = value
            changed.append(key)

    seed_blocked = bool(computed["seed_conflicts"])
    if computed["has_graph_addresses"]:
        _set("derived_current_address", derived.get("current_address"))
        _set("derived_place_of_residence", derived.get("place_of_residence"))
        _set("derived_previous_addresses", derived.get("previous_addresses"))
        if seed_blocked:
            # Seeded canonical address stands; derived truth is
            # in derived_* + seed_conflicts. Past addresses still
            # sync (they are not seed identity), excluding any
            # entry that restates the seeded current address.
            seeded = _seeded_current_address(props)
            past = [
                entry for entry in (derived.get("previous_addresses") or [])
                if not _addresses_agree(seeded, entry)
            ]
            _set("previous_addresses", past)
        else:
            _set("current_address", derived.get("current_address"))
            _set("place_of_residence", derived.get("place_of_residence"))
            _set("previous_addresses", derived.get("previous_addresses"))
    _set("phones", derived.get("phones") or [])
    _set("emails", derived.get("emails") or [])
    _set("usernames", derived.get("usernames") or [])
    _set("aliases", derived.get("aliases") or [])
    # Masked evidence preserved by compute: structured partials
    # stay on the node; masks a unique full satisfied move to
    # completed_partials (unioned with prior completions).
    if "partial_phones" in derived:
        _set("partial_phones", json.dumps(derived["partial_phones"], default=str))
    if "partial_emails" in derived:
        _set("partial_emails", json.dumps(derived["partial_emails"], default=str))
    if derived.get("new_completions"):
        pi = _pi()
        prior_completed = pi._coerce_partial_list(props.get("completed_partials")) if pi else []
        seen_sigs = {
            json.dumps(
                {k: c.get(k) for k in ("kind", "partial_raw", "full")},
                sort_keys=True, default=str,
            )
            for c in prior_completed
        }
        merged_completed = list(prior_completed)
        for record in derived["new_completions"]:
            sig = json.dumps(
                {k: record.get(k) for k in ("kind", "partial_raw", "full")},
                sort_keys=True, default=str,
            )
            if sig not in seen_sigs:
                merged_completed.append(record)
                seen_sigs.add(sig)
        _set("completed_partials", json.dumps(merged_completed[-50:], default=str))

    if computed["seed_conflicts"]:
        prior = props.get("seed_conflicts")
        if isinstance(prior, str):
            try:
                prior = json.loads(prior)
            except ValueError:
                prior = []
        if not isinstance(prior, list):
            prior = []
        merged = (prior + computed["seed_conflicts"])[-50:]
        _set("seed_conflicts", json.dumps(merged, default=str))

    if changed:
        sync_record = {
            "synced_at": _now_iso(),
            "actor": actor,
            "changed_fields": changed,
            "seed_conflicts": len(computed["seed_conflicts"]),
            "provenance": computed["provenance"],
        }
        new_props["property_sync"] = json.dumps(sync_record, default=str)[:12000]
        if "property_sync" not in changed:
            changed.append("property_sync")
        if not dry_run:
            graph_service.update_node(
                element_id=person.get("id"),
                updates={"nodeProperties": new_props},
            )
            person["props"] = new_props
    return {
        "person_uuid": person.get("uuid") or "",
        "person_label": person.get("label") or "",
        "changed_fields": changed,
        "seed_conflicts": computed["seed_conflicts"],
        "derived": derived,
        "dry_run": dry_run,
    }


def sync_sketch_properties(
    graph_service: Any,
    person_uuids: Optional[Sequence[str]] = None,
    observations_by_uuid: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    actor: str = SYNC_SOURCE,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Sync derived props for people in a sketch.

    Args:
        graph_service: Graph service bound to the sketch.
        person_uuids: Restrict to these people; None = everyone.
        observations_by_uuid: Optional per-person observations.
        actor: Provenance actor tag recorded on writes.
        dry_run: Compute changes without writing.

    Returns:
        Summary with per-person results and totals.
    """
    nodes, edges = normalize_graph(graph_service.get_sketch_graph())
    wanted = {str(u) for u in person_uuids} if person_uuids else None
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    for node in nodes:
        if not is_person_node(node):
            continue
        if wanted is not None and str(node.get("uuid") or "") not in wanted:
            continue
        if str((node.get("props") or {}).get("status") or "").lower() == "merged":
            continue
        try:
            results.append(sync_person_props(
                graph_service, node, nodes, edges,
                observations=(observations_by_uuid or {}).get(str(node.get("uuid") or "")),
                actor=actor, dry_run=dry_run,
            ))
        except Exception as exc:  # noqa: BLE001 - one person must not sink the batch
            logger.warning("property sync failed for %s: %s", node.get("label"), exc)
            errors.append({"person_uuid": node.get("uuid"), "error": str(exc)[:300]})
    return {
        "people_checked": len(results) + len(errors),
        "people_changed": sum(1 for r in results if r["changed_fields"]),
        "seed_conflicts": sum(len(r["seed_conflicts"]) for r in results),
        "results": results,
        "errors": errors,
        "dry_run": dry_run,
    }
