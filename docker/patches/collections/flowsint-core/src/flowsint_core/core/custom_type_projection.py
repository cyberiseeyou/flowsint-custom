"""Semantic field mapping and base-type projection for custom types.

Custom types may extend a code-defined base type (``Individual``,
``Phone``, ...) and map their own fields to canonical meanings
(``person_name``, ``phone``, ``birth_date``, ...). This module is
the single, dependency-free implementation of that mapping layer:

* :data:`CANONICAL_MEANINGS` — the meaning vocabulary with
  investigator-facing labels and explanations.
* :func:`semantic_map_from_schema` — extract ``field -> meaning``
  from a custom type's JSON schema.
* :func:`project_props` — project a custom-type node's property
  dict onto its base type's schema: canonical fields are filled
  from mapped custom fields, investigator-entered canonical values
  always win, and every original property is preserved. For
  ``Individual`` bases it also synthesizes structured
  ``seed_anchors`` from mapped fields so the person-verification
  gate can corroborate candidates against them. Unmapped fields
  never become anchors.
* :func:`anchors_from_semantics` — the gate-ready anchor fragment
  (name parts, birth, streets, identifiers) implied by mapped
  fields alone.

The module is standard-library only so it can run identically in
flowsint-core, in the enricher base, and in the host-side OSINT
scrapers (deployed there as ``semantic_projection``). Keep the two
copies in sync.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Canonical semantic meanings a custom field can declare. Order is
#: the editor dropdown order: identity first, then contact, then
#: place, then generic.
CANONICAL_MEANINGS: Dict[str, Dict[str, str]] = {
    "person_name": {
        "label": "Person name",
        "description": (
            "Full name of a person. Drives name matching, merge "
            "candidates, and the verification gate's name agreement."
        ),
    },
    "birth_date": {
        "label": "Birth date",
        "description": (
            "Date of birth (YYYY-MM-DD; partial dates OK). A strong "
            "verification anchor."
        ),
    },
    "birth_year": {
        "label": "Birth year",
        "description": "Year of birth only. A strong verification anchor.",
    },
    "phone": {
        "label": "Phone number",
        "description": (
            "Phone number, full or masked. Full numbers become "
            "identifiers; masked numbers are kept as partial "
            "identifiers for corroboration."
        ),
    },
    "email": {
        "label": "Email address",
        "description": (
            "Email address, full or masked. Masked addresses are "
            "kept as partial identifiers."
        ),
    },
    "street_address": {
        "label": "Street address",
        "description": (
            "Street line of an address. Combined with city/state/ZIP "
            "it becomes a strong verification anchor."
        ),
    },
    "city": {
        "label": "City",
        "description": "City of an address or residence.",
    },
    "state": {
        "label": "State / region",
        "description": "State or region of an address or residence.",
    },
    "zip": {
        "label": "ZIP / postal code",
        "description": "ZIP or postal code of an address.",
    },
    "username": {
        "label": "Username / handle",
        "description": "Online username or handle for account discovery.",
    },
    "url": {
        "label": "URL",
        "description": "Web URL (profile, photo, or page link).",
    },
    "date": {
        "label": "Date",
        "description": "A generic date associated with this entity.",
    },
    "free_text": {
        "label": "Free text",
        "description": (
            "Plain text with no machine meaning. Searchable, but "
            "never used as a verification anchor."
        ),
    },
}

#: Primary (identity) field per code base type, used to fill the
#: base schema's required identity field from mapped values.
BASE_PRIMARY_FIELDS: Dict[str, str] = {
    "individual": "full_name",
    "organization": "name",
    "phone": "number",
    "email": "email",
    "location": "address",
    "username": "value",
    "website": "url",
    "image": "url",
    "domain": "domain",
    "document": "title",
    "phrase": "text",
}

_MASK_CHARS = ("*", "x", "X", "•", "·")


def canonical_base_name(base_type: Optional[str]) -> str:
    """Return the canonical lowercase base-type key.

    Args:
        base_type: Base type name in any case, or None.

    Returns:
        Lowercased, stripped base name ("" when absent).
    """
    return str(base_type or "").strip().lower()


def is_person_base(base_type: Optional[str]) -> bool:
    """True when a base type receives person treatment.

    Args:
        base_type: Base type name in any case, or None.

    Returns:
        True only for the ``Individual`` base.
    """
    return canonical_base_name(base_type) == "individual"


def semantic_map_from_schema(schema: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Extract the ``field -> canonical meaning`` map from a schema.

    Reads ``semantic`` keys on JSON-schema properties, plus an
    optional schema-level ``semantic_map`` dict (property-level
    declarations win). Unknown meanings are dropped.

    Args:
        schema: Custom type JSON schema dict, or None.

    Returns:
        Mapping of field name to canonical meaning.
    """
    schema = schema or {}
    mapping: Dict[str, str] = {}
    declared = schema.get("semantic_map")
    if isinstance(declared, dict):
        for field, meaning in declared.items():
            meaning = str(meaning or "").strip()
            if meaning in CANONICAL_MEANINGS:
                mapping[str(field)] = meaning
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for field, info in properties.items():
            if isinstance(info, dict):
                meaning = str(info.get("semantic") or "").strip()
                if meaning in CANONICAL_MEANINGS:
                    mapping[str(field)] = meaning
    return mapping


def parse_semantic_map(value: Any) -> Dict[str, str]:
    """Coerce a stored semantic-map prop (dict or JSON string).

    Args:
        value: Raw ``semantic_map`` property value.

    Returns:
        Mapping of field name to canonical meaning.
    """
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    if not isinstance(value, dict):
        return {}
    return {
        str(field): str(meaning)
        for field, meaning in value.items()
        if str(meaning) in CANONICAL_MEANINGS
    }


def _clean(value: Any) -> str:
    """Return a stripped string form of a scalar value."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    return str(value).strip()


def _values_for(
    props: Dict[str, Any], semantic_map: Dict[str, str], meaning: str
) -> List[str]:
    """All non-empty string values mapped to one meaning, in field order."""
    values: List[str] = []
    for field, field_meaning in semantic_map.items():
        if field_meaning != meaning:
            continue
        raw = props.get(field)
        if isinstance(raw, (list, tuple)):
            values.extend(_clean(item) for item in raw if _clean(item))
        elif _clean(raw):
            values.append(_clean(raw))
    return values


def _first_for(
    props: Dict[str, Any], semantic_map: Dict[str, str], meaning: str
) -> str:
    """First non-empty value mapped to a meaning ("" when none)."""
    values = _values_for(props, semantic_map, meaning)
    return values[0] if values else ""


def split_person_name(full_name: str) -> Tuple[str, str, str]:
    """Split a full name into (first, middle, last).

    Args:
        full_name: Person name text.

    Returns:
        Tuple of first name, joined middle names, and last name.
    """
    parts = [p for p in re.split(r"\s+", (full_name or "").strip()) if p]
    if not parts:
        return "", "", ""
    if len(parts) == 1:
        return parts[0], "", ""
    return parts[0], " ".join(parts[1:-1]), parts[-1]


def is_masked_phone(value: str) -> bool:
    """True when a phone value is masked/partial rather than full.

    Args:
        value: Phone text.

    Returns:
        True when mask characters are present or fewer than seven
        digits are visible.
    """
    text = value or ""
    digits = re.sub(r"\D", "", text)
    if any(char in text for char in _MASK_CHARS):
        return True
    return 0 < len(digits) < 7


def is_masked_email(value: str) -> bool:
    """True when an email value is masked/partial rather than full.

    Args:
        value: Email text.

    Returns:
        True when mask characters appear before the ``@``.
    """
    local = (value or "").split("@")[0]
    return any(char in local for char in _MASK_CHARS)


def _parse_birth(value: str) -> Tuple[Optional[int], Optional[int]]:
    """Parse (year, month) from a birth-date/year string."""
    text = _clean(value)
    match = re.search(r"(\d{4})(?:[-/](\d{1,2}))?", text)
    if not match:
        return None, None
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else None
    if month is not None and not 1 <= month <= 12:
        month = None
    return year, month


def anchors_from_semantics(
    props: Dict[str, Any], semantic_map: Dict[str, str]
) -> Dict[str, Any]:
    """Gate-ready anchors implied by semantically mapped fields.

    Only mapped fields contribute; unmapped free text is never
    promoted to an anchor.

    Args:
        props: Node property dict.
        semantic_map: Field -> canonical meaning mapping.

    Returns:
        Dict with name parts, birth year/month (exact when stated),
        streets/cities/states, full and partial identifiers.
    """
    name = _first_for(props, semantic_map, "person_name")
    first, middle, last = split_person_name(name)
    birth_year, birth_month = _parse_birth(
        _first_for(props, semantic_map, "birth_date")
    )
    if birth_year is None:
        birth_year, _ = _parse_birth(
            _first_for(props, semantic_map, "birth_year")
        )
        birth_month = None
    phones = _values_for(props, semantic_map, "phone")
    emails = _values_for(props, semantic_map, "email")
    street = _first_for(props, semantic_map, "street_address")
    city = _first_for(props, semantic_map, "city")
    state = _first_for(props, semantic_map, "state")
    zip_code = _first_for(props, semantic_map, "zip")
    return {
        "first": first,
        "last": last,
        "middle_names": [middle] if middle else [],
        "birth_year": birth_year,
        "birth_month": birth_month,
        "birth_year_exact": birth_year is not None,
        "streets": [street] if street else [],
        "cities": [city] if city else [],
        "states": [state] if state else [],
        "addresses": (
            [
                {
                    "street": street,
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                }
            ]
            if street
            else []
        ),
        "phones": [p for p in phones if not is_masked_phone(p)],
        "emails": [e for e in emails if not is_masked_email(e)],
        "partial_phones": [
            {"raw": p} for p in phones if is_masked_phone(p)
        ],
        "partial_emails": [
            {"raw": e} for e in emails if is_masked_email(e)
        ],
    }


def _merge_seed_anchors(
    existing_raw: Any, synthesized: Dict[str, Any]
) -> Dict[str, Any]:
    """Merge synthesized anchors under investigator-stated anchors.

    Investigator anchors always win; synthesized values only fill
    keys that are missing or empty.
    """
    existing: Dict[str, Any] = {}
    if isinstance(existing_raw, dict):
        existing = dict(existing_raw)
    elif isinstance(existing_raw, str) and existing_raw.strip():
        try:
            parsed = json.loads(existing_raw)
            if isinstance(parsed, dict):
                existing = parsed
        except ValueError:
            existing = {}
    merged = dict(synthesized)
    for key, value in existing.items():
        if value not in (None, "", []):
            merged[key] = value
    return merged


def _append_unique(existing: Any, additions: Sequence[Any]) -> List[Any]:
    """Return existing list items plus non-duplicate additions."""
    out: List[Any] = []
    if isinstance(existing, (list, tuple)):
        out.extend(existing)
    elif existing not in (None, ""):
        out.append(existing)
    seen = {json.dumps(item, sort_keys=True, default=str) for item in out}
    for item in additions:
        key = json.dumps(item, sort_keys=True, default=str)
        if key not in seen:
            out.append(item)
            seen.add(key)
    return out


def project_props(
    props: Dict[str, Any],
    base_type: Optional[str],
    semantic_map: Dict[str, str],
    custom_type_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Project custom-type props onto the base type's schema.

    Canonical base fields are filled from semantically mapped
    custom fields only when the canonical field is currently
    empty — investigator-entered canonical values always win.
    Every original property is preserved, and system stamps
    (``custom_type_name``, ``custom_base_type``, ``semantic_map``)
    ride along so downstream consumers can re-project without a
    database lookup.

    Args:
        props: Node property dict (custom-type fields plus any
            canonical/extras already present).
        base_type: Code base type name, or None.
        semantic_map: Field -> canonical meaning mapping.
        custom_type_name: Custom type display name, when known.

    Returns:
        Projected property dict in the base schema's shape.
    """
    out: Dict[str, Any] = dict(props or {})
    base = canonical_base_name(base_type)
    semantic_map = {
        field: meaning
        for field, meaning in (semantic_map or {}).items()
        if meaning in CANONICAL_MEANINGS
    }

    def _fill(key: str, value: Any) -> None:
        if value in (None, "", []):
            return
        if out.get(key) in (None, "", []):
            out[key] = value

    name = _first_for(out, semantic_map, "person_name")
    if name:
        first, middle, last = split_person_name(name)
        _fill("full_name", name)
        _fill("first_name", first)
        _fill("middle_name", middle)
        _fill("last_name", last)
        if base == "organization":
            _fill("name", name)

    birth_date = _first_for(out, semantic_map, "birth_date")
    birth_year_text = _first_for(out, semantic_map, "birth_year")
    if birth_date:
        _fill("birth_date", birth_date[:10])
    elif birth_year_text:
        year, _month = _parse_birth(birth_year_text)
        if year is not None:
            _fill("birth_date", str(year))
            _fill("birth_year", year)

    phones = _values_for(out, semantic_map, "phone")
    if phones:
        full = [p for p in phones if not is_masked_phone(p)]
        masked = [p for p in phones if is_masked_phone(p)]
        if full:
            out["phone_numbers"] = _append_unique(
                out.get("phone_numbers"),
                [{"number": p} for p in full],
            )
            _fill("number", full[0])
        if masked:
            out["partial_phones"] = _append_unique(
                out.get("partial_phones"), [{"raw": p} for p in masked]
            )

    emails = _values_for(out, semantic_map, "email")
    if emails:
        full_emails = [e for e in emails if not is_masked_email(e)]
        masked_emails = [e for e in emails if is_masked_email(e)]
        if full_emails:
            out["email_addresses"] = _append_unique(
                out.get("email_addresses"),
                [{"email": e} for e in full_emails],
            )
            _fill("email", full_emails[0])
        if masked_emails:
            out["partial_emails"] = _append_unique(
                out.get("partial_emails"),
                [{"raw": e} for e in masked_emails],
            )

    street = _first_for(out, semantic_map, "street_address")
    city = _first_for(out, semantic_map, "city")
    state = _first_for(out, semantic_map, "state")
    zip_code = _first_for(out, semantic_map, "zip")
    if street or city or state or zip_code:
        address = {
            "address": street,
            "city": city,
            "state": state,
            "zip": zip_code,
            "country": _clean(out.get("country")),
        }
        _fill("current_address", address)
        residence = ", ".join(part for part in (city, state) if part)
        _fill("place_of_residence", residence)
        if base == "location":
            _fill("address", street)
            _fill("city", city)
            _fill("zip", zip_code)
            _fill("state", state)

    usernames = _values_for(out, semantic_map, "username")
    if usernames:
        out["usernames"] = _append_unique(out.get("usernames"), usernames)
        _fill("value", usernames[0])

    urls = _values_for(out, semantic_map, "url")
    if urls:
        if base in ("image", "website"):
            _fill("url", urls[0])
        elif base == "individual":
            out["social_media_profiles"] = _append_unique(
                out.get("social_media_profiles"), urls
            )
        else:
            _fill("url", urls[0])

    generic_date = _first_for(out, semantic_map, "date")
    if generic_date:
        _fill("date", generic_date[:10])

    primary_field = BASE_PRIMARY_FIELDS.get(base)
    if primary_field and out.get(primary_field) in (None, "", []):
        fallback = (
            name
            or _first_for(out, semantic_map, "free_text")
            or _clean(out.get("nodeLabel"))
        )
        if fallback:
            out[primary_field] = fallback

    if base == "individual":
        anchors = anchors_from_semantics(out, semantic_map)
        synthesized: Dict[str, Any] = {
            "middle_names": anchors["middle_names"],
            "addresses": anchors["addresses"],
            "prior_cities": (
                [{"city": city, "state": state}]
                if city and not street
                else []
            ),
            "employment": [],
            "descriptors": {},
        }
        merged = _merge_seed_anchors(out.get("seed_anchors"), synthesized)
        out["seed_anchors"] = json.dumps(merged)

    if custom_type_name:
        out["custom_type_name"] = custom_type_name
    if base_type:
        out["custom_base_type"] = str(base_type)
    if semantic_map:
        out["semantic_map"] = json.dumps(semantic_map)
    if out.get("nodeLabel") in (None, ""):
        label = name or (
            _clean(out.get(primary_field)) if primary_field else ""
        )
        if label:
            out["nodeLabel"] = label
    return out


def project_serialized_entity(
    entity: Dict[str, Any],
    base_type: Optional[str] = None,
    semantic_map: Optional[Dict[str, str]] = None,
    custom_type_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Project one serialized entity dict using stamps or overrides.

    Args:
        entity: Serialized node dict (model dump or graph props).
        base_type: Authoritative base type; falls back to the
            entity's ``custom_base_type`` stamp.
        semantic_map: Authoritative mapping; falls back to the
            entity's ``semantic_map`` stamp.
        custom_type_name: Authoritative type name; falls back to
            the entity's stamp.

    Returns:
        Projected dict (unchanged when no base/mapping applies).
    """
    entity = dict(entity or {})
    resolved_base = base_type or entity.get("custom_base_type")
    resolved_map = (
        semantic_map
        if semantic_map is not None
        else parse_semantic_map(entity.get("semantic_map"))
    )
    resolved_name = custom_type_name or entity.get("custom_type_name")
    if not resolved_base and not resolved_map:
        return entity
    return project_props(
        entity,
        str(resolved_base) if resolved_base else None,
        resolved_map or {},
        str(resolved_name) if resolved_name else None,
    )
