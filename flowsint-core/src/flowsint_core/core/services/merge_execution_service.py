"""Merge execution: fold a duplicate node into its canonical node.

A merge removes the duplicate from the graph without losing
information:

- Properties merge into the canonical node (host-computed
  ``merged_properties`` when supplied, else a lossless core-side
  union merge: non-empty wins, later ``collected_at`` wins
  conflicts, list fields and aliases union, both names kept).
- Every relationship touching the duplicate is re-created on the
  canonical node with its original properties (reported dates,
  validity periods, holder kinds survive); when the canonical
  already has the same relationship, the properties merge instead
  of duplicating the edge.
- Observations, subject designations, collection memberships, and
  relationship classifications re-point to the canonical node /
  replacement relationships.
- The duplicate node is then soft-deleted (``deleted_at``), so it
  disappears from the graph while remaining recoverable, and a
  full snapshot of the duplicate (properties + relationships) is
  stored in the execution report and audit record.

The caller records the returned report on the merge candidate;
``status`` is ``success``, ``partial_failure`` (some step warned),
or ``failed`` (nothing was changed).
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import AuditActorType, CollectionMemberType
from ..graph import create_graph_service
from ..graph.types import node_props_dict
from ..models import CollectionMember, Observation, PrimarySubject
from ..repositories import SketchRepository
from .audit_service import AuditService, create_audit_service
from .base import BaseService
from .exceptions import NotFoundError, ValidationError

# Relationship labels that are merge bookkeeping, never re-pointed.
_BOOKKEEPING_LABELS = {"MERGED_INTO", "NEEDS_REVIEW"}

# Node properties never copied from a duplicate.
_IDENTITY_FIELDS = {
    "element_id", "id", "node_type", "nodeType", "nodeLabel",
    "node_label", "sketch_id", "uuid",
}
_BOOKKEEPING_FIELDS = {
    "merged_into", "status", "needs_review", "review_reason",
    "distinct_from", "merge_operation_id", "deleted_at",
    # Track K: variant-suspect stamps are resolved by the merge
    # itself; distinct-person evidence is moot once merged.
    "variant_suspect_of", "variant_suspect_reason",
    "distinct_person_evidence",
}
_LIST_FIELDS = {
    "aliases", "alias", "phone_numbers", "phones", "emails",
    "addresses", "sources",
}
_JSON_LIST_FIELDS = {
    "partial_phones", "partial_emails", "completed_partials",
    "partial_addresses", "address_evidence", "identifier_evidence",
}

# Subject-role strength for merge transfer (higher wins).
_ROLE_RANK = {
    "primary_subject": 5,
    "family_member": 4,
    "secondary_subject": 3,
    "related_person": 2,
    "candidate_subject": 1,
    "associate": 1,
    "witness": 1,
    "organization_contact": 1,
}

# Identity fields where an investigator-seeded side always wins a
# merge conflict, regardless of collected_at (seed facts are
# authoritative; enricher data never overwrites them).
_SEED_IDENTITY_FIELDS = {
    "full_name", "first_name", "middle_name", "last_name",
    "birth_date", "current_address", "place_of_residence",
    "seed_anchors", "known_addresses", "prior_cities",
    "employment", "descriptors",
}


def _is_investigator_seeded(props: Dict[str, Any]) -> bool:
    """True when a node's provenance includes investigator_seed."""
    sources = props.get("sources")
    if isinstance(sources, (list, tuple)) and "investigator_seed" in sources:
        return True
    return str(props.get("source") or "") == "investigator_seed"


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(value: Any) -> datetime:
    """Parse an ISO timestamp, defaulting to epoch on failure."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _as_list(value: Any) -> List[Any]:
    """Coerce a property value to a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except (ValueError, TypeError):
            pass
        return [value] if value else []
    return [value]


def _union_values(a: Any, b: Any) -> List[Any]:
    """Union two list-ish values, preserving order, deduped by text."""
    out: List[Any] = []
    seen = set()
    for item in _as_list(a) + _as_list(b):
        key = json.dumps(item, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


# Nickname -> formal first name, for the formal-name preference
# inside canonical-identity enforcement (Track K4).
_NICKNAME_TO_FORMAL = {
    "jim": "james", "jimmy": "james", "bob": "robert",
    "rob": "robert", "bill": "william", "will": "william",
    "tom": "thomas", "rick": "richard", "dick": "richard",
    "mike": "michael", "dave": "david", "joe": "joseph",
    "dan": "daniel", "chris": "christopher", "matt": "matthew",
    "mat": "mathew", "nick": "nicholas", "sam": "samuel",
    "ben": "benjamin", "alex": "alexander", "andy": "andrew",
    "ken": "kenneth", "kenny": "kenneth", "ed": "edward",
    "ted": "edward", "fred": "frederick", "greg": "gregory",
    "jeff": "jeffrey", "tim": "timothy", "jon": "jonathan",
    "jack": "john", "charlie": "charles", "chuck": "charles",
    "liz": "elizabeth", "beth": "elizabeth", "kate": "katherine",
    "katie": "katherine", "sue": "susan", "peggy": "margaret",
    "jen": "jennifer", "jenny": "jennifer", "jess": "jessica",
    "becky": "rebecca", "deb": "deborah", "kim": "kimberly",
    "cindy": "cynthia", "sandy": "sandra", "pam": "pamela",
    "barb": "barbara", "mandy": "amanda", "missy": "melissa",
    "angie": "angela", "racheal": "rachel", "shelly": "michelle",
    "tiff": "tiffany",
}

# Identity fields the canonical side wins outright when it is
# authorized or investigator-seeded (Track K4): a restricted or
# newer duplicate never overwrites the subject's identity.
_CANONICAL_IDENTITY_FIELDS = {
    "birth_date", "birth_year", "legal_name", "preferred_name",
    "maiden_name", "married_name", "current_address",
    "place_of_residence",
}

# Fields owned by canonical-identity enforcement, never resolved
# by the generic collected_at conflict rule.
_ENFORCED_FIELDS = {
    "investigation_role", "enrichment_allowed",
    "name_variants", "alternate_surnames", "seed_anchors",
}


def _sibling_module(name: str) -> Any:
    """Load a sibling services module (package or standalone).

    Production imports resolve through the package; standalone
    test loaders register stub packages without file paths, so
    fall back to loading the sibling file directly (mirrors the
    chat gate loader).
    """
    import importlib
    import importlib.util
    import sys
    from pathlib import Path

    full = f"flowsint_core.core.services.{name}"
    module = sys.modules.get(full)
    if module is not None:
        return module
    try:
        return importlib.import_module(full)
    except Exception:
        path = Path(__file__).with_name(f"{name}.py")
        spec = importlib.util.spec_from_file_location(full, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[full] = module
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        return module


def _role_of(props: Dict[str, Any]) -> str:
    """Lowercased investigation_role of a props dict."""
    return str(props.get("investigation_role") or "").strip().lower()


def _allowed_value(props: Dict[str, Any]) -> Optional[bool]:
    """Tri-state enrichment_allowed: True / False / None (unset)."""
    value = props.get("enrichment_allowed")
    if value is True:
        return True
    if value is False:
        return False
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text in {"false", "0", "no"}:
            return False
        return None
    if value == 1 and not isinstance(value, bool):
        return True
    if value == 0 and not isinstance(value, bool):
        return False
    return None


def _merge_seed_anchors(
    canonical: Dict[str, Any],
    duplicate: Dict[str, Any],
    variant_surfaces: Dict[str, Any],
) -> Dict[str, Any]:
    """Seed anchors for a merge survivor.

    The seeded side's anchors win per key (canonical unless only
    the duplicate is seeded); name-variant surfaces always come
    from the unioned variant records.

    Args:
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.
        variant_surfaces: Output of ``merged_variant_props``.

    Returns:
        Merged seed-anchor dict.
    """
    def _anchors(props: Dict[str, Any]) -> Dict[str, Any]:
        raw = props.get("seed_anchors")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                return {}
        return dict(raw) if isinstance(raw, dict) else {}

    canon_anchors = _anchors(canonical)
    dup_anchors = _anchors(duplicate)
    if _is_investigator_seeded(duplicate) and not _is_investigator_seeded(canonical):
        merged = {**canon_anchors, **dup_anchors}
    else:
        merged = {**dup_anchors, **canon_anchors}
    merged["name_variants"] = variant_surfaces.get("name_variants") or []
    merged["alternate_surnames"] = variant_surfaces.get("alternate_surnames") or []
    return merged


def _enforce_canonical_identity(
    merged: Dict[str, Any],
    canonical: Dict[str, Any],
    duplicate: Dict[str, Any],
) -> List[str]:
    """Force canonical identity onto merged props (Track K4).

    The 2026-12-07 defect: merging candidate "Racheal N
    Strickland" into primary "Racheal Kimberling" produced a
    survivor labeled Strickland with role candidate_subject —
    the generic later-collected_at conflict rule let the newer
    duplicate overwrite the canonical role and seeded name.

    Rules enforced here, after the generic union merge:

    - Role: an authorized canonical keeps its role (never
      demoted); an authorized duplicate's role survives when
      the canonical is restricted; otherwise the stronger role
      wins (canonical on ties).
    - ``enrichment_allowed``: true whenever either side is an
      authorized subject; otherwise the OR of explicit values.
    - Name: the canonical seeded/full name wins (a seeded
      duplicate's name wins only when the canonical is neither
      seeded nor authorized). Formal-name expansion applies
      only to non-seeded names with the same surname and never
      changes the surname. A compatible middle name/initial
      from the other side is adopted (initial expands to the
      fuller form; conflicts keep the base side's).
    - Identity fields (birth, legal/preferred/maiden names,
      residence): canonical wins when authorized or seeded.
    - Variants: both sides' records union; the duplicate's
      surname becomes a variant (provenance merge_duplicate)
      and its full name an alias. Seed anchors merge with the
      seeded side winning per key.
    - Variant-suspect stamps are cleared (the merge resolves
      them).

    Args:
        merged: Props from the generic union merge (mutated).
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.

    Returns:
        Field names whose enforced value differs from canonical.
    """
    parse_person_name = _sibling_module("name_normalization").parse_person_name
    _nv = _sibling_module("name_variants")
    merged_variant_props = _nv.merged_variant_props
    surname_key = _nv.surname_key

    changed: List[str] = []

    def _set(key: str, value: Any) -> None:
        if str(merged.get(key)) != str(value):
            merged[key] = value
            if key not in changed:
                changed.append(key)

    canon_auth = _is_merge_authorized(canonical)
    dup_auth = _is_merge_authorized(duplicate)
    canon_seeded = _is_investigator_seeded(canonical)
    dup_seeded = _is_investigator_seeded(duplicate)

    # --- Role + enrichment flag -----------------------------------
    canon_role = _role_of(canonical)
    dup_role = _role_of(duplicate)
    if canon_auth:
        role = canon_role
    elif dup_auth:
        role = dup_role
    else:
        role = (
            canon_role
            if _ROLE_RANK.get(canon_role, 0) >= _ROLE_RANK.get(dup_role, 0)
            else dup_role
        )
    if role:
        _set("investigation_role", role)
    if canon_auth or dup_auth:
        _set("enrichment_allowed", True)
    else:
        canon_allowed = _allowed_value(canonical)
        dup_allowed = _allowed_value(duplicate)
        if canon_allowed is True or dup_allowed is True:
            _set("enrichment_allowed", True)
        elif canon_allowed is False or dup_allowed is False:
            _set("enrichment_allowed", False)

    # --- Identity fields ------------------------------------------
    if canon_auth or canon_seeded:
        winner = canonical
    elif dup_seeded:
        winner = duplicate
    else:
        winner = None
    if winner is not None:
        for field in _CANONICAL_IDENTITY_FIELDS:
            value = winner.get(field)
            if value not in (None, "", []):
                _set(field, value)

    # --- Name ------------------------------------------------------
    def _parts(props: Dict[str, Any]) -> Dict[str, str]:
        return parse_person_name(
            full_name=props.get("full_name"),
            first_name=props.get("first_name"),
            last_name=props.get("last_name"),
            middle_name=props.get("middle_name") or props.get("middle_initial"),
        )

    canon_parts = _parts(canonical)
    dup_parts = _parts(duplicate)
    if canon_seeded or canon_auth or not dup_seeded:
        base, other = canon_parts, dup_parts
        base_seeded = canon_seeded
    else:
        base, other = dup_parts, canon_parts
        base_seeded = dup_seeded
    if not base.get("first_name") and other.get("first_name"):
        base, other = other, base
        base_seeded = dup_seeded if base is dup_parts else canon_seeded
    first = base.get("first_name") or ""
    surname = base.get("last_name") or ""
    middle_name = base.get("middle_name") or ""
    middle_initial = base.get("middle_initial") or ""
    # Formal-name expansion: non-seeded base names only, same
    # surname only — the surname (and therefore the label's
    # identity) never changes.
    if (
        not base_seeded
        and first
        and surname_key(surname) == surname_key(other.get("last_name"))
        and _NICKNAME_TO_FORMAL.get(first.lower()) == (other.get("first_name") or "").lower()
    ):
        first = other.get("first_name") or first
    # Middle adoption: fill an empty base middle from the other
    # side, or expand a base initial to the fuller middle name
    # when initials agree. Conflicting initials keep the base.
    other_mid_initial = other.get("middle_initial") or ""
    if other_mid_initial and (not middle_initial or middle_initial == other_mid_initial):
        if not middle_initial or len(other.get("middle_name") or "") > len(middle_name):
            middle_name = other.get("middle_name") or middle_name
            middle_initial = other_mid_initial
    suffix = base.get("suffix") or other.get("suffix") or ""
    full_name = " ".join(
        part for part in (first, middle_name, surname, suffix) if part
    )
    if first:
        _set("first_name", first)
        _set("last_name", surname)
        _set("middle_name", middle_name)
        _set("middle_initial", middle_initial)
        _set("full_name", full_name)

    # --- Variant surfaces + seed anchors ---------------------------
    surfaces = merged_variant_props(canonical, duplicate)
    _set("name_variants", surfaces.get("name_variants") or [])
    _set("alternate_surnames", surfaces.get("alternate_surnames") or [])
    _set("seed_anchors", _merge_seed_anchors(canonical, duplicate, surfaces))
    if surfaces.get("aliases"):
        # Union with the generic merge's aliases (both full
        # names + both alias lists) — enforcement never drops
        # a reported name form.
        _set(
            "aliases",
            _union_values(merged.get("aliases"), surfaces["aliases"]),
        )

    # --- Suspect stamps resolved by this merge ---------------------
    for field in ("variant_suspect_of", "variant_suspect_reason",
                  "distinct_person_evidence"):
        if field in merged:
            del merged[field]
            if field not in changed:
                changed.append(field)
    return changed


def _sanitize_host_merged_props(
    host_props: Dict[str, Any],
    canonical: Dict[str, Any],
    duplicate: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Apply host-computed merged props under canonical identity.

    The host engine's merged properties are honored for ordinary
    data fields (list fields union losslessly), but identity,
    role, name, variant, and seed surfaces always come from the
    core merge with canonical-identity enforcement — host output
    can never demote the canonical subject (Track K4).

    Args:
        host_props: Host-computed merged properties.
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.

    Returns:
        (sanitized merged properties, changed field names).
    """
    merged, _core_changed = merge_node_properties(canonical, duplicate)
    protected = (
        _IDENTITY_FIELDS
        | _BOOKKEEPING_FIELDS
        | _ENFORCED_FIELDS
        | _SEED_IDENTITY_FIELDS
        | _CANONICAL_IDENTITY_FIELDS
        | {"middle_initial", "birth_year", "aliases",
           "merged_from", "merge_sources"}
    )
    for key, value in (host_props or {}).items():
        if key in protected or value is None:
            continue
        if key in _LIST_FIELDS:
            merged[key] = _union_values(merged.get(key), value)
        elif key in _JSON_LIST_FIELDS:
            union = _union_values(merged.get(key), value)
            if union:
                merged[key] = json.dumps(union)
        else:
            merged[key] = value
    merged["aliases"] = _union_values(
        merged.get("aliases"), (host_props or {}).get("aliases")
    )
    changed = [
        key for key, value in merged.items()
        if str(canonical.get(key)) != str(value)
    ]
    return merged, changed


def merge_node_properties(
    canonical: Dict[str, Any], duplicate: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """Losslessly merge duplicate properties into canonical ones.

    Non-empty values win; conflicts go to the later
    ``collected_at`` — except identity fields, where an
    investigator-seeded side always wins regardless of timestamps
    (seed facts are authoritative). List and JSON-list fields
    union; aliases union with both full names. The losing value
    of a scalar conflict remains available in the duplicate's
    observations, which re-point to the canonical node.

    Track K4: after the generic union, canonical identity is
    enforced — the canonical role, seeded name, and identity
    fields survive; the duplicate contributes data, aliases,
    and a surname variant, never a demotion.

    Args:
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.

    Returns:
        (merged properties, changed field names).
    """
    merged: Dict[str, Any] = dict(canonical)
    changed: List[str] = []
    canon_ts = _parse_ts(canonical.get("collected_at"))
    dup_ts = _parse_ts(duplicate.get("collected_at"))
    canon_seeded = _is_investigator_seeded(canonical)
    dup_seeded = _is_investigator_seeded(duplicate)
    # Source-record URLs union losslessly (Track I1): the merged
    # node keeps every record URL either side carried, so a
    # later direct-fetch can still reach each source's record.
    try:
        from ..source_url import union_source_url_props

        url_props = union_source_url_props(canonical, duplicate)
        for key, value in url_props.items():
            if str(merged.get(key)) != str(value):
                merged[key] = value
                if key not in changed:
                    changed.append(key)
    except Exception:  # noqa: BLE001 - merge must not fail on URLs
        pass
    for key, dup_val in duplicate.items():
        if key in _IDENTITY_FIELDS or key in _BOOKKEEPING_FIELDS:
            continue
        if key in _ENFORCED_FIELDS:
            continue  # canonical identity enforcement owns these
        if key in ("merged_from", "merge_sources"):
            continue
        if key in (
            "source_url", "source_urls", "source_url_by_enricher",
            "source_url_suspect", "source_url_suspect_url",
            "source_url_suspect_reason", "source_url_suspect_at",
        ):
            continue  # unioned above
        if key in _LIST_FIELDS:
            union = _union_values(merged.get(key), dup_val)
            if union != _as_list(merged.get(key)):
                merged[key] = union
                changed.append(key)
            continue
        if key in _JSON_LIST_FIELDS:
            union = _union_values(merged.get(key), dup_val)
            if union:
                merged[key] = json.dumps(union)
                if key not in changed:
                    changed.append(key)
            continue
        canon_val = merged.get(key)
        if canon_val in (None, "", []):
            if dup_val not in (None, "", []):
                merged[key] = dup_val
                changed.append(key)
        elif dup_val not in (None, "", []) and str(canon_val) != str(dup_val):
            if key in _SEED_IDENTITY_FIELDS and canon_seeded != dup_seeded:
                # Seeded side wins identity conflicts outright.
                if dup_seeded:
                    merged[key] = dup_val
                    changed.append(key)
                continue
            if dup_ts > canon_ts:
                merged[key] = dup_val
                changed.append(key)
    aliases = _union_values(merged.get("aliases"), duplicate.get("aliases"))
    for name_val in (canonical.get("full_name"), duplicate.get("full_name")):
        if name_val and str(name_val) not in [str(a) for a in aliases]:
            aliases.append(str(name_val))
    if aliases:
        merged["aliases"] = aliases
    # Track K4: canonical identity (role, seeded name, variants,
    # seed anchors) is enforced over the generic union result —
    # including the formal-name preference, which now lives
    # inside enforcement and can never change the surname.
    for field in _enforce_canonical_identity(merged, canonical, duplicate):
        if field not in changed:
            changed.append(field)
    # Never carry the initial+surname defect through a merge.
    try:
        from . import name_normalization as _nn

        merged, _repairs = _nn.normalize_person_name_fields(merged)
        for field in ("last_name", "middle_name", "middle_initial", "full_name"):
            if str(merged.get(field)) != str(canonical.get(field)) \
                    and field not in changed:
                changed.append(field)
    except Exception:  # noqa: BLE001 - additive, never fatal
        pass
    return merged, changed


def _merge_edge_properties(
    existing: Dict[str, Any], incoming: Dict[str, Any]
) -> Dict[str, Any]:
    """Merge relationship properties without dropping values."""
    merged = dict(existing or {})
    for key, value in (incoming or {}).items():
        if key in ("uuid", "id", "sketch_id", "deleted_at"):
            continue
        current = merged.get(key)
        if current in (None, "", []):
            if value not in (None, "", []):
                merged[key] = value
        elif value not in (None, "", []) and str(current) != str(value):
            if _parse_ts(incoming.get("collected_at")) > _parse_ts(
                merged.get("collected_at")
            ):
                merged[key] = value
    return merged


def _identifying_score(props: Dict[str, Any]) -> int:
    """Identifying-data richness for canonical selection."""
    score = sum(
        1
        for k in (
            "birth_date", "birth_year", "phone", "email",
            "place_of_residence", "current_address", "age",
            "legal_name", "photo_url",
        )
        if props.get(k)
    )
    for key in ("phones", "emails", "addresses"):
        score += min(len(_as_list(props.get(key))), 3)
    return score


def _is_merge_authorized(props: Dict[str, Any]) -> bool:
    """Authorized merge anchor: role + not explicitly disallowed."""
    role = str(props.get("investigation_role") or "").strip().lower()
    allowed = props.get("enrichment_allowed")
    explicitly_disallowed = (
        allowed is False
        or (isinstance(allowed, str)
            and allowed.strip().lower() in {"false", "0", "no"})
        or (allowed == 0 and not isinstance(allowed, bool))
    )
    return role in {"primary_subject", "family_member"} and not explicitly_disallowed


def _canonical_tiebreak_key(
    node: Any, props: Dict[str, Any], degree: int
) -> Tuple[int, int, int, float]:
    """Tie-break strength for canonical selection (higher wins).

    An investigator-seeded node, then a primary_subject, then
    the higher-degree node, then the older node outrank a
    fresh enricher stub: on an identifying-data tie the stub
    must never become canonical over the seed (2026-12-19:
    a 9-9 tie would have kept the parcel stub).
    """
    seeded = 1 if (
        _is_investigator_seeded(props) or props.get("seed_anchors")
    ) else 0
    primary = 1 if (
        str(props.get("investigation_role") or "") == "primary_subject"
    ) else 0
    created = _parse_ts(
        props.get("created_at") or props.get("collected_at")
    )
    # _parse_ts defaults to epoch on failure; a missing date
    # is unknown age, never "oldest".
    older = -created.timestamp() if created.year > 1970 else 0.0
    return (seeded, primary, degree, older)


def pick_canonical_node(
    node_a: Any,
    node_b: Any,
    degrees: Optional[Dict[str, int]] = None,
) -> Tuple[Any, Any]:
    """Choose (canonical, duplicate) for a merge pair.

    An authorized node survives over a restricted duplicate;
    a plain Individual over an Individual-derived custom
    type; otherwise the side with more identifying data.
    Identifying-data ties break toward the investigator
    seed, then primary_subject, then higher degree, then
    the older node — never toward a fresh stub merely
    because it was listed first. Mirrors the host engine.
    """
    props_a = node_props_dict(node_a)
    props_b = node_props_dict(node_b)
    auth_a = _is_merge_authorized(props_a)
    auth_b = _is_merge_authorized(props_b)
    if auth_a != auth_b:
        return (node_a, node_b) if auth_a else (node_b, node_a)
    derived_a = (
        str(props_a.get("custom_base_type") or "").strip().lower() == "individual"
        and str(getattr(node_a, "nodeType", "") or "").lower() != "individual"
    )
    derived_b = (
        str(props_b.get("custom_base_type") or "").strip().lower() == "individual"
        and str(getattr(node_b, "nodeType", "") or "").lower() != "individual"
    )
    if derived_a != derived_b:
        return (node_b, node_a) if derived_a else (node_a, node_b)
    if _identifying_score(props_b) > _identifying_score(props_a):
        return node_b, node_a
    if _identifying_score(props_a) > _identifying_score(props_b):
        return node_a, node_b
    degrees = degrees or {}
    key_a = _canonical_tiebreak_key(
        node_a, props_a, degrees.get(str(getattr(node_a, "uuid", "") or ""), 0)
    )
    key_b = _canonical_tiebreak_key(
        node_b, props_b, degrees.get(str(getattr(node_b, "uuid", "") or ""), 0)
    )
    if key_b > key_a:
        return node_b, node_a
    return node_a, node_b


class MergeExecutionService(BaseService):
    """Execute node merges with full information transfer."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo=None,
        audit_service: Optional[AuditService] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        self._audit = audit_service

    def execute_merge(
        self,
        sketch_id: UUID,
        canonical_uuid: str,
        duplicate_uuid: str,
        user_id: UUID,
        merged_properties: Optional[Dict[str, Any]] = None,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
        record_undo: bool = True,
    ) -> Dict[str, Any]:
        """Merge ``duplicate_uuid`` into ``canonical_uuid``.

        Args:
            sketch_id: Sketch holding both nodes.
            canonical_uuid: Durable uuid of the surviving node.
            duplicate_uuid: Durable uuid of the node to remove.
            user_id: Acting user (permission-checked for update).
            merged_properties: Host-computed merged properties;
                computed losslessly here when omitted.
            actor_type: Audit actor classification.
            record_undo: Record a Ctrl+Z undo action for this merge
                (False when redo re-executes an undone merge).

        Returns:
            Execution report with status, operation id, transfer
            counts, warnings, the duplicate snapshot, and an
            ``undo_payload`` capturing everything needed to reverse
            the merge.
        """
        operation_id = f"merge-{uuid.uuid4().hex[:12]}"
        report: Dict[str, Any] = {
            "status": "failed",
            "merge_operation_id": operation_id,
            "canonical_uuid": canonical_uuid,
            "duplicate_uuid": duplicate_uuid,
            "edges_moved": 0,
            "edges_merged": 0,
            "observations_moved": 0,
            "subject_transferred": False,
            "collections_moved": 0,
            "classifications_moved": 0,
            "warnings": [],
        }
        if canonical_uuid == duplicate_uuid:
            raise ValidationError("Cannot merge a node into itself")
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["update"])

        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        graph = graph_service.get_sketch_graph()
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        node_by_id = {n.id: n for n in graph.nodes if n.id}
        canonical = node_by_uuid.get(canonical_uuid)
        duplicate = node_by_uuid.get(duplicate_uuid)
        if canonical is None or duplicate is None:
            raise NotFoundError(
                "Merge nodes not found (already merged or deleted?)"
            )
        canon_props = node_props_dict(canonical)
        dup_props = node_props_dict(duplicate)

        # Track K4: an authorized subject is always the survivor.
        # When the caller named a restricted node canonical and
        # the duplicate is the authorized subject, swap — the
        # restricted duplicate merges INTO the authorized person,
        # never the reverse.
        if _is_merge_authorized(dup_props) and not _is_merge_authorized(canon_props):
            canonical, duplicate = duplicate, canonical
            canonical_uuid, duplicate_uuid = duplicate_uuid, canonical_uuid
            canon_props, dup_props = dup_props, canon_props
            report["canonical_uuid"] = canonical_uuid
            report["duplicate_uuid"] = duplicate_uuid
            report["canonical_swapped"] = True

        # Snapshot first: the duplicate's full record survives in
        # the report/audit even though the node leaves the graph.
        dup_edges = [
            e for e in graph.edges
            if duplicate.id in (e.source, e.target)
        ]
        snapshot = {
            "uuid": duplicate_uuid,
            "label": duplicate.nodeLabel,
            "node_type": duplicate.nodeType,
            "properties": dup_props,
            "relationships": [
                {
                    "label": e.label,
                    "direction": "out" if e.source == duplicate.id else "in",
                    "other_uuid": (
                        node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        ).uuid
                        if node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        )
                        else None
                    ),
                    "other_label": (
                        node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        ).nodeLabel
                        if node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        )
                        else None
                    ),
                    "properties": dict(e.properties or {}),
                }
                for e in dup_edges
            ],
        }
        report["snapshot"] = snapshot

        # Undo payload: everything needed to reverse this merge.
        undo_payload: Dict[str, Any] = {
            "canonical_uuid": canonical_uuid,
            "canonical_element_id": str(canonical.id),
            "canonical_label": canonical.nodeLabel,
            "duplicate_uuid": duplicate_uuid,
            "duplicate_element_id": str(duplicate.id),
            "duplicate_label": duplicate.nodeLabel,
            "duplicate_edge_ids": [str(e.id) for e in dup_edges],
            "canonical_restore_props": {},
            "created_edge_uuids": [],
            "modified_edges": [],
            "observation_ids": [],
            "marker_observation_id": None,
            "collections_moved_ids": [],
            "collections_deleted_rows": [],
            "subject": None,
            "classifications": [],
            "merged_properties": None,
        }

        warnings: List[Dict[str, str]] = report["warnings"]

        # 1. Canonical properties. Host-computed merged props are
        # sanitized under canonical identity (Track K4): they can
        # contribute data, never demote the canonical subject.
        if merged_properties:
            merged_props, changed = _sanitize_host_merged_props(
                merged_properties, canon_props, dup_props
            )
        else:
            merged_props, changed = merge_node_properties(canon_props, dup_props)
        merged_from = _as_list(canon_props.get("merged_from"))
        merged_from.append({
            "uuid": duplicate_uuid,
            "label": duplicate.nodeLabel,
            "merged_at": _now_iso(),
            "merge_operation_id": operation_id,
        })
        merged_props["merged_from"] = json.dumps(merged_from)
        merged_props["collected_at"] = _now_iso()
        # Undo: restoring these keys (None removes merge-added keys)
        # returns the canonical node to its pre-merge properties.
        undo_payload["canonical_restore_props"] = {
            k: canon_props.get(k) for k in merged_props
        }
        undo_payload["merged_properties"] = dict(merged_props)
        try:
            graph_service.update_node(
                element_id=canonical.id,
                updates={"nodeProperties": merged_props},
            )
            report["changed_fields"] = changed
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "update_canonical", "error": str(exc)})
            return report

        # 2. Relationships: re-create on canonical with properties,
        #    merging properties when the edge already exists.
        existing: Dict[Tuple[str, str, str], Any] = {}
        for e in graph.edges:
            existing[(e.source, e.target, (e.label or "").upper())] = e
        created_props: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for edge in dup_edges:
            label = (edge.label or "RELATED_TO").upper()
            if label in _BOOKKEEPING_LABELS:
                continue
            other_id = edge.target if edge.source == duplicate.id else edge.source
            if other_id == canonical.id:
                continue  # pair-internal edge; dies with the duplicate
            if edge.source == duplicate.id:
                src_id, tgt_id = canonical.id, other_id
            else:
                src_id, tgt_id = other_id, canonical.id
            props = {
                k: v for k, v in dict(edge.properties or {}).items()
                if k not in ("uuid", "id", "sketch_id", "deleted_at")
            }
            key = (src_id, tgt_id, label)
            try:
                if key in created_props:
                    # Created earlier in this merge: fold properties
                    # in through another MERGE+SET.
                    merged_edge_props = _merge_edge_properties(
                        created_props[key], props
                    )
                    created = graph_service.create_relationship_by_element_id(
                        from_element_id=src_id,
                        to_element_id=tgt_id,
                        rel_label=label,
                        properties=merged_edge_props or None,
                    )
                    created_props[key] = merged_edge_props
                    report["edges_merged"] += 1
                    new_edge_uuid = (created or {}).get("uuid")
                elif key in existing:
                    target_edge = existing[key]
                    prior_edge_props = dict(target_edge.properties or {})
                    merged_edge_props = _merge_edge_properties(
                        prior_edge_props, props
                    )
                    graph_service.update_relationship(
                        element_id=target_edge.id,
                        properties=merged_edge_props,
                    )
                    undo_payload["modified_edges"].append({
                        "element_id": str(target_edge.id),
                        "prior_props": prior_edge_props,
                        "applied_props": merged_edge_props,
                    })
                    report["edges_merged"] += 1
                    new_edge_uuid = (target_edge.properties or {}).get("uuid")
                else:
                    created = graph_service.create_relationship_by_element_id(
                        from_element_id=src_id,
                        to_element_id=tgt_id,
                        rel_label=label,
                        properties=props or None,
                    )
                    report["edges_moved"] += 1
                    created_props[key] = props
                    new_edge_uuid = (created or {}).get("uuid")
                    if new_edge_uuid:
                        undo_payload["created_edge_uuids"].append(
                            str(new_edge_uuid)
                        )
                old_edge_uuid = (edge.properties or {}).get("uuid")
                if old_edge_uuid and new_edge_uuid:
                    moved_rows = self._repoint_classifications(
                        str(old_edge_uuid), str(new_edge_uuid)
                    )
                    report["classifications_moved"] += len(moved_rows)
                    undo_payload["classifications"].extend(moved_rows)
            except Exception as exc:  # noqa: BLE001
                warnings.append({
                    "operation": "move_relationship",
                    "label": label,
                    "error": str(exc),
                })

        # 3. PostgreSQL records re-point to the canonical node.
        try:
            obs_result = self._repoint_observations(
                sketch_id, duplicate_uuid, canonical_uuid, operation_id
            )
            report["observations_moved"] = obs_result["moved"]
            undo_payload["observation_ids"] = obs_result["ids"]
            undo_payload["marker_observation_id"] = obs_result["marker_id"]
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "repoint_observations",
                             "error": str(exc)})
        try:
            subject_result = self._transfer_subject(
                sketch_id, duplicate_uuid, canonical_uuid, canonical,
                merged_props,
            )
            report["subject_transferred"] = subject_result["transferred"]
            undo_payload["subject"] = subject_result["undo"]
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "transfer_subject",
                             "error": str(exc)})
        try:
            collections_result = self._repoint_collections(
                duplicate_uuid, canonical_uuid
            )
            report["collections_moved"] = collections_result["moved"]
            undo_payload["collections_moved_ids"] = collections_result["moved_ids"]
            undo_payload["collections_deleted_rows"] = (
                collections_result["deleted_rows"]
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "repoint_collections",
                             "error": str(exc)})

        # 4. Stamp the duplicate merged_into the canonical
        #    survivor, then remove it (soft delete: gone from
        #    the graph, recoverable in Neo4j with its snapshot
        #    above). The stamp is what later writes addressed
        #    to the duplicate redirect on; without it fan-out
        #    resurrected merged duplicates by label.
        try:
            graph_service.update_node(
                element_id=duplicate.id,
                updates={
                    "nodeProperties": {
                        "merged_into": canonical_uuid,
                        "status": "merged",
                        "merge_operation_id": operation_id,
                    }
                },
                allow_identity_markers=True,
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append({
                "operation": "stamp_merged_into",
                "error": str(exc),
            })
        try:
            deleted = graph_service.delete_nodes([duplicate.id])
            if not deleted:
                warnings.append({
                    "operation": "delete_duplicate",
                    "error": "duplicate node was not deleted",
                })
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "delete_duplicate",
                             "error": str(exc)})

        # 5. Verify the duplicate is gone and the canonical remains.
        try:
            after = graph_service.get_sketch_graph()
            after_uuids = {n.uuid for n in after.nodes if n.uuid}
            report["duplicate_removed"] = duplicate_uuid not in after_uuids
            report["canonical_present"] = canonical_uuid in after_uuids
            if not report["duplicate_removed"]:
                warnings.append({
                    "operation": "verify",
                    "error": "duplicate still present after merge",
                })
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "verify", "error": str(exc)})

        # 6. Track I4: reconcile partials + resync properties.
        # The merge unioned both people's identifiers; partials
        # one side carried may now be satisfied by fulls from
        # the other, duplicate address forms may now collide,
        # and the canonical person's derived props (current/
        # past addresses, phones, emails) must reflect the
        # merged graph. Fail-soft: the merge stands even if
        # reconciliation warns. Identifier/address merges made
        # here are independently correct (same value, fuller
        # form) and are not part of the person-merge undo
        # payload; lesser nodes are soft-deleted with evidence
        # retained, so they stay recoverable.
        if report.get("duplicate_removed"):
            try:
                from .partial_reconciliation import reconcile_sketch

                reconciliation = reconcile_sketch(
                    graph_service,
                    person_uuids=[canonical_uuid],
                    session=self._db,
                    sketch_id=sketch_id,
                    actor="merge_execution",
                )
                sync_info = reconciliation.get("property_sync") or {}
                report["reconciliation"] = {
                    "actions_applied": reconciliation.get("actions_applied", 0),
                    "ambiguous_count": len(reconciliation.get("ambiguous") or []),
                    "people_resynced": sync_info.get("people_changed", 0),
                    "seed_conflicts": sync_info.get("seed_conflicts", 0),
                    "warnings": (reconciliation.get("warnings") or [])[:10],
                }
                for warning in reconciliation.get("warnings") or []:
                    warnings.append({
                        "operation": "reconciliation",
                        "error": str(warning.get("error") or warning)[:300],
                    })
            except Exception as exc:  # noqa: BLE001
                warnings.append({
                    "operation": "reconciliation", "error": str(exc)[:300],
                })

        report["status"] = "partial_failure" if warnings else "success"
        # Resolve created-edge element ids for undo (uuids were
        # captured during the move; element ids are what delete
        # needs).
        try:
            after_graph = graph_service.get_sketch_graph()
            created_uuids = set(undo_payload["created_edge_uuids"])
            undo_payload["created_edge_ids"] = [
                str(e.id) for e in after_graph.edges
                if str(e.uuid or "") in created_uuids
            ]
        except Exception:  # noqa: BLE001 - undo degrades, merge stands
            undo_payload["created_edge_ids"] = []
        report["undo_payload"] = undo_payload
        if record_undo:
            from .undo_service import record_undo_action_safe

            record_undo_action_safe(
                self._db, sketch_id, user_id, "merge_execution",
                f"Merge '{duplicate.nodeLabel}' into "
                f"'{canonical.nodeLabel}'",
                undo_payload,
            )
        if self._audit:
            self._audit.record(
                action=f"merge.{report['status']}",
                actor_type=actor_type,
                actor_id=user_id,
                sketch_id=sketch_id,
                target_type="node",
                target_id=canonical_uuid,
                details={
                    "merge_operation_id": operation_id,
                    "duplicate_uuid": duplicate_uuid,
                    "duplicate_label": duplicate.nodeLabel,
                    "edges_moved": report["edges_moved"],
                    "edges_merged": report["edges_merged"],
                    "observations_moved": report["observations_moved"],
                    "reconciliation": report.get("reconciliation"),
                    "warnings": warnings,
                    "snapshot": snapshot,
                },
            )
        return report

    # -- Candidate execution -----------------------------------------

    def execute_candidate_merge(
        self,
        sketch_id: UUID,
        node_a_uuid: str,
        node_b_uuid: str,
        user_id: UUID,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> Dict[str, Any]:
        """Execute an approved candidate pair core-side.

        Picks the canonical node (authorized role survives over
        a restricted duplicate; a plain Individual over a
        derived custom type; otherwise more identifying data
        wins — the host engine's rules, mirrored) and runs
        ``execute_merge``. Core-side execution removes the host
        round-trip (service-token access, stale host code)
        from the approval path; the host endpoint remains as a
        compatible fallback for host-initiated flows.

        Returns:
            The ``execute_merge`` report (status success /
            partial_failure / failed, canonical/duplicate uuids).
        """
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["update"])
        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        graph = graph_service.get_sketch_graph()
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        node_a = node_by_uuid.get(node_a_uuid)
        node_b = node_by_uuid.get(node_b_uuid)
        if node_a is None or node_b is None:
            return {
                "status": "failed",
                "warnings": [{
                    "operation": "execute_candidate",
                    "error": "candidate node no longer exists in sketch",
                }],
                "canonical_uuid": node_a_uuid,
                "duplicate_uuid": node_b_uuid,
            }
        degrees: Dict[str, int] = {}
        id_to_uuid = {n.id: n.uuid for n in graph.nodes if n.uuid}
        for edge in graph.edges:
            for endpoint in (edge.source, edge.target):
                endpoint_uuid = id_to_uuid.get(endpoint)
                if endpoint_uuid:
                    degrees[str(endpoint_uuid)] = (
                        degrees.get(str(endpoint_uuid), 0) + 1
                    )
        canonical, duplicate = pick_canonical_node(
            node_a, node_b, degrees=degrees
        )
        return self.execute_merge(
            sketch_id,
            str(canonical.uuid),
            str(duplicate.uuid),
            user_id,
            actor_type=actor_type,
        )

    # -- PostgreSQL re-pointing -------------------------------------

    def _repoint_observations(
        self,
        sketch_id: UUID,
        duplicate_uuid: str,
        canonical_uuid: str,
        operation_id: str,
    ) -> Dict[str, Any]:
        """Move the duplicate's observations onto the canonical node.

        Returns:
            ``{moved, ids, marker_id}`` — the moved observation ids
            and the merge-marker observation id, for undo.
        """
        rows = (
            self._db.query(Observation)
            .filter(
                Observation.sketch_id == sketch_id,
                Observation.node_uuid == duplicate_uuid,
            )
            .all()
        )
        moved_ids = [str(row.id) for row in rows]
        for row in rows:
            row.node_uuid = canonical_uuid
        # Provenance marker: the merge itself is an observation.
        marker = Observation(
            sketch_id=sketch_id,
            node_uuid=canonical_uuid,
            property_name="merged_from",
            value_text=duplicate_uuid,
            value_json={"merge_operation_id": operation_id},
            source="merge_execution",
        )
        self._db.add(marker)
        self._db.commit()
        self._db.refresh(marker)
        return {
            "moved": len(rows),
            "ids": moved_ids,
            "marker_id": str(marker.id),
        }

    def _transfer_subject(
        self,
        sketch_id: UUID,
        duplicate_uuid: str,
        canonical_uuid: str,
        canonical_node: Any,
        merged_props: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Transfer/merge the duplicate's subject designation.

        Track K4: the surviving designation always reflects the
        merged canonical identity — role and enrichment flag from
        the enforced merged props, label from the merged
        canonical full name — in every case (duplicate-only row,
        both rows, or canonical-only row needing a label sync).

        Returns:
            ``{transferred, undo}`` where ``undo`` describes how to
            reverse the transfer (mode ``moved``: the duplicate's
            row now points at the canonical node; mode ``merged``:
            both were designated, the duplicate row was deleted and
            the canonical row absorbed its role/flags; mode
            ``synced``: only the canonical row existed and was
            synced to the merged identity).
        """
        from ..enums import InvestigationRole

        merged_props = merged_props or {}
        merged_role = _role_of(merged_props)
        merged_allowed = _allowed_value(merged_props)
        merged_label = str(
            merged_props.get("full_name") or canonical_node.nodeLabel or ""
        )

        def _apply_identity(row: Any) -> None:
            try:
                row.role = InvestigationRole(merged_role)
            except (ValueError, KeyError):
                pass  # keep the row's role when merged role is absent
            if merged_allowed is not None:
                row.enrichment_allowed = bool(merged_allowed)
            if merged_label:
                row.node_label = merged_label

        dup_subject = (
            self._db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == duplicate_uuid,
            )
            .first()
        )
        canon_subject = (
            self._db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == canonical_uuid,
            )
            .first()
        )
        if dup_subject is None and canon_subject is None:
            return {"transferred": False, "undo": None}
        if dup_subject is None:
            # Canonical-only designation: sync it to the merged
            # identity (label/role/flag may have been repaired by
            # canonical-identity enforcement).
            canon_prior = {
                "role": str(getattr(canon_subject.role, "value", canon_subject.role)),
                "enrichment_allowed": bool(canon_subject.enrichment_allowed),
                "node_label": canon_subject.node_label,
            }
            _apply_identity(canon_subject)
            self._db.commit()
            return {
                "transferred": False,
                "undo": {"mode": "synced", "canon_prior": canon_prior},
            }
        dup_snapshot = {
            "id": str(dup_subject.id),
            "role": str(getattr(dup_subject.role, "value", dup_subject.role)),
            "enrichment_allowed": bool(dup_subject.enrichment_allowed),
            "node_label": dup_subject.node_label,
            "designated_by": (
                str(dup_subject.designated_by) if dup_subject.designated_by else None
            ),
            "investigation_id": (
                str(dup_subject.investigation_id)
                if dup_subject.investigation_id else None
            ),
        }
        if canon_subject is None:
            dup_subject.node_uuid = canonical_uuid
            _apply_identity(dup_subject)
            self._db.commit()
            return {
                "transferred": True,
                "undo": {"mode": "moved", "dup": dup_snapshot},
            }
        # Both designated: the merged canonical identity wins;
        # fall back to stronger-role/OR-flags when the merged
        # props carry no usable role.
        canon_prior = {
            "role": str(getattr(canon_subject.role, "value", canon_subject.role)),
            "enrichment_allowed": bool(canon_subject.enrichment_allowed),
            "node_label": canon_subject.node_label,
        }
        try:
            InvestigationRole(merged_role)
            _apply_identity(canon_subject)
        except (ValueError, KeyError):
            dup_rank = _ROLE_RANK.get(str(dup_subject.role.value), 0)
            canon_rank = _ROLE_RANK.get(str(canon_subject.role.value), 0)
            if dup_rank > canon_rank:
                canon_subject.role = dup_subject.role
            canon_subject.enrichment_allowed = bool(
                canon_subject.enrichment_allowed or dup_subject.enrichment_allowed
            )
            if merged_label:
                canon_subject.node_label = merged_label
        self._db.delete(dup_subject)
        self._db.commit()
        return {
            "transferred": True,
            "undo": {
                "mode": "merged",
                "dup": dup_snapshot,
                "canon_prior": canon_prior,
            },
        }

    def _repoint_collections(
        self, duplicate_uuid: str, canonical_uuid: str
    ) -> Dict[str, Any]:
        """Move collection memberships to the canonical node.

        Returns:
            ``{moved, moved_ids, deleted_rows}`` — deleted rows are
            clash duplicates (canonical already a member), snapshotted
            so undo can recreate them.
        """
        rows = (
            self._db.query(CollectionMember)
            .filter(
                CollectionMember.member_type == CollectionMemberType.NODE,
                CollectionMember.member_id == duplicate_uuid,
            )
            .all()
        )
        moved_ids: List[str] = []
        deleted_rows: List[Dict[str, Any]] = []
        for row in rows:
            clash = (
                self._db.query(CollectionMember)
                .filter(
                    CollectionMember.collection_id == row.collection_id,
                    CollectionMember.member_type == CollectionMemberType.NODE,
                    CollectionMember.member_id == canonical_uuid,
                )
                .first()
            )
            if clash is not None:
                deleted_rows.append({
                    "collection_id": str(row.collection_id),
                    "member_id": row.member_id,
                    "added_by": str(row.added_by) if row.added_by else None,
                })
                self._db.delete(row)
            else:
                row.member_id = canonical_uuid
                moved_ids.append(str(row.id))
        self._db.commit()
        return {
            "moved": len(moved_ids),
            "moved_ids": moved_ids,
            "deleted_rows": deleted_rows,
        }

    def _repoint_classifications(
        self, old_relationship_uuid: str, new_relationship_uuid: str
    ) -> List[Dict[str, Any]]:
        """Move investigator classifications to a replacement edge.

        Returns:
            One ``{id, old_uuid, new_uuid}`` per moved row (for undo).
        """
        from ..models import RelationshipClassification

        rows = (
            self._db.query(RelationshipClassification)
            .filter(
                RelationshipClassification.relationship_uuid
                == old_relationship_uuid
            )
            .all()
        )
        moved = [
            {
                "id": str(row.id),
                "old_uuid": old_relationship_uuid,
                "new_uuid": new_relationship_uuid,
            }
            for row in rows
        ]
        for row in rows:
            row.relationship_uuid = new_relationship_uuid
        if rows:
            self._db.commit()
        return moved


def undo_merge_execution(
    db: Session,
    sketch_id: UUID,
    payload: Dict[str, Any],
    user_id: UUID,
    graph_service_factory: Optional[Any] = None,
) -> Dict[str, Any]:
    """Reverse one executed merge from its captured undo payload.

    Restores the duplicate node and its original edges, removes
    edges the merge created on the canonical node, restores merged
    edge properties and the canonical node's prior properties, and
    re-points observations, collections, subject designation, and
    classifications back to the duplicate. The caller
    (``UndoService``) has already permission-checked the user.

    Args:
        db: Database session.
        sketch_id: Sketch holding the merge.
        payload: ``undo_payload`` captured by ``execute_merge``.
        user_id: Acting user (for audit symmetry; unused for checks).
        graph_service_factory: Injectable graph factory for tests.

    Returns:
        Counts of everything restored.
    """
    from ..enums import InvestigationRole
    from ..models import RelationshipClassification

    factory = graph_service_factory or create_graph_service
    graph_service = factory(sketch_id=str(sketch_id), enable_batching=False)
    result: Dict[str, Any] = {
        "restored_nodes": 0,
        "restored_edges": 0,
        "removed_created_edges": 0,
        "restored_edge_props": 0,
        "observations_restored": 0,
        "collections_restored": 0,
        "classifications_restored": 0,
        "subject_restored": False,
    }
    canonical_uuid = str(payload.get("canonical_uuid") or "")
    duplicate_uuid = str(payload.get("duplicate_uuid") or "")

    # 1. Duplicate node + its original edges back.
    dup_element_id = str(payload.get("duplicate_element_id") or "")
    if dup_element_id:
        result["restored_nodes"] = graph_service.restore_nodes([dup_element_id])
    dup_edge_ids = [str(e) for e in payload.get("duplicate_edge_ids") or []]
    if dup_edge_ids:
        result["restored_edges"] = graph_service.restore_relationships(dup_edge_ids)

    # 2. Edges the merge created on the canonical node go away.
    created_ids = [str(e) for e in payload.get("created_edge_ids") or []]
    if created_ids:
        result["removed_created_edges"] = graph_service.delete_relationships(
            created_ids
        )

    # 3. Edges whose properties were merged get their prior props back.
    for entry in payload.get("modified_edges") or []:
        prior = entry.get("prior_props") or {}
        applied = entry.get("applied_props") or {}
        restore = {
            k: prior.get(k)
            for k in set(prior) | set(applied)
            if prior.get(k) != applied.get(k)
        }
        if restore:
            graph_service.update_relationship(
                element_id=str(entry.get("element_id")), properties=restore
            )
            result["restored_edge_props"] += 1

    # 4. Canonical properties back to pre-merge values.
    restore_props = payload.get("canonical_restore_props") or {}
    canonical_element_id = str(payload.get("canonical_element_id") or "")
    if restore_props and canonical_element_id:
        graph_service.update_node(
            element_id=canonical_element_id,
            updates={"nodeProperties": restore_props},
        )

    # 5. Observations back to the duplicate; drop the merge marker.
    observation_ids = [
        UUID(str(i)) for i in payload.get("observation_ids") or []
    ]
    if observation_ids:
        rows = (
            db.query(Observation)
            .filter(Observation.id.in_(observation_ids))
            .all()
        )
        for row in rows:
            row.node_uuid = duplicate_uuid
        result["observations_restored"] = len(rows)
    marker_id = payload.get("marker_observation_id")
    if marker_id:
        marker = db.query(Observation).filter(
            Observation.id == UUID(str(marker_id))
        ).first()
        if marker is not None:
            db.delete(marker)

    # 6. Collections: moved memberships back; clash-deleted rows recreated.
    moved_ids = [
        UUID(str(i)) for i in payload.get("collections_moved_ids") or []
    ]
    if moved_ids:
        rows = (
            db.query(CollectionMember)
            .filter(CollectionMember.id.in_(moved_ids))
            .all()
        )
        for row in rows:
            row.member_id = duplicate_uuid
        result["collections_restored"] += len(rows)
    for snapshot in payload.get("collections_deleted_rows") or []:
        db.add(CollectionMember(
            collection_id=UUID(str(snapshot["collection_id"])),
            member_type=CollectionMemberType.NODE,
            member_id=str(snapshot.get("member_id") or duplicate_uuid),
            added_by=(
                UUID(str(snapshot["added_by"]))
                if snapshot.get("added_by") else None
            ),
        ))
        result["collections_restored"] += 1

    # 7. Subject designation back.
    subject_undo = payload.get("subject") or {}
    dup_snapshot = subject_undo.get("dup") or {}
    if subject_undo.get("mode") == "synced":
        canon_row = (
            db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == canonical_uuid,
            )
            .first()
        )
        canon_prior = subject_undo.get("canon_prior") or {}
        if canon_row is not None and canon_prior:
            canon_row.role = InvestigationRole(canon_prior["role"])
            canon_row.enrichment_allowed = bool(
                canon_prior.get("enrichment_allowed")
            )
            canon_row.node_label = canon_prior.get("node_label")
            result["subject_restored"] = True
    elif subject_undo.get("mode") == "moved" and dup_snapshot.get("id"):
        row = db.query(PrimarySubject).filter(
            PrimarySubject.id == UUID(str(dup_snapshot["id"]))
        ).first()
        if row is not None:
            row.node_uuid = duplicate_uuid
            row.node_label = dup_snapshot.get("node_label")
            result["subject_restored"] = True
    elif subject_undo.get("mode") == "merged" and dup_snapshot:
        canon_row = (
            db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == canonical_uuid,
            )
            .first()
        )
        canon_prior = subject_undo.get("canon_prior") or {}
        if canon_row is not None and canon_prior:
            canon_row.role = InvestigationRole(canon_prior["role"])
            canon_row.enrichment_allowed = bool(
                canon_prior.get("enrichment_allowed")
            )
            if "node_label" in canon_prior:
                canon_row.node_label = canon_prior.get("node_label")
        db.add(PrimarySubject(
            sketch_id=sketch_id,
            investigation_id=(
                UUID(str(dup_snapshot["investigation_id"]))
                if dup_snapshot.get("investigation_id") else None
            ),
            node_uuid=duplicate_uuid,
            node_label=dup_snapshot.get("node_label"),
            role=InvestigationRole(dup_snapshot["role"]),
            enrichment_allowed=bool(dup_snapshot.get("enrichment_allowed")),
            designated_by=(
                UUID(str(dup_snapshot["designated_by"]))
                if dup_snapshot.get("designated_by") else None
            ),
        ))
        result["subject_restored"] = True

    # 8. Classifications back to the original edges.
    for entry in payload.get("classifications") or []:
        row = db.query(RelationshipClassification).filter(
            RelationshipClassification.id == UUID(str(entry["id"]))
        ).first()
        if row is not None:
            row.relationship_uuid = str(entry.get("old_uuid"))
            result["classifications_restored"] += 1

    db.commit()
    return result


def create_merge_execution_service(db: Session) -> MergeExecutionService:
    """Build the merge execution service with its repositories."""
    from ..repositories import InvestigationRepository

    return MergeExecutionService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        audit_service=create_audit_service(db),
    )
