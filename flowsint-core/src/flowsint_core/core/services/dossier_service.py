"""Comprehensive POI dossier builder and read model for a sketch.

Aggregates everything gathered in reference to a primary subject (or any
selected Individual in the sketch) across the Neo4j graph, observations,
and primary-subject records into:
1. A structured JSON payload for the live ``DossierPanel`` in the UI.
2. A clean Markdown dossier document for reading, copying, or download.
3. A TipTap document persisted/updated in ``analyses`` automatically
   after enrichers run (or on demand via ``save-analysis``).

All aggregation is deterministic and traces every fact to its source
and timestamp without calling an LLM.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..repositories import (
    AnalysisRepository,
    InvestigationRepository,
    ObservationRepository,
    SketchRepository,
)
from .analysis_generation import (
    _as_list,
    _birth_text,
    _edge_props,
    _identifier_strings,
    _individuals,
    _label,
    _neighbors,
    _partial_display,
    _props,
    _role,
    _subject_emails,
    _subject_phones,
    _type,
    bullet_list,
    doc,
    heading,
    paragraph,
)
from .address_verdict import render_verdict_markdown, verdict_from_dossier_addresses
from .collection_base import SketchScopedService
from .provenance_service import _normalize_observation

_ROLE_PRIORITY = {
    "primary_subject": 0,
    "secondary_subject": 1,
    "family_member": 2,
    "candidate_subject": 3,
    "related_person": 4,
    "associate": 5,
    "witness": 6,
    "organization_contact": 7,
}

_ADDRESS_EDGE_LABELS = frozenset(
    {"LIVES_AT", "LIVED_AT", "RESIDES_AT", "OWNS", "BURIED_AT", "WORKED_AT"}
)
_FAMILY_EDGE_LABELS = frozenset(
    {
        "RELATED_TO",
        "MARRIED_TO",
        "SPOUSE_OF",
        "WIFE_OF",
        "HUSBAND_OF",
        "PARENT_OF",
        "MOTHER_OF",
        "FATHER_OF",
        "CHILD_OF",
        "SON_OF",
        "DAUGHTER_OF",
        "SIBLING_OF",
        "BROTHER_OF",
        "SISTER_OF",
    }
)
_ACCOUNT_TYPES = frozenset({"socialaccount", "socialmedia", "username", "website"})
_OTHER_ASSET_TYPES = frozenset(
    {"organization", "vehicle", "license", "property", "domain", "ip", "cryptowallet", "bankaccount"}
)


def _norm_name(name: str) -> str:
    """Normalize a person name for matching."""
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _safe_json(value: Any) -> Any:
    """Parse JSON strings best-effort, else return original value."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("{", "[")):
            try:
                return json.loads(text)
            except ValueError:
                return value
    return value


def _source_list(props: Dict[str, Any], edge_props: Optional[Dict[str, Any]] = None) -> List[str]:
    """Collect unique source names from node and/or edge properties."""
    found: List[str] = []
    for bag in (edge_props or {}, props):
        for key in ("sources", "source"):
            raw = bag.get(key)
            if isinstance(raw, list):
                for item in raw:
                    if item and str(item) not in found:
                        found.append(str(item))
            elif raw and str(raw) not in found:
                found.append(str(raw))
    return found


def _format_address(props: Dict[str, Any], fallback: str = "") -> str:
    """Format a Location property dict into a single readable address line."""
    parts = [
        str(props.get(k)).strip()
        for k in ("address", "street", "city", "state", "zip", "country")
        if props.get(k) and str(props.get(k)).strip()
    ]
    # Avoid duplicating country "US" when street/city/state/zip already present
    if len(parts) > 1 and parts[-1].upper() in ("US", "USA"):
        parts = parts[:-1]
    text = ", ".join(parts) if parts else fallback
    if props.get("address_partial") in (True, "true"):
        text += " (partial — house number masked at source)"
    return text


def _sort_address_key(item: Dict[str, Any]) -> Tuple[int, str, str]:
    """Sort current addresses first, then most recent valid_until/valid_from."""
    is_current = 0 if item.get("is_current") or item.get("relation") == "LIVES_AT" else 1
    end_key = str(item.get("valid_until") or item.get("valid_from") or "")
    # Descending date via negated char ordinal fallback isn't needed if we reverse dates separately;
    # keep deterministic ascending fallback within same priority.
    return (is_current, "" if not end_key else "0", item.get("full_address", "").lower())


def _collect_source_urls(props: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical profile/source URLs stored on a node."""
    urls: Dict[str, str] = {}
    if props.get("tps_url"):
        urls["TruePeopleSearch"] = str(props["tps_url"])
    # source_url_by_enricher (JSON map, Track I1) labels each
    # record URL with the enricher that owns its direct fetch.
    by_enricher = _safe_json(props.get("source_url_by_enricher"))
    if isinstance(by_enricher, dict):
        for k, v in by_enricher.items():
            if v and str(v) not in urls.values():
                urls[str(k)] = str(v)
    raw_map = _safe_json(props.get("source_urls"))
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            if v and str(v) not in urls.values():
                urls[str(k)] = str(v)
    elif isinstance(raw_map, list):
        for v in raw_map:
            if v and str(v) not in urls.values():
                urls[f"Source {len(urls) + 1}"] = str(v)
    if props.get("source_url") and str(props["source_url"]) not in urls.values():
        urls["Source"] = str(props["source_url"])
    return urls


def assemble_poi_dossier(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    observations: Sequence[Dict[str, Any]] = (),
    subject_id: Optional[str] = None,
    sketch_title: Optional[str] = None,
    investigation_name: Optional[str] = None,
    generated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a complete structured + Markdown dossier for the sketch's POI.

    Args:
        nodes: Graph node dicts (dumped ``GraphNode`` shape or normalized).
        edges: Graph edge dicts.
        observations: Normalized observation rows for the sketch.
        subject_id: Optional node ``id`` or ``uuid`` of the Individual to
            focus on; defaults to the primary subject (or top-ranked
            Individual).
        sketch_title: Optional sketch title for document metadata.
        investigation_name: Optional investigation name.
        generated_at: Optional ISO-8601 timestamp.

    Returns:
        Dict with ``subjects``, ``selected_subject_id``, ``dossier``,
        and ``markdown``.
    """
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    neighbor_map = _neighbors(nodes, edges)
    by_id = {str(n.get("id")): n for n in nodes if n.get("id") is not None}

    individuals: List[Dict[str, Any]] = []
    for node in _individuals(nodes):
        props = _props(node)
        if props.get("merged_into") or props.get("status") == "merged":
            continue
        nid = str(node.get("id") or "")
        role = _role(node) or "unknown"
        degree = len(neighbor_map.get(nid, []))
        individuals.append(
            {
                "node": node,
                "id": nid,
                "uuid": str(node.get("uuid") or props.get("uuid") or ""),
                "name": _label(node),
                "role": role,
                "enrichment_allowed": bool(props.get("enrichment_allowed")),
                "edge_count": degree,
            }
        )

    individuals.sort(
        key=lambda item: (
            _ROLE_PRIORITY.get(item["role"], 99),
            -item["edge_count"],
            item["name"].lower(),
        )
    )

    subjects_summary = [
        {
            "id": item["id"],
            "uuid": item["uuid"],
            "name": item["name"],
            "role": item["role"],
            "enrichment_allowed": item["enrichment_allowed"],
            "edge_count": item["edge_count"],
        }
        for item in individuals
    ]

    if not individuals:
        empty_md = "# POI Dossier\n\nNo individuals have been added to this sketch yet."
        return {
            "generated_at": generated_at,
            "sketch_title": sketch_title,
            "investigation_name": investigation_name,
            "subjects": [],
            "selected_subject_id": None,
            "dossier": None,
            "markdown": empty_md,
        }

    selected = individuals[0]
    if subject_id:
        for item in individuals:
            if subject_id in (item["id"], item["uuid"]):
                selected = item
                break

    anchor = selected["node"]
    anchor_id = selected["id"]
    anchor_uuid = selected["uuid"]
    anchor_props = _props(anchor)
    subject_name = selected["name"]
    pairs = neighbor_map.get(anchor_id, [])

    # --- Identity ---
    aliases: List[str] = []
    raw_aliases = _safe_json(anchor_props.get("aliases"))
    if isinstance(raw_aliases, list):
        aliases = [str(a).strip() for a in raw_aliases if a and str(a).strip()]
    elif isinstance(raw_aliases, str):
        aliases = [a.strip() for a in raw_aliases.split(",") if a.strip()]

    emp_history = [
        str(e).strip()
        for e in _as_list(_safe_json(anchor_props.get("employment_history")))
        if e and str(e).strip()
    ]
    schools = [
        str(s).strip()
        for s in _as_list(_safe_json(anchor_props.get("schools_attended")))
        if s and str(s).strip()
    ]
    degrees = [
        str(d).strip()
        for d in _as_list(_safe_json(anchor_props.get("degrees")))
        if d and str(d).strip()
    ]

    verification_info = _safe_json(anchor_props.get("identity_verification"))
    if not isinstance(verification_info, dict):
        verification_info = None

    photo_url = (
        anchor.get("nodeImage")
        or anchor_props.get("photo_url")
        or anchor_props.get("avatar_url")
        or anchor_props.get("src")
    )

    subject_block = {
        "id": anchor_id,
        "uuid": anchor_uuid,
        "name": subject_name,
        "first_name": anchor_props.get("first_name"),
        "middle_name": anchor_props.get("middle_name"),
        "last_name": anchor_props.get("last_name"),
        "maiden_name": anchor_props.get("maiden_name"),
        "aliases": aliases,
        "role": selected["role"],
        "enrichment_allowed": selected["enrichment_allowed"],
        "birth_date": anchor_props.get("birth_date"),
        "age": anchor_props.get("age"),
        "birth_summary": _birth_text(anchor_props),
        "dob_range": (
            anchor_props.get("dob_range")
            or anchor_props.get("dob_year_range")
            or anchor_props.get("birth_year_range")
        ),
        "gender": anchor_props.get("gender"),
        "marital_status": anchor_props.get("marital_status"),
        "is_deceased": bool(anchor_props.get("is_deceased")),
        "death_date": anchor_props.get("death_date"),
        "death_place": anchor_props.get("death_place"),
        "occupation": anchor_props.get("occupation"),
        "employer": anchor_props.get("employer"),
        "employment_history": emp_history,
        "education_level": anchor_props.get("education_level"),
        "schools_attended": schools,
        "degrees": degrees,
        "place_of_residence": anchor_props.get("place_of_residence"),
        "photo_url": str(photo_url) if photo_url else None,
        "tps_url": anchor_props.get("tps_url"),
        "source_urls": _collect_source_urls(anchor_props),
        "sources": _source_list(anchor_props),
        "collected_at": anchor_props.get("collected_at"),
        "verification": verification_info,
        "notes": anchor_props.get("notes"),
    }

    # --- Phones ---
    phones_by_norm: Dict[str, Dict[str, Any]] = {}
    phone_node_ids: List[str] = []
    for edge, neighbor in pairs:
        if _type(neighbor) != "phone":
            continue
        np = _props(neighbor)
        ep = _edge_props(edge)
        num = str(
            np.get("number") or np.get("phone_number") or np.get("value") or _label(neighbor)
        ).strip()
        if not num:
            continue
        phone_node_ids.append(str(neighbor.get("id") or ""))
        norm = re.sub(r"\D", "", num)[-10:] or num
        phones_by_norm[norm] = {
            "number": num,
            "node_id": str(neighbor.get("id") or ""),
            "carrier": np.get("carrier"),
            "line_type": np.get("line_type") or np.get("type"),
            "region": np.get("region"),
            "last_reported": ep.get("last_reported") or np.get("last_reported"),
            "possible_primary": bool(ep.get("possible_primary") or np.get("possible_primary")),
            "sources": _source_list(np, ep),
            "collected_at": ep.get("collected_at") or np.get("collected_at"),
        }
    for phone_str in _subject_phones(anchor, pairs):
        norm = re.sub(r"\D", "", phone_str)[-10:] or phone_str
        if norm not in phones_by_norm:
            phones_by_norm[norm] = {
                "number": phone_str,
                "node_id": None,
                "carrier": None,
                "line_type": None,
                "region": None,
                "last_reported": None,
                "possible_primary": False,
                "sources": _source_list(anchor_props),
                "collected_at": anchor_props.get("collected_at"),
            }
    phones = sorted(
        phones_by_norm.values(),
        key=lambda p: (not p["possible_primary"], p["number"]),
    )
    partial_phones = [
        _partial_display(e)
        for e in _as_list(_safe_json(anchor_props.get("partial_phones")))
        + _as_list(_safe_json(anchor_props.get("phone_prefixes_partial")))
    ]

    # --- Emails ---
    emails_by_norm: Dict[str, Dict[str, Any]] = {}
    for edge, neighbor in pairs:
        if _type(neighbor) != "email":
            continue
        np = _props(neighbor)
        ep = _edge_props(edge)
        addr = str(np.get("email") or np.get("value") or _label(neighbor)).strip()
        if not addr:
            continue
        emails_by_norm[addr.lower()] = {
            "email": addr,
            "node_id": str(neighbor.get("id") or ""),
            "sources": _source_list(np, ep),
            "collected_at": ep.get("collected_at") or np.get("collected_at"),
        }
    for email_str in _subject_emails(anchor, pairs):
        key = email_str.strip().lower()
        if key and key not in emails_by_norm:
            emails_by_norm[key] = {
                "email": email_str.strip(),
                "node_id": None,
                "sources": _source_list(anchor_props),
                "collected_at": anchor_props.get("collected_at"),
            }
    emails = sorted(emails_by_norm.values(), key=lambda e: e["email"].lower())
    partial_emails = [
        _partial_display(e)
        for e in _as_list(_safe_json(anchor_props.get("partial_emails")))
        + _as_list(_safe_json(anchor_props.get("masked_emails_partial")))
    ]

    completed_partials: List[str] = []
    for entry in _as_list(_safe_json(anchor_props.get("completed_partials"))):
        if isinstance(entry, dict):
            full = entry.get("full_value") or entry.get("completed_value") or entry.get("value") or ""
            mask = _partial_display(entry.get("partial") or entry)
            completed_partials.append(f"{mask} → {full}" if full else mask)
        else:
            completed_partials.append(str(entry))

    # --- Addresses (Where They Lived) ---
    addresses: List[Dict[str, Any]] = []
    seen_addr_keys: set = set()
    for edge, neighbor in pairs:
        if _type(neighbor) != "location":
            continue
        np = _props(neighbor)
        ep = _edge_props(edge)
        rel_label = str(edge.get("label") or edge.get("type") or "LOCATION").upper()
        full_addr = _format_address(np, fallback=_label(neighbor))
        norm_addr = re.sub(r"\s+", " ", full_addr.lower()).strip()
        dedup_key = f"{rel_label}:{norm_addr}"
        if dedup_key in seen_addr_keys:
            continue
        seen_addr_keys.add(dedup_key)

        loc_id = str(neighbor.get("id") or "")
        co_residents: List[str] = []
        property_details: List[str] = []
        for _e2, n2 in neighbor_map.get(loc_id, []):
            n2_id = str(n2.get("id") or "")
            if n2_id == anchor_id:
                continue
            n2_type = _type(n2)
            if n2_type == "individual":
                co_residents.append(_label(n2))
            elif n2_type in ("property", "organization"):
                property_details.append(_label(n2))

        for prop_key in ("owner", "parcel_id", "assessed_value", "property_type"):
            if np.get(prop_key):
                property_details.append(f"{prop_key}: {np[prop_key]}")

        is_current = bool(
            ep.get("is_current") in (True, "true") or rel_label == "LIVES_AT"
        )
        addresses.append(
            {
                "node_id": loc_id,
                "full_address": full_addr,
                "address": np.get("address") or np.get("street"),
                "city": np.get("city"),
                "state": np.get("state"),
                "zip": np.get("zip"),
                "relation": rel_label,
                "is_current": is_current,
                "valid_from": ep.get("valid_from") or np.get("valid_from"),
                "valid_until": ep.get("valid_until") or np.get("valid_until"),
                "reported_period": ep.get("reported_period_raw") or np.get("reported_period"),
                "address_partial": bool(np.get("address_partial") in (True, "true")),
                "latitude": np.get("latitude") or np.get("lat"),
                "longitude": np.get("longitude") or np.get("lon") or np.get("lng"),
                "co_residents": sorted(set(co_residents)),
                "property_details": property_details,
                "sources": _source_list(np, ep),
                "collected_at": ep.get("collected_at") or np.get("collected_at"),
            }
        )

    # Also include inline current_address / previous_addresses props if no Location node captured them
    for prop_key, rel_label, is_curr in (
        ("current_address", "LIVES_AT", True),
        ("previous_addresses", "LIVED_AT", False),
    ):
        raw_val = _safe_json(anchor_props.get(prop_key))
        items = raw_val if isinstance(raw_val, list) else ([raw_val] if raw_val else [])
        for entry in items:
            if not isinstance(entry, dict):
                continue
            full_addr = _format_address(entry)
            if not full_addr:
                continue
            norm_addr = re.sub(r"\s+", " ", full_addr.lower()).strip()
            if any(norm_addr in a["full_address"].lower() for a in addresses):
                continue
            addresses.append(
                {
                    "node_id": None,
                    "full_address": full_addr,
                    "address": entry.get("address") or entry.get("street"),
                    "city": entry.get("city"),
                    "state": entry.get("state"),
                    "zip": entry.get("zip"),
                    "relation": rel_label,
                    "is_current": is_curr,
                    "valid_from": entry.get("valid_from"),
                    "valid_until": entry.get("valid_until"),
                    "reported_period": None,
                    "address_partial": False,
                    "latitude": entry.get("latitude"),
                    "longitude": entry.get("longitude"),
                    "co_residents": [],
                    "property_details": [],
                    "sources": _source_list(anchor_props),
                    "collected_at": anchor_props.get("collected_at"),
                }
            )

    addresses.sort(
        key=lambda a: (
            0 if a["is_current"] else 1,
            str(a.get("valid_until") or a.get("valid_from") or ""),
            a["full_address"].lower(),
        )
    )
    # Put dated previous addresses newest-first after current addresses
    curr_addrs = [a for a in addresses if a["is_current"]]
    prior_addrs = sorted(
        [a for a in addresses if not a["is_current"]],
        key=lambda a: (
            str(a.get("valid_until") or a.get("valid_from") or ""),
            a["full_address"].lower(),
        ),
        reverse=True,
    )
    addresses = curr_addrs + prior_addrs

    # --- Family & Linked People ---
    family: List[Dict[str, Any]] = []
    associates: List[Dict[str, Any]] = []
    seen_person_ids: set = {anchor_id}

    for edge, neighbor in pairs:
        if _type(neighbor) != "individual":
            continue
        nid = str(neighbor.get("id") or "")
        np = _props(neighbor)
        ep = _edge_props(edge)
        rel_label = str(edge.get("label") or edge.get("type") or "RELATED").upper()
        n_phones = _subject_phones(neighbor, neighbor_map.get(nid, []))
        n_emails = _subject_emails(neighbor, neighbor_map.get(nid, []))
        entry = {
            "id": nid,
            "uuid": str(neighbor.get("uuid") or np.get("uuid") or ""),
            "name": _label(neighbor),
            "relationship": ep.get("relationship") or rel_label,
            "edge_label": rel_label,
            # Direction matters for kinship derivation: PARENT_OF
            # incoming (other -> subject) means the other person is
            # the subject's parent; outgoing means the subject is
            # the parent.
            "direction": (
                "outgoing"
                if str(edge.get("source") or "") == anchor_id
                else "incoming"
            ),
            "basis": ep.get("relationship_basis") or ep.get("basis"),
            "age": np.get("age"),
            "birth_date": np.get("birth_date"),
            "death_date": np.get("death_date"),
            "role": _role(neighbor) or "related_person",
            "tps_url": np.get("tps_url"),
            "source_url": np.get("source_url"),
            "phones": n_phones,
            "emails": n_emails,
            "needs_review": bool(ep.get("needs_review") in (True, "true")),
            "cited_text": ep.get("cited_text"),
            "holder_kind": ep.get("holder_kind") or np.get("holder_kind"),
            "temporal_relevance": ep.get("temporal_relevance") or np.get("temporal_relevance"),
            "temporal_basis": np.get("temporal_basis"),
            "sources": _source_list(np, ep),
        }
        seen_person_ids.add(nid)
        if rel_label in _FAMILY_EDGE_LABELS:
            family.append(entry)
        else:
            associates.append(entry)

    # Also surface 2-hop people connected via shared Phone / Email / Location
    for edge, mid in pairs:
        mid_type = _type(mid)
        if mid_type not in ("phone", "email", "location"):
            continue
        mid_id = str(mid.get("id") or "")
        mid_label = _label(mid)
        for e2, other in neighbor_map.get(mid_id, []):
            oid = str(other.get("id") or "")
            if oid in seen_person_ids or _type(other) != "individual":
                continue
            op = _props(other)
            if op.get("merged_into") or op.get("status") == "merged":
                continue
            ep2 = _edge_props(e2)
            seen_person_ids.add(oid)
            associates.append(
                {
                    "id": oid,
                    "uuid": str(other.get("uuid") or op.get("uuid") or ""),
                    "name": _label(other),
                    "relationship": f"Shared {mid_type}: {mid_label}",
                    "basis": "shared_identifier" if mid_type in ("phone", "email") else "co_residence",
                    "age": op.get("age"),
                    "birth_date": op.get("birth_date"),
                    "death_date": op.get("death_date"),
                    "role": _role(other) or "related_person",
                    "tps_url": op.get("tps_url"),
                    "source_url": op.get("source_url"),
                    "phones": [],
                    "emails": [],
                    "needs_review": bool(op.get("needs_review") in (True, "true")),
                    "cited_text": None,
                    "holder_kind": ep2.get("holder_kind") or op.get("holder_kind"),
                    "temporal_relevance": ep2.get("temporal_relevance") or op.get("temporal_relevance"),
                    "temporal_basis": op.get("temporal_basis"),
                    "sources": _source_list(op, ep2),
                }
            )

    family.sort(key=lambda p: p["name"].lower())
    associates.sort(key=lambda p: p["name"].lower())

    # --- Accounts, Usernames, Websites ---
    accounts: List[Dict[str, Any]] = []
    seen_acct_ids: set = set()
    for uname in _identifier_strings(anchor_props.get("usernames")):
        accounts.append(
            {
                "platform": "Username",
                "username": uname,
                "url": None,
                "via": subject_name,
                "node_type": "username",
                "node_id": None,
                "sources": _source_list(anchor_props),
            }
        )
    for prof_url in _identifier_strings(anchor_props.get("social_media_profiles")):
        accounts.append(
            {
                "platform": "Social Profile",
                "username": prof_url,
                "url": prof_url if str(prof_url).startswith("http") else None,
                "via": subject_name,
                "node_type": "socialaccount",
                "node_id": None,
                "sources": _source_list(anchor_props),
            }
        )

    def _add_account(node_obj: Dict[str, Any], edge_obj: Dict[str, Any], via: str) -> None:
        nid = str(node_obj.get("id") or "")
        if nid in seen_acct_ids:
            return
        seen_acct_ids.add(nid)
        np = _props(node_obj)
        ep = _edge_props(edge_obj)
        ntype = _type(node_obj)
        accounts.append(
            {
                "platform": str(np.get("platform") or np.get("site") or np.get("title") or ntype),
                "username": str(np.get("username") or np.get("value") or _label(node_obj)),
                "url": np.get("profile_url") or np.get("url"),
                "via": via,
                "node_type": ntype,
                "node_id": nid,
                "sources": _source_list(np, ep),
            }
        )

    for edge, neighbor in pairs:
        if _type(neighbor) in _ACCOUNT_TYPES:
            _add_account(neighbor, edge, subject_name)
    for _edge, mid in pairs:
        mid_id = str(mid.get("id") or "")
        mid_label = _label(mid)
        for e2, other in neighbor_map.get(mid_id, []):
            if str(other.get("id") or "") == anchor_id:
                continue
            if _type(other) in _ACCOUNT_TYPES:
                _add_account(other, e2, mid_label)

    # --- Court Cases ---
    court_cases: List[Dict[str, Any]] = []
    seen_case_ids: set = set()
    for edge, neighbor in pairs:
        if _type(neighbor) != "courtcase":
            continue
        nid = str(neighbor.get("id") or "")
        if nid in seen_case_ids:
            continue
        seen_case_ids.add(nid)
        np = _props(neighbor)
        ep = _edge_props(edge)
        court_cases.append(
            {
                "node_id": nid,
                "case_number": str(np.get("case_number") or _label(neighbor)),
                "case_type": np.get("case_type"),
                "status": np.get("status"),
                "filing_date": np.get("filing_date"),
                "court": np.get("court"),
                "parties": np.get("parties"),
                "summary": np.get("summary") or np.get("description"),
                "detail_url": np.get("detail_url") or np.get("url") or np.get("source_url"),
                "sources": _source_list(np, ep),
            }
        )
    court_cases.sort(key=lambda c: str(c.get("filing_date") or c["case_number"]), reverse=True)

    # --- Organizations, Vehicles, Licenses, Domains, IPs, Properties ---
    other_entities: List[Dict[str, Any]] = []
    for edge, neighbor in pairs:
        ntype = _type(neighbor)
        if ntype not in _OTHER_ASSET_TYPES:
            continue
        np = _props(neighbor)
        ep = _edge_props(edge)
        rel = str(edge.get("label") or edge.get("type") or "")
        detail_parts = [
            f"{k}: {np[k]}"
            for k in ("role", "title", "domain", "address", "license_number", "plate", "make", "model")
            if np.get(k)
        ]
        other_entities.append(
            {
                "node_id": str(neighbor.get("id") or ""),
                "type": ntype,
                "label": _label(neighbor),
                "relation": rel,
                "details": ", ".join(detail_parts),
                "sources": _source_list(np, ep),
            }
        )

    # --- Documents & Images ---
    documents: List[Dict[str, Any]] = []
    images: List[Dict[str, Any]] = []
    for edge, neighbor in pairs:
        ntype = _type(neighbor)
        np = _props(neighbor)
        ep = _edge_props(edge)
        nid = str(neighbor.get("id") or "")
        if ntype == "document":
            desc = str(np.get("description") or np.get("content") or np.get("text") or "")
            documents.append(
                {
                    "node_id": nid,
                    "title": str(np.get("title") or _label(neighbor)),
                    "doc_type": np.get("doc_type") or "document",
                    "author": np.get("author"),
                    "created_date": np.get("created_date") or np.get("collected_at"),
                    "source_url": np.get("source_url") or np.get("url"),
                    "preview": desc[:500] + ("..." if len(desc) > 500 else ""),
                    "sources": _source_list(np, ep),
                }
            )
        elif ntype in ("image", "photo", "media"):
            images.append(
                {
                    "node_id": nid,
                    "label": _label(neighbor),
                    "url": neighbor.get("nodeImage") or np.get("url") or np.get("source_url"),
                    "sources": _source_list(np, ep),
                }
            )

    # --- Observations for this POI ---
    poi_observations: List[Dict[str, Any]] = []
    for obs in observations:
        if anchor_uuid and str(obs.get("node_uuid") or "") == anchor_uuid:
            poi_observations.append(
                {
                    "property_name": obs.get("property_name"),
                    "value_text": obs.get("value_text"),
                    "source": obs.get("source"),
                    "classification": obs.get("classification"),
                    "observed_at": obs.get("observed_at"),
                }
            )

    # --- Open Questions / Review Flags ---
    open_questions: List[Dict[str, str]] = []
    for edge, neighbor in pairs:
        ep = _edge_props(edge)
        if ep.get("needs_review") in (True, "true"):
            open_questions.append(
                {
                    "kind": "needs_review",
                    "summary": (
                        f"Relationship to {_label(neighbor)} "
                        f"({ep.get('relationship') or edge.get('label')}) needs review"
                    ),
                    "detail": str(ep.get("cited_text") or ""),
                }
            )
    if anchor_props.get("needs_review") in (True, "true"):
        open_questions.append(
            {
                "kind": "node_flagged",
                "summary": "Subject node flagged for investigator review",
                "detail": str(anchor_props.get("review_reason") or ""),
            }
        )
    for p in partial_phones:
        open_questions.append(
            {"kind": "partial_phone", "summary": f"Uncompleted partial phone: {p}", "detail": ""}
        )
    for e in partial_emails:
        open_questions.append(
            {"kind": "partial_email", "summary": f"Uncompleted partial email: {e}", "detail": ""}
        )
    for a in addresses:
        if a["address_partial"]:
            open_questions.append(
                {
                    "kind": "partial_address",
                    "summary": f"Partial address needs completion: {a['full_address']}",
                    "detail": "",
                }
            )
    same_name_count = sum(
        1
        for item in individuals
        if item["id"] != anchor_id and _norm_name(item["name"]) == _norm_name(subject_name)
    )
    if same_name_count:
        open_questions.append(
            {
                "kind": "possible_duplicate",
                "summary": (
                    f"{same_name_count} other Individual node(s) share the name {subject_name}"
                ),
                "detail": "Run merge resolution to confirm whether they represent the same person.",
            }
        )

    counts = {
        "phones": len(phones),
        "emails": len(emails),
        "addresses": len(addresses),
        "family": len(family),
        "associates": len(associates),
        "accounts": len(accounts),
        "court_cases": len(court_cases),
        "other_entities": len(other_entities),
        "documents": len(documents),
        "images": len(images),
        "observations": len(poi_observations),
        "open_questions": len(open_questions),
    }

    dossier = {
        "subject": subject_block,
        "phones": phones,
        "partial_phones": partial_phones,
        "emails": emails,
        "partial_emails": partial_emails,
        "completed_partials": completed_partials,
        "addresses": addresses,
        "address_verdict": verdict_from_dossier_addresses(
            addresses, subject_names=[subject_name]
        ),
        "family": family,
        "associates": associates,
        "accounts": accounts,
        "court_cases": court_cases,
        "other_entities": other_entities,
        "documents": documents,
        "images": images,
        "observations": poi_observations[:100],
        "open_questions": open_questions,
        "counts": counts,
    }

    markdown = render_dossier_markdown(
        dossier,
        sketch_title=sketch_title,
        investigation_name=investigation_name,
        generated_at=generated_at,
    )
    return {
        "generated_at": generated_at,
        "sketch_title": sketch_title,
        "investigation_name": investigation_name,
        "subjects": subjects_summary,
        "selected_subject_id": anchor_id,
        "dossier": dossier,
        "markdown": markdown,
    }


def render_dossier_markdown(
    dossier: Dict[str, Any],
    *,
    sketch_title: Optional[str] = None,
    investigation_name: Optional[str] = None,
    generated_at: Optional[str] = None,
) -> str:
    """Render a structured POI dossier dict as a clean Markdown document."""
    sub = dossier["subject"]
    lines: List[str] = [f"# PERSON - {sub['name']}", "", "## Summary", "", f"Deterministic dossier for {sub['name']} from sketch data only; every line traces to recorded sources.", ""]
    meta_bits = []
    if investigation_name:
        meta_bits.append(f"Investigation: {investigation_name}")
    if sketch_title:
        meta_bits.append(f"Sketch: {sketch_title}")
    if generated_at:
        meta_bits.append(f"Updated: {generated_at[:19]}Z")
    if meta_bits:
        lines.extend([" · ".join(meta_bits), ""])

    lines.append("## Identity / Identifiers")
    id_bits = [f"Role: {sub['role']}"]
    if sub.get("birth_summary") and sub["birth_summary"] != "not recorded":
        id_bits.append(f"Birth/Age: {sub['birth_summary']}")
    if sub.get("gender"):
        id_bits.append(f"Gender: {sub['gender']}")
    if sub.get("maiden_name"):
        id_bits.append(f"Maiden name: {sub['maiden_name']}")
    if sub.get("is_deceased") or sub.get("death_date"):
        id_bits.append(f"Deceased: {sub.get('death_date') or 'yes'}")
    lines.append("- " + "; ".join(id_bits))
    if sub.get("aliases"):
        lines.append(f"- Aliases: {', '.join(sub['aliases'])}")
    if sub.get("occupation") or sub.get("employer"):
        occ = " — ".join(x for x in (sub.get("occupation"), sub.get("employer")) if x)
        lines.append(f"- Occupation / Employer: {occ}")
    if sub.get("employment_history"):
        lines.append(f"- Employment history: {', '.join(sub['employment_history'])}")
    if sub.get("schools_attended") or sub.get("degrees"):
        edu = ", ".join(sub.get("schools_attended", []) + sub.get("degrees", []))
        lines.append(f"- Education: {edu}")
    if sub.get("source_urls"):
        for label, url in sub["source_urls"].items():
            lines.append(f"- Source link ({label}): {url}")
    if sub.get("notes"):
        lines.append(f"- Notes: {sub['notes']}")
    lines.append("")

    if dossier.get("address_verdict"):
        lines.extend(render_verdict_markdown(dossier["address_verdict"]))
    lines.append("## Addresses")
    lines.append("Chronological by recorded period; sources in brackets.")
    if dossier["addresses"]:
        for a in dossier["addresses"]:
            tag = "CURRENT" if a["is_current"] else a["relation"]
            dates = ""
            if a.get("valid_from") or a.get("valid_until"):
                dates = f" ({a.get('valid_from') or '?'} → {a.get('valid_until') or 'present'})"
            elif a.get("reported_period"):
                dates = f" ({a['reported_period']})"
            src = f" [{', '.join(a['sources'])}]" if a.get("sources") else ""
            lines.append(f"- [{tag}] {a['full_address']}{dates}{src}")
            if a.get("co_residents"):
                lines.append(f"  - Co-residents: {', '.join(a['co_residents'])}")
            if a.get("property_details"):
                lines.append(f"  - Property: {', '.join(a['property_details'])}")
    else:
        lines.append("- None recorded")
    lines.append("")

    lines.append("## Phones")
    if dossier["phones"]:
        for p in dossier["phones"]:
            extra = [x for x in (p.get("carrier"), p.get("line_type"), p.get("region")) if x]
            if p.get("last_reported"):
                extra.append(f"last reported {p['last_reported']}")
            if p.get("possible_primary"):
                extra.append("possible primary")
            src = f" [{', '.join(p['sources'])}]" if p.get("sources") else ""
            lines.append(
                f"- {p['number']}" + (f" ({'; '.join(extra)})" if extra else "") + src
            )
    else:
        lines.append("- None recorded")
    if dossier.get("partial_phones"):
        lines.append(f"- Partial phones: {', '.join(dossier['partial_phones'])}")
    lines.append("")

    lines.append("## Emails")
    if dossier["emails"]:
        for e in dossier["emails"]:
            src = f" [{', '.join(e['sources'])}]" if e.get("sources") else ""
            lines.append(f"- {e['email']}{src}")
    else:
        lines.append("- None recorded")
    if dossier.get("partial_emails"):
        lines.append(f"- Partial emails: {', '.join(dossier['partial_emails'])}")
    if dossier.get("completed_partials"):
        lines.append(f"- Completed partials: {', '.join(dossier['completed_partials'])}")
    lines.append("")

    lines.append("## Family & Relationships")
    if dossier["family"]:
        for fam in dossier["family"]:
            bits = [f"{fam['name']} ({fam['relationship']})"]
            if fam.get("age") is not None:
                bits.append(f"age {fam['age']}")
            if fam.get("birth_date"):
                bits.append(f"b. {fam['birth_date']}")
            if fam.get("death_date"):
                bits.append(f"d. {fam['death_date']}")
            if fam.get("tps_url"):
                bits.append(f"TPS: {fam['tps_url']}")
            lines.append("- " + " — ".join(bits))
    else:
        lines.append("- None recorded")
    lines.append("")

    lines.append("## Associates")
    if dossier["associates"]:
        for assoc in dossier["associates"]:
            bits = [f"{assoc['name']} ({assoc['relationship']})"]
            if assoc.get("temporal_relevance"):
                bits.append(assoc["temporal_relevance"])
            if assoc.get("tps_url"):
                bits.append(f"TPS: {assoc['tps_url']}")
            lines.append("- " + " — ".join(bits))
    else:
        lines.append("- None recorded")
    lines.append("")

    lines.append("## Court Records")
    if dossier["court_cases"]:
        for case in dossier["court_cases"]:
            bits = [case["case_number"]]
            for k in ("case_type", "status", "filing_date", "court"):
                if case.get(k):
                    bits.append(str(case[k]))
            if case.get("detail_url"):
                bits.append(str(case["detail_url"]))
            lines.append("- " + " — ".join(bits))
    else:
        lines.append("- None recorded")
    lines.append("")

    lines.append("## Social Media")
    if dossier["accounts"]:
        for acct in dossier["accounts"]:
            target = acct.get("url") or acct.get("username")
            lines.append(f"- {acct['platform']}: {target} (via {acct['via']})")
    else:
        lines.append("- None recorded")
    lines.append("")

    if dossier["other_entities"]:
        lines.append("## Organizations, Property & Other Linked Entities")
        for ent in dossier["other_entities"]:
            extra = f" ({ent['details']})" if ent.get("details") else ""
            lines.append(f"- [{ent['type']}] {ent['label']} — {ent['relation']}{extra}")
        lines.append("")

    lines.append("## Documents & Evidence")
    if dossier["documents"]:
        for d in dossier["documents"]:
            lines.append(f"- {d['title']} ({d['doc_type']})")
    else:
        lines.append("- None recorded")
    lines.append("")

    lines.append("## Pending OSINT")
    if dossier["open_questions"]:
        for q in dossier["open_questions"]:
            detail = f" — {q['detail']}" if q.get("detail") else ""
            lines.append(f"- {q['summary']}{detail}")
    else:
        lines.append("- None flagged")
    lines.append("")

    all_sources = sorted(
        {
            str(src)
            for group in (
                dossier.get("phones") or [],
                dossier.get("emails") or [],
                dossier.get("addresses") or [],
                dossier.get("family") or [],
                dossier.get("associates") or [],
                dossier.get("court_cases") or [],
            )
            for item in group
            for src in (item.get("sources") or [])
        }
    )
    lines.append("## Sources")
    if all_sources:
        for src in all_sources:
            lines.append(f"- source/{src.lower().replace(' ', '-')}")
    else:
        lines.append("- None recorded")
    lines.append("")

    lines.append("## Confidence Assessment")
    lines.append(
        "- Deterministic grades: high = 2+ sources, medium = "
        "single source, low = unsourced/partial. Per-fact "
        "sources are bracketed above; see the LLM dossier "
        "(Build dossier) for per-area grades."
    )
    lines.append("")

    return "\n".join(lines)


def render_dossier_tiptap(
    dossier: Dict[str, Any],
    *,
    sketch_title: Optional[str] = None,
    investigation_name: Optional[str] = None,
    generated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Render a structured POI dossier into a TipTap document for Analysis storage."""
    sub = dossier["subject"]
    blocks: List[Dict[str, Any]] = [
        heading(1, f"POI Dossier: {sub['name']}"),
        paragraph(
            " · ".join(
                bit
                for bit in (
                    f"Investigation: {investigation_name}" if investigation_name else None,
                    f"Sketch: {sketch_title}" if sketch_title else None,
                    f"Updated: {(generated_at or '')[:19]}Z" if generated_at else None,
                )
                if bit
            )
            or "Generated from sketch graph data."
        ),
        heading(2, "Identity & Background"),
    ]
    id_items: List[Any] = [
        [("Role: ", True), (str(sub.get("role") or "unknown"), False)],
        [("Birth / Age: ", True), (str(sub.get("birth_summary") or "not recorded"), False)],
    ]
    if sub.get("aliases"):
        id_items.append([("Aliases: ", True), (", ".join(sub["aliases"]), False)])
    if sub.get("occupation") or sub.get("employer"):
        occ = " — ".join(x for x in (sub.get("occupation"), sub.get("employer")) if x)
        id_items.append([("Occupation / Employer: ", True), (occ, False)])
    for label, url in (sub.get("source_urls") or {}).items():
        id_items.append([(f"Profile Link ({label}): ", True), (url, False)])
    if sub.get("notes"):
        id_items.append([("Notes: ", True), (str(sub["notes"]), False)])
    blocks.append(bullet_list(id_items))

    def _add_list_section(title: str, items: List[str], empty_msg: str) -> None:
        blocks.append(heading(2, title))
        if items:
            blocks.append(bullet_list(items))
        else:
            blocks.append(paragraph(empty_msg))

    _add_list_section(
        "Phone Numbers",
        [
            p["number"]
            + (
                f" ({'; '.join(x for x in (p.get('carrier'), p.get('line_type'), p.get('region')) if x)})"
                if any(p.get(k) for k in ("carrier", "line_type", "region"))
                else ""
            )
            + (f" — last reported {p['last_reported']}" if p.get("last_reported") else "")
            for p in dossier["phones"]
        ],
        "No phone numbers recorded.",
    )
    _add_list_section(
        "Email Addresses",
        [e["email"] for e in dossier["emails"]],
        "No email addresses recorded.",
    )
    _add_list_section(
        "Where They Lived (Addresses)",
        [
            f"[{'CURRENT' if a['is_current'] else a['relation']}] {a['full_address']}"
            + (
                f" ({a.get('valid_from') or '?'} → {a.get('valid_until') or 'present'})"
                if a.get("valid_from") or a.get("valid_until")
                else ""
            )
            for a in dossier["addresses"]
        ],
        "No addresses recorded.",
    )
    _add_list_section(
        "Family & Relatives",
        [
            f"{f['name']} ({f['relationship']})"
            + (f" — age {f['age']}" if f.get("age") is not None else "")
            + (f" — TPS: {f['tps_url']}" if f.get("tps_url") else "")
            for f in dossier["family"]
        ],
        "No family relationships recorded.",
    )
    _add_list_section(
        "Associates & Linked Persons",
        [
            f"{a['name']} ({a['relationship']})"
            + (f" — {a['temporal_relevance']}" if a.get("temporal_relevance") else "")
            + (f" — TPS: {a['tps_url']}" if a.get("tps_url") else "")
            for a in dossier["associates"]
        ],
        "No associates recorded.",
    )
    _add_list_section(
        "Online Accounts & Profiles",
        [f"{a['platform']}: {a.get('url') or a.get('username')} (via {a['via']})" for a in dossier["accounts"]],
        "No online accounts recorded.",
    )
    _add_list_section(
        "Court Cases & Legal Records",
        [
            " — ".join(
                str(x)
                for x in (c["case_number"], c.get("case_type"), c.get("status"), c.get("filing_date"), c.get("court"))
                if x
            )
            for c in dossier["court_cases"]
        ],
        "No court cases recorded.",
    )
    _add_list_section(
        "Documents & Evidence",
        [f"{d['title']} ({d['doc_type']})" for d in dossier["documents"]],
        "No documents recorded.",
    )
    _add_list_section(
        "Open Questions & Review Flags",
        [q["summary"] for q in dossier["open_questions"]],
        "No open questions flagged.",
    )
    return doc(blocks)


class DossierService(SketchScopedService):
    """Read and persist structured POI dossiers for a sketch."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        observation_repo: ObservationRepository,
        analysis_repo: AnalysisRepository,
        graph_service_factory=None,
        **kwargs: Any,
    ):
        super().__init__(
            db,
            sketch_repo,
            investigation_repo,
            graph_service_factory=graph_service_factory,
            **kwargs,
        )
        self._observation_repo = observation_repo
        self._analysis_repo = analysis_repo

    def get_dossier(
        self,
        sketch_id: UUID,
        user_id: UUID,
        subject_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build the live POI dossier payload for a sketch."""
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        investigation = self._investigation_repo.get_by_id(sketch.investigation_id)
        graph = self._get_graph(sketch_id)
        dumped = graph.model_dump(mode="json", serialize_as_any=True)
        nodes: List[Dict[str, Any]] = dumped.get("nodes") or []
        edges: List[Dict[str, Any]] = dumped.get("edges") or []

        observation_rows = self._observation_repo.get_by_sketch(sketch_id, limit=5000)
        observations = []
        for row in observation_rows:
            normalized = _normalize_observation(row)
            normalized["node_uuid"] = str(getattr(row, "node_uuid", "") or "")
            observations.append(normalized)

        payload = assemble_poi_dossier(
            nodes,
            edges,
            observations=observations,
            subject_id=subject_id,
            sketch_title=sketch.title,
            investigation_name=investigation.name if investigation else None,
        )
        payload["sketch_id"] = str(sketch_id)
        payload["investigation_id"] = str(sketch.investigation_id)
        return payload

    def save_dossier_analysis(
        self,
        sketch_id: UUID,
        user_id: UUID,
        subject_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create or update the POI's Analysis document from current graph data."""
        payload = self.get_dossier(sketch_id, user_id, subject_id=subject_id)
        dossier = payload.get("dossier")
        if not dossier:
            return {"saved": False, "reason": "No individuals found in sketch."}

        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        subject_name = dossier["subject"]["name"]
        title = f"POI Dossier — {subject_name}"
        content = render_dossier_tiptap(
            dossier,
            sketch_title=payload.get("sketch_title"),
            investigation_name=payload.get("investigation_name"),
            generated_at=payload.get("generated_at"),
        )
        description = (
            f"Auto-updated dossier for {subject_name}: "
            f"{dossier['counts']['phones']} phone(s), "
            f"{dossier['counts']['emails']} email(s), "
            f"{dossier['counts']['addresses']} address(es), "
            f"{dossier['counts']['family']} family, "
            f"{dossier['counts']['associates']} associate(s)."
        )

        from .analysis_service import create_analysis_service

        analysis_service = create_analysis_service(self._db)
        existing = next(
            (
                row
                for row in self._analysis_repo.get_by_investigation(sketch.investigation_id)
                if row.title == title
            ),
            None,
        )
        if existing is not None:
            updated = analysis_service.update(
                analysis_id=existing.id,
                user_id=user_id,
                title=title,
                description=description,
                content=content,
            )
            return {
                "saved": True,
                "updated": True,
                "analysis_id": str(updated.id),
                "title": updated.title,
                "subject": subject_name,
            }

        created = analysis_service.create(
            title=title,
            description=description,
            content=content,
            investigation_id=sketch.investigation_id,
            owner_id=user_id,
        )
        return {
            "saved": True,
            "updated": False,
            "analysis_id": str(created.id),
            "title": created.title,
            "subject": subject_name,
        }


def create_dossier_service(db: Session) -> DossierService:
    """Build a DossierService with its repositories."""
    return DossierService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        ObservationRepository(db),
        AnalysisRepository(db),
    )


def sync_primary_dossier_for_sketch(
    db: Session,
    sketch_id: UUID | str,
    user_id: Optional[UUID | str],
) -> Optional[Dict[str, Any]]:
    """Best-effort post-enrichment refresh of the primary POI dossier Analysis."""
    if not sketch_id or not user_id:
        return None
    try:
        sketch_uuid = sketch_id if isinstance(sketch_id, UUID) else UUID(str(sketch_id))
        user_uuid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
        return create_dossier_service(db).save_dossier_analysis(sketch_uuid, user_uuid)
    except Exception:  # noqa: BLE001 - dossier sync must never break enrichment jobs
        return None
