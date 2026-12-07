"""Surname-variant records and application helpers (Tracks J/K).

One place owns the ``name_variants`` record shape and every write
that must stay consistent across the three storage surfaces:

- ``name_variants`` — list of variant records (surname, full_name,
  provenance, citation, source_url, collected_at).
- ``alternate_surnames`` — flat display list derived from the
  records (kept for readers that only want surnames).
- ``seed_anchors`` — the investigator-seed anchor dict; its
  ``name_variants`` / ``alternate_surnames`` mirror the node props
  so the verification gate and the run ledger see the same set.

Applying a variant is a union: seeded variants are never removed,
and re-applying an existing surname only enriches its record
(provenance/citation/full_name fill-ins). A surname equal to the
node's primary surname is not a variant and is never added.

Track K adds the maiden-name derivation: an Individual carrying
``maiden_name`` (or a recorded married surname alongside it)
derives that surname as a variant with provenance
``maiden_name_record``.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

#: Provenance values for variant records. ``investigator_seed``
#: is the Track J seed-capture stamp; the rest name where the
#: alternate surname was observed.
PROVENANCE_INVESTIGATOR_SEED = "investigator_seed"
PROVENANCE_INVESTIGATOR_STATED = "investigator_stated"
PROVENANCE_CANDIDATE_OBSERVED = "candidate_observed"
PROVENANCE_MARRIAGE_LICENSE = "marriage_license"
PROVENANCE_COURT_RECORD = "court_record"
PROVENANCE_DISSOLUTION = "dissolution"
PROVENANCE_OBITUARY = "obituary"
PROVENANCE_MAIDEN_NAME_RECORD = "maiden_name_record"
PROVENANCE_MERGE_DUPLICATE = "merge_duplicate"
PROVENANCE_OTHER = "other"
# Backfill provenance values (Track J node-prop contract).
PROVENANCE_MYCASE_DISSOLUTION = "mycase_dissolution"
PROVENANCE_MYCASE_MARRIAGE = "mycase_marriage"

PROVENANCE_VALUES = frozenset({
    PROVENANCE_INVESTIGATOR_SEED,
    PROVENANCE_INVESTIGATOR_STATED,
    PROVENANCE_CANDIDATE_OBSERVED,
    PROVENANCE_MARRIAGE_LICENSE,
    PROVENANCE_COURT_RECORD,
    PROVENANCE_DISSOLUTION,
    PROVENANCE_OBITUARY,
    PROVENANCE_MAIDEN_NAME_RECORD,
    PROVENANCE_MERGE_DUPLICATE,
    PROVENANCE_OTHER,
    PROVENANCE_MYCASE_DISSOLUTION,
    PROVENANCE_MYCASE_MARRIAGE,
})

#: Props that may carry a maiden surname (or full maiden name).
MAIDEN_NAME_KEYS = ("maiden_name", "maiden_surname", "birth_surname", "nee")
#: Props that may carry a married surname recorded next to a maiden one.
MARRIED_NAME_KEYS = ("married_name", "married_surname", "current_surname")


def now_iso() -> str:
    """Current UTC timestamp in ISO format.

    Returns:
        ISO-8601 UTC timestamp string.
    """
    return datetime.now(timezone.utc).isoformat()


def surname_key(value: Any) -> str:
    """Normalized surname comparison key (last alphabetic token).

    Args:
        value: Surname or full name in any form.

    Returns:
        Lowercase surname key, or "" when no alphabetic token exists.
    """
    tokens = re.findall(r"[a-z]+", str(value or "").lower())
    return tokens[-1] if tokens else ""


def display_surname(value: Any) -> str:
    """Display form of a surname (last token, case-normalized).

    Args:
        value: Surname or full name in any form.

    Returns:
        Title-cased surname token (internal capitals such as
        "McDonald" are preserved when already mixed-case).
    """
    tokens = re.findall(r"[A-Za-z][A-Za-z'’\-]*", str(value or ""))
    if not tokens:
        return ""
    token = tokens[-1].strip("'’-")
    if not token:
        return ""
    if token.islower() or token.isupper():
        return token.title()
    return token


def parse_json(value: Any) -> Any:
    """Parse a JSON-string prop; pass through non-strings.

    Args:
        value: Raw prop value.

    Returns:
        Parsed value, or the input when it is not JSON text.
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def as_list(value: Any) -> List[Any]:
    """Coerce a prop value (list, JSON string, scalar) to a list.

    Args:
        value: Raw prop value.

    Returns:
        List form ([] for None/empty).
    """
    parsed = parse_json(value)
    if parsed is None or parsed == "":
        return []
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, tuple):
        return list(parsed)
    return [parsed]


def primary_surname_key(props: Dict[str, Any]) -> str:
    """The node's primary surname key (last_name, else full_name tail).

    Args:
        props: Individual node properties.

    Returns:
        Surname key or "".
    """
    key = surname_key(props.get("last_name"))
    if not key:
        key = surname_key(props.get("full_name"))
    return key


def first_name_of(props: Dict[str, Any]) -> str:
    """The node's first name (first_name prop, else full_name head).

    Args:
        props: Individual node properties.

    Returns:
        First name token or "".
    """
    first = str(props.get("first_name") or "").strip()
    if first:
        return first.split()[0]
    full = str(props.get("full_name") or "").strip()
    return full.split()[0] if full else ""


def build_variant_record(
    surname: Any,
    provenance: str = PROVENANCE_OTHER,
    *,
    citation: str = "",
    source_url: str = "",
    full_name: str = "",
    collected_at: Optional[str] = None,
    inferred: bool = False,
) -> Dict[str, Any]:
    """Build one normalized surname-variant record.

    Args:
        surname: Alternate surname (or full name carrying it).
        provenance: One of ``PROVENANCE_VALUES``; unknown values
            fall back to ``other``.
        citation: Human-readable evidence citation.
        source_url: Source record URL, when one exists.
        full_name: Full alternate name form, when known.
        collected_at: Collection timestamp (defaults to now).
        inferred: True when the surname is inferred (e.g. a
            spouse's surname from a license) rather than directly
            recorded for the subject.

    Returns:
        Record dict with surname/surname_key/full_name/provenance/
        citation/source_url/collected_at/inferred keys.
    """
    display = display_surname(surname)
    prov = str(provenance or "").strip().lower()
    if prov not in PROVENANCE_VALUES:
        prov = PROVENANCE_OTHER
    return {
        "surname": display,
        "surname_key": surname_key(surname),
        "full_name": str(full_name or "").strip(),
        "provenance": prov,
        # Back-compat: Track J records carry the provenance as
        # ``source``; readers accept either key.
        "source": prov,
        "citation": str(citation or "").strip(),
        "source_url": str(source_url or "").strip(),
        "collected_at": str(collected_at or "").strip() or now_iso(),
        "inferred": bool(inferred),
    }


def normalize_variant_record(
    item: Any, default_provenance: str = ""
) -> Optional[Dict[str, Any]]:
    """Normalize one stored variant entry into a record dict.

    Args:
        item: Stored entry (dict record or bare surname string).
        default_provenance: Provenance for bare-string entries.

    Returns:
        Normalized record, or None when no surname is present.
    """
    if isinstance(item, dict):
        surname = item.get("surname") or item.get("last_name") or ""
        if not surname_key(surname):
            surname = item.get("full_name") or ""
        if not surname_key(surname):
            return None
        record = build_variant_record(
            surname,
            str(item.get("provenance") or item.get("source") or default_provenance),
            citation=str(item.get("citation") or item.get("source_note") or ""),
            source_url=str(item.get("source_url") or ""),
            full_name=str(item.get("full_name") or ""),
            collected_at=str(item.get("collected_at") or "") or None,
            inferred=bool(item.get("inferred")),
        )
        return record
    surname = str(item or "").strip()
    if not surname_key(surname):
        return None
    return build_variant_record(surname, default_provenance)


def _record_richness(record: Dict[str, Any]) -> int:
    """Score how much evidence a record carries (for dedupe preference)."""
    score = 0
    if record.get("full_name"):
        score += 2
    if record.get("citation"):
        score += 2
    if record.get("source_url"):
        score += 1
    if record.get("provenance") not in ("", PROVENANCE_OTHER):
        score += 1
    if record.get("provenance") == PROVENANCE_INVESTIGATOR_SEED:
        score += 1
    return score


def variant_records(props: Dict[str, Any]) -> List[Dict[str, Any]]:
    """All variant records on a node, normalized and deduplicated.

    Unions ``name_variants`` and the seed-anchor mirror; the
    primary surname is excluded. When two records share a surname
    key, the evidence-richer one wins (seed provenance breaks ties
    toward the investigator's own record).

    Args:
        props: Individual node properties.

    Returns:
        List of normalized records sorted by surname key.
    """
    primary_key = primary_surname_key(props)
    by_key: Dict[str, Dict[str, Any]] = {}

    def _absorb(raw: Any, default_provenance: str = "") -> None:
        for item in as_list(raw):
            record = normalize_variant_record(item, default_provenance)
            if record is None:
                continue
            key = record["surname_key"]
            if not key or (primary_key and key == primary_key):
                continue
            existing = by_key.get(key)
            if existing is None or _record_richness(record) > _record_richness(existing):
                by_key[key] = record

    _absorb(props.get("name_variants"))
    anchors = parse_json(props.get("seed_anchors"))
    if isinstance(anchors, dict):
        _absorb(anchors.get("name_variants"), PROVENANCE_INVESTIGATOR_SEED)
    return [by_key[key] for key in sorted(by_key)]


def _alternate_displays(props: Dict[str, Any], records: List[Dict[str, Any]]) -> List[str]:
    """Flat alternate_surnames display list for a record set."""
    primary_key = primary_surname_key(props)
    displays: Dict[str, str] = {}
    for record in records:
        displays[record["surname_key"]] = record["surname"]
    for raw in (props.get("alternate_surnames"),):
        for item in as_list(raw):
            if isinstance(item, dict):
                surname = str(item.get("surname") or item.get("last_name") or "")
            else:
                surname = str(item or "")
            key = surname_key(surname)
            if key and key != primary_key and key not in displays:
                displays[key] = display_surname(surname)
    anchors = parse_json(props.get("seed_anchors"))
    if isinstance(anchors, dict):
        for item in as_list(anchors.get("alternate_surnames")):
            surname = str(item or "")
            key = surname_key(surname)
            if key and key != primary_key and key not in displays:
                displays[key] = display_surname(surname)
    return [displays[key] for key in sorted(displays)]


def _write_variant_surfaces(
    props: Dict[str, Any], records: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Write records to name_variants/alternate_surnames/seed_anchors."""
    out = dict(props)
    out["name_variants"] = records
    displays = _alternate_displays(out, records)
    out["alternate_surnames"] = displays
    anchors = parse_json(out.get("seed_anchors"))
    anchors = dict(anchors) if isinstance(anchors, dict) else {}
    anchors["name_variants"] = records
    anchors["alternate_surnames"] = displays
    out["seed_anchors"] = anchors
    return out


def apply_variant_to_props(
    props: Dict[str, Any],
    record: Dict[str, Any],
    *,
    touch_collected_at: bool = True,
) -> Tuple[Dict[str, Any], bool]:
    """Union one variant record into a node's props (never removes).

    The primary surname is never added as a variant. Re-applying
    an existing surname enriches its record (fills missing
    full_name/citation/source_url; investigator-seed provenance
    is sticky) instead of duplicating it. A record carrying a
    ``full_name`` also unions that name into ``aliases``.

    Args:
        props: Individual node properties (not mutated).
        record: Variant record from ``build_variant_record`` (or a
            stored entry; it is normalized first).
        touch_collected_at: Stamp ``collected_at`` with the
            record's timestamp when the props change.

    Returns:
        (updated props, added) where ``added`` is True only when
        the surname is newly present.
    """
    normalized = normalize_variant_record(record)
    if normalized is None:
        return dict(props), False
    key = normalized["surname_key"]
    primary_key = primary_surname_key(props)
    if not key or (primary_key and key == primary_key):
        return dict(props), False

    records = variant_records(props)
    added = True
    for existing in records:
        if existing["surname_key"] != key:
            continue
        added = False
        # Enrich in place: fill gaps, never downgrade seed provenance.
        for field in ("full_name", "citation", "source_url"):
            if not existing.get(field) and normalized.get(field):
                existing[field] = normalized[field]
        if existing.get("provenance") in ("", PROVENANCE_OTHER) and normalized.get(
            "provenance"
        ) not in ("", PROVENANCE_OTHER):
            existing["provenance"] = normalized["provenance"]
        break
    if added:
        records.append(normalized)
        records.sort(key=lambda r: r["surname_key"])

    out = _write_variant_surfaces(props, records)
    full_name = str(normalized.get("full_name") or "").strip()
    if full_name:
        aliases = [str(a) for a in as_list(out.get("aliases")) if str(a).strip()]
        if full_name not in aliases:
            aliases.append(full_name)
            out["aliases"] = aliases
    if touch_collected_at:
        out["collected_at"] = normalized.get("collected_at") or now_iso()
    return out, added


def apply_variants_to_props(
    props: Dict[str, Any], records: List[Dict[str, Any]]
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Union several variant records into props.

    Args:
        props: Individual node properties (not mutated).
        records: Variant records to apply.

    Returns:
        (updated props, newly added records).
    """
    out = dict(props)
    added: List[Dict[str, Any]] = []
    for record in records:
        out, was_added = apply_variant_to_props(out, record)
        if was_added:
            normalized = normalize_variant_record(record)
            if normalized is not None:
                added.append(normalized)
    return out, added


def surname_evidence(props: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """Alternate-surname evidence map for one node.

    Every surname that is NOT the node's primary surname but is
    tied to the node by stored evidence: variant records, flat
    alternate surnames, seed-anchor variants, the maiden name,
    and a recorded married surname. This is the evidence set the
    Track K variant-duplicate guard matches against.

    Args:
        props: Individual node properties.

    Returns:
        ``{surname_key: {display, kind, provenance, citation}}``
        with kind one of variant / alternate_surname /
        seed_anchor / maiden_name / married_name.
    """
    primary_key = primary_surname_key(props)
    evidence: Dict[str, Dict[str, str]] = {}

    def _add(key: str, display: str, kind: str, provenance: str = "", citation: str = "") -> None:
        if not key or (primary_key and key == primary_key):
            return
        if key not in evidence:
            evidence[key] = {
                "display": display or key.title(),
                "kind": kind,
                "provenance": provenance,
                "citation": citation,
            }

    for record in variant_records(props):
        _add(
            record["surname_key"],
            record["surname"],
            "variant",
            record.get("provenance", ""),
            record.get("citation", ""),
        )
    for item in as_list(props.get("alternate_surnames")):
        surname = (
            str(item.get("surname") or item.get("last_name") or "")
            if isinstance(item, dict)
            else str(item or "")
        )
        _add(surname_key(surname), display_surname(surname), "alternate_surname")
    anchors = parse_json(props.get("seed_anchors"))
    if isinstance(anchors, dict):
        for item in as_list(anchors.get("alternate_surnames")):
            surname = str(item or "")
            _add(surname_key(surname), display_surname(surname), "seed_anchor")
    for key_name in MAIDEN_NAME_KEYS:
        value = props.get(key_name)
        if value:
            _add(
                surname_key(value),
                display_surname(value),
                "maiden_name",
                PROVENANCE_MAIDEN_NAME_RECORD,
                f"{key_name} recorded on node",
            )
    for key_name in MARRIED_NAME_KEYS:
        value = props.get(key_name)
        if value:
            _add(
                surname_key(value),
                display_surname(value),
                "married_name",
                PROVENANCE_MAIDEN_NAME_RECORD,
                f"{key_name} recorded on node",
            )
    return evidence


def variant_full_names(props: Dict[str, Any]) -> List[str]:
    """Full alternate-name forms stored on variant records.

    Args:
        props: Individual node properties.

    Returns:
        Distinct full_name strings from variant records.
    """
    names: List[str] = []
    for record in variant_records(props):
        full = str(record.get("full_name") or "").strip()
        if full and full not in names:
            names.append(full)
    return names


def maiden_surname_of(props: Dict[str, Any]) -> Tuple[str, str]:
    """(surname_key, display) of the node's maiden surname, or ("", "").

    Args:
        props: Individual node properties.

    Returns:
        Maiden surname key and display form.
    """
    for key_name in MAIDEN_NAME_KEYS:
        value = props.get(key_name)
        if value and surname_key(value):
            return surname_key(value), display_surname(value)
    return "", ""


def derive_maiden_variants(
    props: Dict[str, Any], collected_at: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Variant records derived from a node's maiden/married name props.

    Track K5: ``maiden_name`` set on an Individual derives that
    surname as a variant (provenance ``maiden_name_record``);
    symmetrically, a married surname recorded alongside the
    maiden name derives as a variant relative to a maiden primary
    surname. The primary surname itself is never derived (search
    already tests it).

    Args:
        props: Individual node properties.
        collected_at: Timestamp for derived records (defaults now).

    Returns:
        Derived variant records (possibly empty).
    """
    stamp = str(collected_at or "").strip() or now_iso()
    primary_key = primary_surname_key(props)
    first = first_name_of(props)
    source_url = str(props.get("source_url") or "").strip()
    records: List[Dict[str, Any]] = []

    maiden_key, maiden_display = maiden_surname_of(props)
    if maiden_key and maiden_key != primary_key:
        records.append(build_variant_record(
            maiden_display,
            PROVENANCE_MAIDEN_NAME_RECORD,
            citation="maiden_name recorded on node",
            source_url=source_url,
            full_name=f"{first} {maiden_display}".strip(),
            collected_at=stamp,
        ))
    for key_name in MARRIED_NAME_KEYS:
        value = props.get(key_name)
        married_key = surname_key(value)
        if married_key and married_key != primary_key and married_key != maiden_key:
            married_display = display_surname(value)
            records.append(build_variant_record(
                married_display,
                PROVENANCE_MAIDEN_NAME_RECORD,
                citation=f"{key_name} recorded alongside maiden_name",
                source_url=source_url,
                full_name=f"{first} {married_display}".strip(),
                collected_at=stamp,
            ))
    return records


def merged_variant_props(
    canonical: Dict[str, Any], duplicate: Dict[str, Any]
) -> Dict[str, Any]:
    """Variant surfaces for a merge survivor (Track K4).

    Unions both sides' variant records and alternate surnames;
    the duplicate's primary surname becomes a variant on the
    survivor with provenance ``merge_duplicate`` (when it differs
    from the canonical primary surname), and the duplicate's full
    name joins ``aliases``. Canonical seeded variants are never
    dropped.

    Args:
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.

    Returns:
        Props dict carrying only the variant-related keys
        (``name_variants``, ``alternate_surnames``,
        ``seed_anchors``, ``aliases``) for the survivor.
    """
    out = dict(canonical)
    records = variant_records(canonical)
    for record in variant_records(duplicate):
        out, _added = apply_variant_to_props(out, record, touch_collected_at=False)
        records = variant_records(out)
    dup_primary_key = primary_surname_key(duplicate)
    canon_primary_key = primary_surname_key(canonical)
    if dup_primary_key and dup_primary_key != canon_primary_key:
        dup_display = display_surname(
            duplicate.get("last_name") or duplicate.get("full_name")
        )
        record = build_variant_record(
            dup_display,
            PROVENANCE_MERGE_DUPLICATE,
            citation=(
                "surname of merged duplicate "
                f"'{duplicate.get('full_name') or dup_display}'"
            ),
            full_name=str(duplicate.get("full_name") or "").strip(),
            collected_at=now_iso(),
        )
        out, _added = apply_variant_to_props(out, record, touch_collected_at=False)
    # The duplicate's maiden surname is variant evidence too.
    for record in derive_maiden_variants(duplicate):
        out, _added = apply_variant_to_props(out, record, touch_collected_at=False)
    aliases = [str(a) for a in as_list(out.get("aliases")) if str(a).strip()]
    for alias in as_list(duplicate.get("aliases")):
        text = str(alias or "").strip()
        if text and text not in aliases:
            aliases.append(text)
    # Both full names stay as aliases (merge contract: neither
    # reported name form is lost).
    for name_val in (canonical.get("full_name"), duplicate.get("full_name")):
        text = str(name_val or "").strip()
        if text and text not in aliases:
            aliases.append(text)
    result: Dict[str, Any] = {
        "name_variants": out.get("name_variants") or [],
        "alternate_surnames": out.get("alternate_surnames") or [],
        "seed_anchors": out.get("seed_anchors") or {},
    }
    if aliases:
        result["aliases"] = aliases
    return result
