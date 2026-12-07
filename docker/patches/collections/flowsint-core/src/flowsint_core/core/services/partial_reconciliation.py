"""Partial-data reconciliation: fuller values absorb lesser ones.

Masked (partial) data must never duplicate fuller data the
graph already holds (Mat, 2026-12-07): a partial address
"1501 xxx xxx, Terre Haute" next to a full "1501 5th Ave,
Terre Haute" is one address — the full value wins, the
partial becomes evidence on it. The same rule covers masked
phones/emails stored as props or (from upstream enrichers)
as nodes, and duplicate full forms that differ only in
formatting ("5th Ave" vs "5TH AVENUE").

This module is the deterministic pass that enforces it:

1. **Plan** (pure, over normalized graph dicts): find every
   lesser representation of a fuller value —
   * partial phone/email props satisfied by a known full
     (complete them into ``completed_partials`` evidence);
   * Phone/Email nodes carrying masked values, and duplicate
     full Phone/Email nodes (same normalized value);
   * partial Location nodes matching a full Location (same
     person first, then a unique strong sketch-wide match);
   * equivalent full Location nodes (normalized equality);
   * partial Locations completable in place from full
     address data on person props / seed anchors, or by
     assembling compatible masks;
   * alias entries that merely restate the full name.
   A partial consistent with two different fulls is planned
   as ``ambiguous`` — recorded, never merged by guessing.
2. **Apply**: merge evidence into the fuller node (evidence
   JSON props + provenance union), transfer the lesser
   node's edges onto it with merged properties (validity
   periods union: earliest ``valid_from``, latest
   ``valid_until``, open-ended wins), re-point Postgres
   observations/collections when a session is available, then
   soft-delete the lesser node (recoverable; snapshot in the
   action record). Nothing is hard-deleted and no evidence
   is dropped: the lesser value survives as an evidence
   record on the fuller node and in the audit summary.
3. **Sync**: after applying, affected people's props are
   recomputed by :mod:`property_sync`.

The pass runs automatically after enrichment (scoped to the
people the job touched), after merges (the canonical
person), and sketch-wide via the ``dedup_partials`` command
(dry-run first). Person merges stay review-first — this
pass never merges two people, only representations of the
same identifier/address.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .property_sync import (
    _month_index,
    _source_list,
    is_person_node,
    normalize_graph,
    sync_person_props,
)

logger = logging.getLogger(__name__)

RECONCILE_SOURCE = "partial_reconciliation"


def _pi() -> Any:
    """Load the shared partial_identifiers module."""
    from .property_sync import _pi as _load

    module = _load()
    if module is None:  # pragma: no cover - container always has it
        raise RuntimeError("partial_identifiers module unavailable")
    return module


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _json_list(value: Any) -> List[Dict[str, Any]]:
    """Coerce a JSON prop to a list of dicts."""
    pi = _pi()
    return pi._coerce_partial_list(value)


def _person_full_phones(person: Dict[str, Any], phone_nodes: List[Dict[str, Any]]) -> List[str]:
    """Known full phone digits for a person (nodes + props)."""
    pi = _pi()
    out: List[str] = []
    for node in phone_nodes:
        props = node.get("props") or {}
        digits = pi.normalize_phone_digits(
            props.get("number") or props.get("phone") or props.get("value")
        )
        if digits and digits not in out:
            out.append(digits)
    props = person.get("props") or {}
    for raw in (props.get("phones") or []):
        digits = pi.normalize_phone_digits(raw)
        if digits and digits not in out:
            out.append(digits)
    return out


def _person_full_emails(person: Dict[str, Any], email_nodes: List[Dict[str, Any]]) -> List[str]:
    """Known full emails for a person (nodes + props)."""
    pi = _pi()
    out: List[str] = []
    for node in email_nodes:
        props = node.get("props") or {}
        email = str(props.get("email") or props.get("value") or "").strip().lower()
        parsed = pi.parse_partial_email(email) if email else None
        if parsed and parsed.get("complete") and email not in out:
            out.append(email)
    props = person.get("props") or {}
    for raw in (props.get("emails") or []):
        email = str(raw or "").strip().lower()
        parsed = pi.parse_partial_email(email) if email else None
        if parsed and parsed.get("complete") and email not in out:
            out.append(email)
    return out


def _neighbors(
    person_id: str,
    nodes_by_id: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, Any]],
    node_type: str,
) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """(node, edge) neighbors of a person with the given type."""
    out: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for edge in edges:
        if edge.get("source") == person_id:
            other = nodes_by_id.get(edge.get("target") or "")
        elif edge.get("target") == person_id:
            other = nodes_by_id.get(edge.get("source") or "")
        else:
            continue
        if other and str(other.get("type") or "") == node_type:
            out.append((other, edge))
    return out


def _canonical_rank(node: Dict[str, Any], edge_count: int) -> Tuple:
    """Canonical-choice rank: fuller, better sourced, more linked wins."""
    pi = _pi()
    props = node.get("props") or {}
    fullness = 0.0
    if str(node.get("type") or "") == "location":
        components = pi.address_components_from_props(props)
        fullness = pi.address_fullness(components) if components else 0.0
    sources = _source_list(node, {"properties": {}})
    created = str(props.get("created_at") or "")
    return (fullness, len(sources), edge_count, created)


def plan_reconciliation(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    person_uuids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Plan partial/full reconciliation actions over a graph (pure).

    Args:
        nodes: Normalized nodes (see property_sync.normalize_graph).
        edges: Normalized edges.
        person_uuids: Restrict person-scoped actions to these
            people; sketch-wide identifier/address dedup still
            considers every node a scoped person touches. None
            plans for the whole sketch.

    Returns:
        {"actions": [...], "ambiguous": [...],
        "affected_person_uuids": [...]}. Actions are dicts
        with ``kind`` plus kind-specific fields; node
        references carry element id + uuid + label.
    """
    pi = _pi()
    by_id = {n["id"]: n for n in nodes if n.get("id")}
    edge_counts: Dict[str, int] = {}
    for edge in edges:
        edge_counts[edge.get("source") or ""] = edge_counts.get(edge.get("source") or "", 0) + 1
        edge_counts[edge.get("target") or ""] = edge_counts.get(edge.get("target") or "", 0) + 1

    people = [n for n in nodes if is_person_node(n)]
    if person_uuids:
        wanted = {str(u) for u in person_uuids}
        scoped_people = [p for p in people if str(p.get("uuid") or "") in wanted]
    else:
        scoped_people = people

    # Node scope for identifier/address dedup: with an explicit
    # person scope (post-enrichment, post-merge), only nodes a
    # scoped person touches are dedup candidates — the pass
    # must not clean up unrelated parts of the sketch as a side
    # effect. A candidate group still considers every node
    # carrying the same value, so a scoped lesser can merge
    # into an unscoped person's canonical node. None = sketch-wide.
    scoped_node_ids: Optional[Set[str]] = None
    if person_uuids:
        scoped_ids = {str(p.get("id") or "") for p in scoped_people}
        scoped_node_ids = set(scoped_ids)
        for edge in edges:
            if edge.get("source") in scoped_ids:
                scoped_node_ids.add(str(edge.get("target") or ""))
            if edge.get("target") in scoped_ids:
                scoped_node_ids.add(str(edge.get("source") or ""))

    def in_scope(node: Dict[str, Any]) -> bool:
        return scoped_node_ids is None or str(node.get("id") or "") in scoped_node_ids

    actions: List[Dict[str, Any]] = []
    ambiguous: List[Dict[str, Any]] = []
    affected: Set[str] = set()

    def ref(node: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "element_id": node.get("id"),
            "uuid": node.get("uuid") or "",
            "label": node.get("label") or "",
            "type": node.get("type") or "",
        }

    def mark_affected(node: Dict[str, Any]) -> None:
        # Every person adjacent to a touched node needs a resync.
        for edge in edges:
            if node.get("id") in (edge.get("source"), edge.get("target")):
                other_id = edge.get("target") if edge.get("source") == node.get("id") else edge.get("source")
                other = by_id.get(other_id or "")
                if other and is_person_node(other):
                    affected.add(str(other.get("uuid") or ""))

    # -- 1. Person-prop partials completed by known fulls. --
    for person in scoped_people:
        props = person.get("props") or {}
        phone_nodes = [n for n, _e in _neighbors(person["id"], by_id, edges, "phone")]
        email_nodes = [n for n, _e in _neighbors(person["id"], by_id, edges, "email")]
        full_phones = _person_full_phones(person, phone_nodes)
        full_emails = _person_full_emails(person, email_nodes)
        partial_phones, partial_emails = pi.partials_from_props(props)
        for partial in partial_phones:
            consistent = [
                d for d in full_phones
                if pi.phone_partial_check(partial, d)["verdict"] == "consistent"
            ]
            if len(consistent) == 1:
                record = pi.complete_phone_partial(partial, consistent[0], RECONCILE_SOURCE)
                actions.append({
                    "kind": "complete_partial_phone",
                    "person": ref(person),
                    "partial_raw": partial.get("raw"),
                    "full": consistent[0],
                    "record": record,
                })
                affected.add(str(person.get("uuid") or ""))
            elif len(consistent) > 1:
                ambiguous.append({
                    "kind": "ambiguous_partial_phone",
                    "person": ref(person),
                    "partial_raw": partial.get("raw"),
                    "candidates": consistent,
                })
        for partial in partial_emails:
            consistent = [
                e for e in full_emails
                if pi.email_partial_check(partial, e)["verdict"] == "consistent"
            ]
            if len(consistent) == 1:
                record = pi.complete_email_partial(partial, consistent[0], RECONCILE_SOURCE)
                actions.append({
                    "kind": "complete_partial_email",
                    "person": ref(person),
                    "partial_raw": partial.get("raw"),
                    "full": consistent[0],
                    "record": record,
                })
                affected.add(str(person.get("uuid") or ""))
            elif len(consistent) > 1:
                ambiguous.append({
                    "kind": "ambiguous_partial_email",
                    "person": ref(person),
                    "partial_raw": partial.get("raw"),
                    "candidates": consistent,
                })
        # Masked strings hiding in the full lists are partials too.
        for raw in (props.get("phones") or []):
            parsed = pi.parse_partial_phone(raw)
            if parsed and not parsed.get("complete"):
                actions.append({
                    "kind": "demote_masked_phone_prop",
                    "person": ref(person),
                    "partial_raw": parsed.get("raw"),
                    "partial": parsed,
                })
                affected.add(str(person.get("uuid") or ""))
        for raw in (props.get("emails") or []):
            parsed = pi.parse_partial_email(raw)
            if parsed and not parsed.get("complete"):
                actions.append({
                    "kind": "demote_masked_email_prop",
                    "person": ref(person),
                    "partial_raw": parsed.get("raw"),
                    "partial": parsed,
                })
                affected.add(str(person.get("uuid") or ""))
        # Alias entries that merely restate the full name.
        full_name = str(props.get("full_name") or "").strip().lower()
        aliases = props.get("aliases") or []
        if full_name and isinstance(aliases, (list, tuple)):
            redundant = [a for a in aliases if str(a).strip().lower() == full_name]
            seen: Set[str] = set()
            dupes = []
            for alias in aliases:
                key = str(alias).strip().lower()
                if key in seen:
                    dupes.append(alias)
                seen.add(key)
            if redundant or dupes:
                actions.append({
                    "kind": "alias_cleanup",
                    "person": ref(person),
                    "redundant": redundant,
                    "duplicates": dupes,
                })
                affected.add(str(person.get("uuid") or ""))

    # -- 2. Phone/Email node dedup (partial nodes + duplicate fulls). --
    for node_type, kind_prefix in (("phone", "phone"), ("email", "email")):
        typed = [n for n in nodes if str(n.get("type") or "") == node_type]
        full_groups: Dict[str, List[Dict[str, Any]]] = {}
        partial_nodes: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for node in typed:
            props = node.get("props") or {}
            if node_type == "phone":
                raw = props.get("number") or props.get("phone") or props.get("value")
                digits = pi.normalize_phone_digits(raw)
                if digits:
                    full_groups.setdefault(digits, []).append(node)
                    continue
                parsed = pi.parse_partial_phone(raw)
                if parsed and not parsed.get("complete"):
                    partial_nodes.append((node, parsed))
            else:
                raw = props.get("email") or props.get("value") or props.get("address")
                parsed = pi.parse_partial_email(raw)
                if parsed and parsed.get("complete"):
                    full_groups.setdefault(str(raw).strip().lower(), []).append(node)
                elif parsed:
                    partial_nodes.append((node, parsed))
        canonical_by_value: Dict[str, Dict[str, Any]] = {}
        for value, group in full_groups.items():
            ranked = sorted(
                group,
                key=lambda n: _canonical_rank(n, edge_counts.get(n.get("id") or "", 0)),
                reverse=True,
            )
            canonical_by_value[value] = ranked[0]
            if not any(in_scope(n) for n in group):
                continue
            for lesser in ranked[1:]:
                actions.append({
                    "kind": f"merge_{kind_prefix}_node",
                    "lesser": ref(lesser),
                    "canonical": ref(ranked[0]),
                    "value": value,
                    "reason": "duplicate full value (formatting variant)",
                })
                mark_affected(lesser)
                mark_affected(ranked[0])
        for node, parsed in partial_nodes:
            if not in_scope(node):
                continue
            if node_type == "phone":
                consistent = [
                    value for value in full_groups
                    if pi.phone_partial_check(parsed, value)["verdict"] == "consistent"
                ]
            else:
                consistent = [
                    value for value in full_groups
                    if pi.email_partial_check(parsed, value)["verdict"] == "consistent"
                ]
            if len(consistent) == 1:
                canonical = canonical_by_value[consistent[0]]
                actions.append({
                    "kind": f"merge_{kind_prefix}_node",
                    "lesser": ref(node),
                    "canonical": ref(canonical),
                    "value": consistent[0],
                    "reason": "partial node satisfied by known full value",
                    "partial_raw": parsed.get("raw"),
                })
                mark_affected(node)
                mark_affected(canonical)
            elif len(consistent) > 1:
                ambiguous.append({
                    "kind": f"ambiguous_partial_{kind_prefix}_node",
                    "node": ref(node),
                    "partial_raw": parsed.get("raw"),
                    "candidates": consistent,
                })

    # -- 3. Location dedup: equivalent fulls, then partials. --
    locations = [n for n in nodes if str(n.get("type") or "") == "location"]
    components_by_id: Dict[str, Dict[str, Any]] = {}
    for node in locations:
        components = pi.address_components_from_props(node.get("props") or {})
        if components:
            components_by_id[node["id"]] = components
    full_locations = [
        n for n in locations
        if (components_by_id.get(n["id"]) or {}).get("complete")
    ]
    partial_locations = [
        n for n in locations
        if n["id"] in components_by_id
        and not (components_by_id.get(n["id"]) or {}).get("complete")
    ]

    # Union-find over equivalent full locations.
    parent: Dict[str, str] = {n["id"]: n["id"] for n in full_locations}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(full_locations):
        for b in full_locations[i + 1:]:
            if pi.addresses_equivalent(components_by_id[a["id"]], components_by_id[b["id"]]):
                ra, rb = find(a["id"]), find(b["id"])
                if ra != rb:
                    parent[rb] = ra
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for node in full_locations:
        groups.setdefault(find(node["id"]), []).append(node)
    canonical_location: Dict[str, Dict[str, Any]] = {}
    merged_away: Set[str] = set()
    for group in groups.values():
        ranked = sorted(
            group,
            key=lambda n: _canonical_rank(n, edge_counts.get(n.get("id") or "", 0)),
            reverse=True,
        )
        canonical = ranked[0]
        for node in group:
            canonical_location[node["id"]] = canonical
        if not any(in_scope(n) for n in group):
            continue
        for lesser in ranked[1:]:
            actions.append({
                "kind": "merge_location_node",
                "lesser": ref(lesser),
                "canonical": ref(canonical),
                "reason": "equivalent full address (normalized match)",
                "full": pi.format_address(components_by_id[canonical["id"]]),
            })
            merged_away.add(lesser["id"])
            mark_affected(lesser)
            mark_affected(canonical)
    surviving_fulls = [n for n in full_locations if n["id"] not in merged_away]

    # Person -> their full locations (post-grouping canonicals).
    def person_full_locations(person: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
        out: Dict[str, Dict[str, Any]] = {}
        for node, _edge in _neighbors(person["id"], by_id, edges, "location"):
            canonical = canonical_location.get(node["id"], node)
            if canonical["id"] in components_by_id and \
                    (components_by_id.get(canonical["id"]) or {}).get("complete"):
                out[canonical["id"]] = components_by_id[canonical["id"]]
        return sorted(out.items())

    def persons_of(node: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for edge in edges:
            if node.get("id") in (edge.get("source"), edge.get("target")):
                other_id = edge.get("target") if edge.get("source") == node.get("id") else edge.get("source")
                other = by_id.get(other_id or "")
                if other and is_person_node(other):
                    out.append(other)
        return out

    # Full address data carried on person props / seed anchors,
    # for in-place completion when no full node exists yet.
    def prop_full_addresses(person: Dict[str, Any]) -> List[Dict[str, Any]]:
        props = person.get("props") or {}
        candidates: List[Any] = []
        if props.get("current_address"):
            candidates.append(props.get("current_address"))
        previous = props.get("previous_addresses") or []
        if isinstance(previous, (list, tuple)):
            candidates.extend(previous)
        anchors = props.get("seed_anchors")
        if isinstance(anchors, str):
            try:
                anchors = json.loads(anchors)
            except ValueError:
                anchors = {}
        if isinstance(anchors, dict):
            candidates.extend(anchors.get("known_addresses") or [])
        out = []
        for candidate in candidates:
            components = pi.parse_address_components(candidate)
            if components and components.get("complete"):
                out.append(components)
        return out

    handled_partials: Set[str] = set()
    unhandled_partials: List[Dict[str, Any]] = []
    for partial_node in partial_locations:
        partial = components_by_id[partial_node["id"]]
        linked_people = persons_of(partial_node)
        if not in_scope(partial_node):
            continue
        match_node: Optional[Dict[str, Any]] = None
        match_scope = ""
        match_strength = ""
        # Same-person scope first.
        for person in linked_people:
            result = pi.find_address_match(partial, person_full_locations(person))
            if result["match"] is not None:
                match_node = by_id[result["match"]]
                match_scope = "same_person"
                match_strength = result["strength"]
                break
            if result["ambiguous"]:
                ambiguous.append({
                    "kind": "ambiguous_partial_address",
                    "node": ref(partial_node),
                    "person": ref(person),
                    "partial_raw": partial.get("raw"),
                    "scope": "same_person",
                })
        # Sketch-wide: unique strong match only.
        if match_node is None and not any(
            a.get("node", {}).get("element_id") == partial_node["id"]
            for a in ambiguous
        ):
            sketch_pairs = [
                (n["id"], components_by_id[n["id"]]) for n in surviving_fulls
            ]
            result = pi.find_address_match(partial, sketch_pairs)
            if result["match"] is not None and result["strength"] == "strong":
                match_node = by_id[result["match"]]
                match_scope = "sketch_unique_strong"
                match_strength = result["strength"]
            elif result["ambiguous"]:
                ambiguous.append({
                    "kind": "ambiguous_partial_address",
                    "node": ref(partial_node),
                    "partial_raw": partial.get("raw"),
                    "scope": "sketch_wide",
                })
        if match_node is not None:
            record = pi.complete_address_partial(
                partial, components_by_id[match_node["id"]], RECONCILE_SOURCE
            )
            actions.append({
                "kind": "merge_location_node",
                "lesser": ref(partial_node),
                "canonical": ref(match_node),
                "reason": f"partial address matches full ({match_scope}, {match_strength})",
                "partial_raw": partial.get("raw"),
                "full": pi.format_address(components_by_id[match_node["id"]]),
                "record": record,
            })
            handled_partials.add(partial_node["id"])
            mark_affected(partial_node)
            mark_affected(match_node)
            continue
        # In-place completion from person-prop full addresses.
        completed_in_place = False
        for person in linked_people:
            fulls = prop_full_addresses(person)
            result = pi.find_address_match(
                partial, [(i, f) for i, f in enumerate(fulls)]
            )
            if result["match"] is not None:
                full = fulls[result["match"]]
                actions.append({
                    "kind": "complete_location_in_place",
                    "node": ref(partial_node),
                    "person": ref(person),
                    "full_components": {
                        k: full.get(k)
                        for k in ("house_number", "street_tokens", "suffix",
                                  "directional", "city", "state", "zip5")
                    },
                    "full": pi.format_address(full),
                    "partial_raw": partial.get("raw"),
                    "record": pi.complete_address_partial(partial, full, RECONCILE_SOURCE),
                })
                handled_partials.add(partial_node["id"])
                affected.add(str(person.get("uuid") or ""))
                completed_in_place = True
                break
        if completed_in_place:
            continue
        unhandled_partials.append(partial_node)

    # Partial-vs-partial dedup: a partial that adds no visible
    # fact beyond another partial of the same person is a
    # duplicate representation — merge it into the fuller
    # partial as evidence.
    for lesser in list(unhandled_partials):
        if lesser["id"] in handled_partials:
            continue
        lesser_components = components_by_id[lesser["id"]]
        lesser_people = {p["id"] for p in persons_of(lesser)}
        candidates = []
        for other in unhandled_partials:
            if other["id"] == lesser["id"] or other["id"] in handled_partials:
                continue
            if lesser_people and not (
                lesser_people & {p["id"] for p in persons_of(other)}
            ):
                continue
            other_components = components_by_id[other["id"]]
            if pi.address_partial_covers(other_components, lesser_components):
                candidates.append(other)
        if not candidates:
            continue
        ranked = sorted(
            candidates,
            key=lambda n: _canonical_rank(n, edge_counts.get(n.get("id") or "", 0)),
            reverse=True,
        )
        canonical = ranked[0]
        actions.append({
            "kind": "merge_location_node",
            "lesser": ref(lesser),
            "canonical": ref(canonical),
            "reason": "duplicate partial address (fuller partial covers it)",
            "partial_raw": lesser_components.get("raw"),
            "full": pi.format_address(components_by_id[canonical["id"]]),
        })
        handled_partials.add(lesser["id"])
        mark_affected(lesser)
        mark_affected(canonical)

    # Assembled completions: compatible partials of one person
    # whose masks jointly complete an address.
    for person in scoped_people:
        person_partials = [
            n for n, _e in _neighbors(person["id"], by_id, edges, "location")
            if n["id"] in components_by_id
            and not (components_by_id.get(n["id"]) or {}).get("complete")
            and n["id"] not in handled_partials
        ]
        if len(person_partials) < 2:
            continue
        merged = pi.merge_address_partials(
            [], [components_by_id[n["id"]] for n in person_partials],
            RECONCILE_SOURCE, _now_iso(),
        )
        for entry in merged:
            if entry.get("complete") and entry.get("assembled"):
                # Canonical = fullest partial node; others merge in.
                ranked = sorted(
                    person_partials,
                    key=lambda n: _canonical_rank(n, edge_counts.get(n.get("id") or "", 0)),
                    reverse=True,
                )
                canonical = ranked[0]
                actions.append({
                    "kind": "complete_location_in_place",
                    "node": ref(canonical),
                    "person": ref(person),
                    "full_components": {
                        k: entry.get(k)
                        for k in ("house_number", "street_tokens", "suffix",
                                  "directional", "city", "state", "zip5")
                    },
                    "full": pi.format_address(entry),
                    "partial_raw": entry.get("raw"),
                    "assembled": True,
                    "record": {
                        "kind": "address",
                        "partial_raw": entry.get("raw"),
                        "full": pi.format_address(entry),
                        "assembled_from": entry.get("assembled_from") or [],
                        "completed_by_source": RECONCILE_SOURCE,
                    },
                })
                handled_partials.add(canonical["id"])
                affected.add(str(person.get("uuid") or ""))
                for lesser in ranked[1:]:
                    if lesser["id"] in handled_partials:
                        continue
                    # Only merge partials that contributed tokens:
                    # those compatible with the assembled address.
                    check = pi.address_partial_check(
                        components_by_id[lesser["id"]], entry
                    )
                    if check["verdict"] == "consistent":
                        actions.append({
                            "kind": "merge_location_node",
                            "lesser": ref(lesser),
                            "canonical": ref(canonical),
                            "reason": "mask contributed to assembled completion",
                            "partial_raw": components_by_id[lesser["id"]].get("raw"),
                            "full": pi.format_address(entry),
                        })
                        handled_partials.add(lesser["id"])
                        mark_affected(lesser)

    # Backfill structured partial records on surviving partials.
    for partial_node in unhandled_partials:
        if partial_node["id"] in handled_partials:
            continue
        actions.append({
            "kind": "record_partial_address",
            "node": ref(partial_node),
            "partial_raw": components_by_id[partial_node["id"]].get("raw"),
        })

    # Person-prop partial addresses (partial_addresses prop).
    for person in scoped_people:
        props = person.get("props") or {}
        prop_partials = pi.address_partials_from_props(props)
        if not prop_partials:
            continue
        full_pairs = person_full_locations(person)
        completions, remaining = pi.reconcile_address_partials(
            prop_partials, [c for _i, c in full_pairs], RECONCILE_SOURCE
        )
        if completions:
            actions.append({
                "kind": "complete_partial_addresses_prop",
                "person": ref(person),
                "records": completions,
                "remaining": remaining,
            })
            affected.add(str(person.get("uuid") or ""))

    return {
        "actions": actions,
        "ambiguous": ambiguous,
        "affected_person_uuids": sorted(affected),
    }


def _merge_edge_props(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Merge edge props: validity union, provenance union, later wins."""
    merged = dict(existing or {})
    for key, value in (incoming or {}).items():
        if key in ("uuid", "id", "sketch_id", "deleted_at"):
            continue
        current = merged.get(key)
        if current in (None, "", []):
            if value not in (None, "", []):
                merged[key] = value
        elif value not in (None, "", []) and str(current) != str(value):
            if key == "valid_from":
                merged[key] = (
                    current
                    if (_month_index(current) or 10**9) <= (_month_index(value) or 10**9)
                    else value
                )
            elif key == "valid_until":
                merged[key] = (
                    current
                    if (_month_index(current) or 0) >= (_month_index(value) or 0)
                    else value
                )
            elif key == "is_current":
                merged[key] = True if (current in (True, "true") or value in (True, "true")) else value
            elif key == "source":
                sources = []
                for holder in (merged, incoming):
                    raw_sources = holder.get("sources")
                    if isinstance(raw_sources, (list, tuple)):
                        sources.extend(str(s) for s in raw_sources if s)
                    if holder.get("source"):
                        sources.append(str(holder.get("source")))
                merged["sources"] = sorted(set(sources))
                merged[key] = value
            elif (_month_index(incoming.get("collected_at")) or 0) >= (
                _month_index(merged.get("collected_at")) or 0
            ):
                merged[key] = value
    return merged


def _evidence_entry(kind: str, action: Dict[str, Any], lesser_props: Dict[str, Any]) -> Dict[str, Any]:
    """Evidence record preserving a lesser value on the fuller node."""
    return {
        "kind": kind,
        "partial_raw": action.get("partial_raw") or lesser_props.get("address"),
        "full": action.get("full") or action.get("value"),
        "reason": action.get("reason"),
        "lesser_uuid": (action.get("lesser") or {}).get("uuid"),
        "lesser_label": (action.get("lesser") or {}).get("label"),
        "lesser_sources": _source_list({"props": lesser_props}, {"properties": {}}),
        "recorded_at": _now_iso(),
        "recorded_by": RECONCILE_SOURCE,
    }


def _append_evidence(props: Dict[str, Any], key: str, entry: Dict[str, Any]) -> None:
    """Append an evidence entry to a JSON-list prop (deduped)."""
    existing = _json_list(props.get(key))
    signature = json.dumps(
        {k: entry.get(k) for k in ("kind", "partial_raw", "full", "lesser_uuid")},
        sort_keys=True, default=str,
    )
    for item in existing:
        item_sig = json.dumps(
            {k: item.get(k) for k in ("kind", "partial_raw", "full", "lesser_uuid")},
            sort_keys=True, default=str,
        )
        if item_sig == signature:
            return
    existing.append(entry)
    props[key] = json.dumps(existing[-50:], default=str)


def _location_label_for(full_components: Dict[str, Any], props: Dict[str, Any]) -> Optional[str]:
    """Node label a full Location write would carry, if computable.

    Uses the real flowsint_types Location model when importable
    (production), so an in-place completion lands on the same
    MERGE identity future full writes use. Returns None when
    the label cannot be computed exactly (test stubs); the
    caller then keeps the existing label and the next
    reconciliation pass merges any label-variant duplicate.
    """
    try:
        from flowsint_types import Location

        loc = Location(
            address=props.get("address") or "",
            city=props.get("city") or "",
            state=props.get("state") or "",
            zip=props.get("zip") or "",
            country=props.get("country") or "US",
        )
        label = getattr(loc, "nodeLabel", None)
        return str(label) if label else None
    except Exception:  # noqa: BLE001
        return None


def _full_location_props(
    full_components: Dict[str, Any], existing_props: Dict[str, Any]
) -> Dict[str, Any]:
    """Location props for a completed address (full values win)."""
    suffix_display = {
        "st": "St", "ave": "Ave", "blvd": "Blvd", "dr": "Dr", "ln": "Ln",
        "rd": "Rd", "ct": "Ct", "pl": "Pl", "hwy": "Hwy", "pkwy": "Pkwy",
        "ter": "Ter", "cir": "Cir", "trl": "Trl",
    }
    tokens = [str(t) for t in full_components.get("street_tokens") or []]
    display_tokens = [
        (f"{t}th" if t.isdigit() and int(t) not in (1, 2, 3) else
         f"{t}st" if t == "1" else f"{t}nd" if t == "2" else f"{t}rd" if t == "3" else t)
        if t.isdigit() else t.title()
        for t in tokens
    ]
    street_bits = [
        str(full_components.get("house_number") or ""),
        str(full_components.get("directional") or "").upper(),
        " ".join(display_tokens),
        suffix_display.get(str(full_components.get("suffix") or ""), ""),
    ]
    props = dict(existing_props)
    props["address"] = " ".join(b for b in street_bits if b).strip()
    props["city"] = full_components.get("city") or props.get("city") or ""
    props["state"] = full_components.get("state") or props.get("state") or ""
    props["zip"] = full_components.get("zip5") or props.get("zip") or ""
    props["country"] = props.get("country") or "US"
    props["address_partial"] = False
    props["partial_address"] = ""
    return props


def apply_reconciliation(
    graph_service: Any,
    plan: Dict[str, Any],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    dry_run: bool = False,
    session: Any = None,
    sketch_id: Any = None,
) -> Dict[str, Any]:
    """Apply a reconciliation plan through the graph service.

    Args:
        graph_service: Graph service bound to the sketch.
        plan: Output of :func:`plan_reconciliation`.
        nodes: Normalized nodes the plan was computed from.
        edges: Normalized edges the plan was computed from.
        dry_run: Report actions without writing.
        session: Optional SQLAlchemy session for observation /
            collection re-pointing (best-effort).
        sketch_id: Sketch UUID (for re-pointing queries).

    Returns:
        Summary: applied action records, counts, warnings,
        affected person uuids.
    """
    pi = _pi()
    by_id = {n["id"]: n for n in nodes if n.get("id")}
    by_uuid = {str(n.get("uuid") or ""): n for n in nodes if n.get("uuid")}
    applied: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    def resolve(ref: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        node = by_id.get(str(ref.get("element_id") or ""))
        if node is None and ref.get("uuid"):
            node = by_uuid.get(str(ref.get("uuid")))
        return node

    def write_props(node: Dict[str, Any], props: Dict[str, Any], label: Optional[str] = None) -> None:
        if dry_run:
            node["props"] = props
            return
        updates: Dict[str, Any] = {"nodeProperties": props}
        if label:
            updates["nodeLabel"] = label
            node["label"] = label
        graph_service.update_node(element_id=node.get("id"), updates=updates)
        node["props"] = props

    # Mutable edge index so transfers see edges created earlier
    # in this same apply (mirrors merge execution).
    edge_index: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for edge in edges:
        edge_index[(edge.get("source") or "", edge.get("target") or "",
                    str(edge.get("label") or "").upper())] = edge
    live_edges = list(edges)

    def repoint_classifications(old_uuid: str, new_uuid: str) -> int:
        """Move investigator classifications to a replacement edge.

        Mirrors merge execution: classifications key on the
        relationship's durable uuid, so a transferred/merged
        edge must carry its classifications to the surviving
        edge or the investigator's interpretation is orphaned.
        """
        if session is None or not old_uuid or not new_uuid or old_uuid == new_uuid:
            return 0
        try:
            from ..models import RelationshipClassification

            rows = (
                session.query(RelationshipClassification)
                .filter(RelationshipClassification.relationship_uuid == old_uuid)
                .all()
            )
            for row in rows:
                row.relationship_uuid = new_uuid
            if rows:
                session.commit()
            return len(rows)
        except Exception as exc:  # noqa: BLE001 - graph merge stands
            warnings.append({"operation": "repoint_classifications", "error": str(exc)[:300]})
            try:
                session.rollback()
            except Exception:
                pass
            return 0

    def transfer_edges(lesser: Dict[str, Any], canonical: Dict[str, Any]) -> Tuple[int, int, int]:
        moved = merged_count = classifications_moved = 0
        lesser_edges = [
            e for e in live_edges
            if lesser.get("id") in (e.get("source"), e.get("target"))
        ]
        for edge in lesser_edges:
            label = str(edge.get("label") or "RELATED_TO").upper()
            other_id = edge.get("target") if edge.get("source") == lesser.get("id") else edge.get("source")
            if other_id == canonical.get("id"):
                continue  # pair-internal edge dies with the lesser node
            if edge.get("source") == lesser.get("id"):
                src_id, tgt_id = canonical.get("id"), other_id
            else:
                src_id, tgt_id = other_id, canonical.get("id")
            props = {
                k: v for k, v in dict(edge.get("properties") or {}).items()
                if k not in ("uuid", "id", "sketch_id", "deleted_at")
            }
            key = (str(src_id), str(tgt_id), label)
            existing = edge_index.get(key)
            old_edge_uuid = str((edge.get("properties") or {}).get("uuid") or edge.get("uuid") or "")
            try:
                if existing is not None:
                    merged_props = _merge_edge_props(existing.get("properties") or {}, props)
                    if not dry_run:
                        graph_service.update_relationship(
                            element_id=existing.get("id"), properties=merged_props
                        )
                    existing["properties"] = merged_props
                    merged_count += 1
                    new_edge_uuid = str(
                        (existing.get("properties") or {}).get("uuid")
                        or existing.get("uuid") or ""
                    )
                else:
                    created = None
                    if not dry_run:
                        created = graph_service.create_relationship_by_element_id(
                            from_element_id=str(src_id),
                            to_element_id=str(tgt_id),
                            rel_label=label,
                            properties=props or None,
                        )
                    new_edge = {
                        "id": str((created or {}).get("id") or f"new-{len(live_edges)}"),
                        "uuid": str((created or {}).get("uuid") or ""),
                        "source": str(src_id), "target": str(tgt_id),
                        "label": label, "properties": props,
                    }
                    live_edges.append(new_edge)
                    edge_index[key] = new_edge
                    moved += 1
                    new_edge_uuid = str((created or {}).get("uuid") or "")
                if not dry_run and old_edge_uuid and new_edge_uuid:
                    classifications_moved += repoint_classifications(
                        old_edge_uuid, new_edge_uuid
                    )
            except Exception as exc:  # noqa: BLE001
                warnings.append({
                    "operation": "transfer_edge", "label": label,
                    "error": str(exc)[:300],
                })
        return moved, merged_count, classifications_moved

    def repoint_records(lesser_uuid: str, canonical_uuid: str) -> None:
        if session is None or not lesser_uuid or not canonical_uuid:
            return
        try:
            from ..models import CollectionMember, Observation

            session.query(Observation).filter(
                Observation.node_uuid == lesser_uuid
            ).update({"node_uuid": canonical_uuid}, synchronize_session=False)
            session.query(CollectionMember).filter(
                CollectionMember.node_uuid == lesser_uuid
            ).update({"node_uuid": canonical_uuid}, synchronize_session=False)
            session.commit()
        except Exception as exc:  # noqa: BLE001 - graph merge stands
            warnings.append({"operation": "repoint_records", "error": str(exc)[:300]})
            try:
                session.rollback()
            except Exception:
                pass

    for action in plan.get("actions") or []:
        kind = action.get("kind")
        try:
            if kind in ("complete_partial_phone", "complete_partial_email"):
                person = resolve(action.get("person") or {})
                if person is None:
                    continue
                props = dict(person.get("props") or {})
                record = dict(action.get("record") or {})
                record["completed_at"] = _now_iso()
                partial_phones, partial_emails = pi.partials_from_props(props)
                if kind == "complete_partial_phone":
                    remaining = [
                        p for p in partial_phones
                        if p.get("raw") != action.get("partial_raw")
                    ]
                    props["partial_phones"] = json.dumps(remaining)
                else:
                    remaining = [
                        p for p in partial_emails
                        if p.get("raw") != action.get("partial_raw")
                    ]
                    props["partial_emails"] = json.dumps(remaining)
                completed = _json_list(props.get("completed_partials"))
                completed.append(record)
                props["completed_partials"] = json.dumps(completed[-50:], default=str)
                write_props(person, props)
                applied.append({**action, "applied": True})
            elif kind in ("demote_masked_phone_prop", "demote_masked_email_prop"):
                person = resolve(action.get("person") or {})
                if person is None:
                    continue
                props = dict(person.get("props") or {})
                partial = action.get("partial") or {}
                if kind == "demote_masked_phone_prop":
                    props["phones"] = [
                        v for v in (props.get("phones") or [])
                        if str(v) != str(action.get("partial_raw"))
                    ]
                    existing_p, _e = pi.partials_from_props(props)
                    props["partial_phones"] = json.dumps(
                        pi.merge_phone_partials(existing_p, [partial], RECONCILE_SOURCE, _now_iso())
                    )
                else:
                    props["emails"] = [
                        v for v in (props.get("emails") or [])
                        if str(v).lower() != str(action.get("partial_raw")).lower()
                    ]
                    _p, existing_e = pi.partials_from_props(props)
                    props["partial_emails"] = json.dumps(
                        pi.merge_email_partials(existing_e, [partial], RECONCILE_SOURCE, _now_iso())
                    )
                write_props(person, props)
                applied.append({**action, "applied": True})
            elif kind == "complete_partial_addresses_prop":
                person = resolve(action.get("person") or {})
                if person is None:
                    continue
                props = dict(person.get("props") or {})
                props["partial_addresses"] = json.dumps(action.get("remaining") or [])
                completed = _json_list(props.get("completed_partials"))
                for record in action.get("records") or []:
                    entry = dict(record)
                    entry["completed_at"] = _now_iso()
                    completed.append(entry)
                props["completed_partials"] = json.dumps(completed[-50:], default=str)
                write_props(person, props)
                applied.append({**action, "applied": True})
            elif kind == "alias_cleanup":
                person = resolve(action.get("person") or {})
                if person is None:
                    continue
                props = dict(person.get("props") or {})
                full_name = str(props.get("full_name") or "").strip().lower()
                seen: Set[str] = set()
                cleaned = []
                for alias in props.get("aliases") or []:
                    key = str(alias).strip().lower()
                    if not key or key == full_name or key in seen:
                        continue
                    seen.add(key)
                    cleaned.append(alias)
                props["aliases"] = cleaned
                write_props(person, props)
                applied.append({**action, "applied": True})
            elif kind in ("merge_location_node", "merge_phone_node", "merge_email_node"):
                lesser = resolve(action.get("lesser") or {})
                canonical = resolve(action.get("canonical") or {})
                if lesser is None or canonical is None or lesser["id"] == canonical["id"]:
                    continue
                lesser_props = dict(lesser.get("props") or {})
                canonical_props = dict(canonical.get("props") or {})
                # Fuller props win; lesser-only values fill gaps;
                # evidence + sources union. Geocode/imagery props
                # on either side survive.
                for key, value in lesser_props.items():
                    if key in ("address_partial", "partial_address"):
                        continue
                    if canonical_props.get(key) in (None, "", []) and value not in (None, "", []):
                        canonical_props[key] = value
                sources = sorted(set(
                    _source_list({"props": canonical_props}, {"properties": {}})
                    + _source_list({"props": lesser_props}, {"properties": {}})
                ))
                if sources:
                    canonical_props["sources"] = sources
                if kind == "merge_location_node":
                    _append_evidence(
                        canonical_props, "address_evidence",
                        _evidence_entry("address", action, lesser_props),
                    )
                    if action.get("record"):
                        completed = _json_list(canonical_props.get("completed_partials"))
                        entry = dict(action["record"])
                        entry["completed_at"] = _now_iso()
                        completed.append(entry)
                        canonical_props["completed_partials"] = json.dumps(completed[-50:], default=str)
                    canonical_components = pi.address_components_from_props(
                        canonical_props
                    )
                    canonical_props["address_partial"] = not bool(
                        canonical_components
                        and canonical_components.get("complete")
                    )
                    if not canonical_props["address_partial"]:
                        # Completed canonical: clear any stale
                        # structured partial record (SET += cannot
                        # delete keys; empty string is the clear).
                        canonical_props["partial_address"] = ""
                else:
                    _append_evidence(
                        canonical_props, "identifier_evidence",
                        _evidence_entry(kind.replace("_node", ""), action, lesser_props),
                    )
                write_props(canonical, canonical_props)
                moved, merged_count, classifications_moved = transfer_edges(lesser, canonical)
                repoint_records(str(lesser.get("uuid") or ""), str(canonical.get("uuid") or ""))
                deleted = 0
                if not dry_run:
                    deleted = graph_service.delete_nodes([lesser.get("id")])
                applied.append({
                    **action, "applied": True,
                    "edges_moved": moved, "edges_merged": merged_count,
                    "classifications_moved": classifications_moved,
                    "lesser_soft_deleted": bool(deleted) or dry_run,
                    "lesser_snapshot": {
                        "uuid": lesser.get("uuid"), "label": lesser.get("label"),
                        "properties": lesser_props,
                    },
                })
            elif kind == "complete_location_in_place":
                node = resolve(action.get("node") or {})
                if node is None:
                    continue
                full_components = action.get("full_components") or {}
                props = _full_location_props(full_components, dict(node.get("props") or {}))
                _append_evidence(props, "address_evidence", {
                    "kind": "address",
                    "partial_raw": action.get("partial_raw"),
                    "full": action.get("full"),
                    "reason": "completed in place"
                    + (" (assembled from masks)" if action.get("assembled") else ""),
                    "lesser_uuid": node.get("uuid"),
                    "recorded_at": _now_iso(),
                    "recorded_by": RECONCILE_SOURCE,
                })
                if action.get("record"):
                    completed = _json_list(props.get("completed_partials"))
                    entry = dict(action["record"])
                    entry["completed_at"] = _now_iso()
                    completed.append(entry)
                    props["completed_partials"] = json.dumps(completed[-50:], default=str)
                label = _location_label_for(full_components, props)
                write_props(node, props, label=label)
                applied.append({**action, "applied": True, "label_updated": bool(label)})
            elif kind == "record_partial_address":
                node = resolve(action.get("node") or {})
                if node is None:
                    continue
                props = dict(node.get("props") or {})
                components = pi.address_components_from_props(props)
                if components and not props.get("partial_address"):
                    props["partial_address"] = json.dumps(components, default=str)
                    props["address_partial"] = True
                    write_props(node, props)
                    applied.append({**action, "applied": True})
                else:
                    applied.append({**action, "applied": False, "note": "already recorded"})
            else:
                warnings.append({"operation": "unknown_action", "kind": kind})
        except Exception as exc:  # noqa: BLE001 - one action must not sink the pass
            warnings.append({"operation": kind, "error": str(exc)[:300]})
            logger.warning("reconciliation action %s failed: %s", kind, exc)

    if dry_run:
        # Simulation only: nothing was written, so report the
        # actions as simulated rather than applied.
        for entry in applied:
            if entry.get("applied"):
                entry["applied"] = False
                entry["simulated"] = True
    return {
        "actions_planned": len(plan.get("actions") or []),
        "actions_applied": sum(1 for a in applied if a.get("applied")),
        "ambiguous": plan.get("ambiguous") or [],
        "applied": applied,
        "warnings": warnings,
        "affected_person_uuids": plan.get("affected_person_uuids") or [],
        "dry_run": dry_run,
        "reconciled_at": _now_iso(),
    }


def reconcile_sketch(
    graph_service: Any,
    person_uuids: Optional[Sequence[str]] = None,
    dry_run: bool = False,
    session: Any = None,
    sketch_id: Any = None,
    observations_by_uuid: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    actor: str = RECONCILE_SOURCE,
) -> Dict[str, Any]:
    """Reconcile partials, then resync affected people's props.

    The full Track I4 pass: plan + apply reconciliation, reload
    the graph, and recompute derived props for every affected
    person (or the scoped set). Fail-soft per person; the
    summary carries everything an audit record needs.
    """
    nodes, edges = normalize_graph(graph_service.get_sketch_graph())
    plan = plan_reconciliation(nodes, edges, person_uuids=person_uuids)
    result = apply_reconciliation(
        graph_service, plan, nodes, edges,
        dry_run=dry_run, session=session, sketch_id=sketch_id,
    )
    affected = set(result["affected_person_uuids"])
    if person_uuids:
        affected.update(str(u) for u in person_uuids)
    sync_results: List[Dict[str, Any]] = []
    if not dry_run:
        nodes2, edges2 = normalize_graph(graph_service.get_sketch_graph())
        by_uuid2 = {str(n.get("uuid") or ""): n for n in nodes2 if n.get("uuid")}
        for person_uuid in sorted(affected):
            person = by_uuid2.get(person_uuid)
            if person is None or not is_person_node(person):
                continue
            try:
                sync_results.append(sync_person_props(
                    graph_service, person, nodes2, edges2,
                    observations=(observations_by_uuid or {}).get(person_uuid),
                    actor=actor,
                ))
            except Exception as exc:  # noqa: BLE001
                result["warnings"].append({
                    "operation": "property_sync",
                    "person_uuid": person_uuid, "error": str(exc)[:300],
                })
    else:
        # Dry-run: compute sync changes against the pre-apply
        # graph so the report shows prop impact too.
        by_uuid = {str(n.get("uuid") or ""): n for n in nodes if n.get("uuid")}
        for person_uuid in sorted(affected):
            person = by_uuid.get(person_uuid)
            if person is None or not is_person_node(person):
                continue
            try:
                sync_results.append(sync_person_props(
                    graph_service, person, nodes, edges,
                    observations=(observations_by_uuid or {}).get(person_uuid),
                    actor=actor, dry_run=True,
                ))
            except Exception as exc:  # noqa: BLE001
                result["warnings"].append({
                    "operation": "property_sync",
                    "person_uuid": person_uuid, "error": str(exc)[:300],
                })
    result["property_sync"] = {
        "people_checked": len(sync_results),
        "people_changed": sum(1 for r in sync_results if r["changed_fields"]),
        "seed_conflicts": sum(len(r["seed_conflicts"]) for r in sync_results),
        "results": sync_results,
    }
    result["actor"] = actor
    return result
