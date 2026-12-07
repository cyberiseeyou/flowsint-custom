"""Shared helpers for Flowsint custom enrichers.

Renamed from ``common.py`` to ``osint_common.py`` (2026-12-01) so the
custom helpers can never collide with, or be overwritten by, an
upstream Flowsint module of the same name.

Contents:

- ``stamp(node, source=...)`` — provenance stamping: every node a
  custom enricher creates carries ``collected_at`` (ISO 8601 UTC),
  ``source`` / ``sources`` (which source(s) reported it), and an
  ``information_classification`` (observed / corroborated / inferred
  / verified). A second independent source upgrades observed →
  corroborated; verified is never downgraded by stamping.
- Investigation roles — ``mark_subject`` / ``mark_family`` /
  ``mark_related`` set ``investigation_role`` and
  ``enrichment_allowed``. Primary subjects and family members
  (relatives) are unrestricted enrichment targets (Mat, 2026-12-01).
  Associates, co-owners, witnesses, and reverse-lookup discoveries
  stay restricted: ``enrichment_allowed=False`` is enforced by the
  enricher framework gate, the chat tools, and the host API merge
  endpoint.
- ``host_api_post`` — authenticated POST to the host API bridge
  (bearer token from the ``TPS_HOST_API_TOKEN`` environment variable).
- ``RelationshipTracker`` — separates node deduplication from
  relationship deduplication so two people sharing a phone, email,
  or address each keep their own relationship to the shared node.
- Nickname map + name/date helpers (mirrors scrapers/name_variants.py).
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests

from flowsint_enrichers import partial_identifiers as _pi
from flowsint_enrichers import temporal_relevance as _tr

logger = logging.getLogger("flowsint_enrichers.osint_common")

# Investigation roles (stored on Individual nodes).
ROLE_PRIMARY_SUBJECT = "primary_subject"
ROLE_FAMILY_MEMBER = "family_member"
ROLE_RELATED_PERSON = "related_person"
ROLE_ASSOCIATE = "associate"
ROLE_WITNESS = "witness"
ROLE_ORGANIZATION_CONTACT = "organization_contact"

# Information classifications (stored on nodes and relationships).
CLASS_OBSERVED = "observed"          # directly returned by a source
CLASS_CORROBORATED = "corroborated"  # supported by 2+ independent sources
CLASS_INFERRED = "inferred"          # derived conclusion (e.g. LLM)
CLASS_VERIFIED = "verified"          # reviewed + accepted by investigator

# Nickname (lowercase) -> formal first name. Mirrors
# scrapers/name_variants.py — keep the two in sync.
NICKNAME_TO_FORMAL = {
    "jim": "James", "jimmy": "James", "jamie": "James",
    "bob": "Robert", "bobby": "Robert", "rob": "Robert",
    "robbie": "Robert", "bert": "Robert",
    "bill": "William", "billy": "William", "will": "William",
    "willie": "William", "liam": "William",
    "tom": "Thomas", "tommy": "Thomas",
    "dick": "Richard", "rick": "Richard", "ricky": "Richard",
    "rich": "Richard",
    "mike": "Michael", "mickey": "Michael", "mick": "Michael",
    "dave": "David", "davey": "David",
    "joe": "Joseph", "joey": "Joseph",
    "dan": "Daniel", "danny": "Daniel",
    "chris": "Christopher", "topher": "Christopher",
    "matt": "Matthew", "mattie": "Matthew",
    "nick": "Nicholas", "nicky": "Nicholas",
    "sam": "Samuel", "sammy": "Samuel",
    "ben": "Benjamin", "benny": "Benjamin",
    "alex": "Alexander", "al": "Alexander",
    "andy": "Andrew", "drew": "Andrew",
    "josh": "Joshua",
    "zach": "Zachary", "zack": "Zachary",
    "steve": "Steven", "stevie": "Steven",
    "johnny": "John", "jack": "John", "jake": "John",
    "hank": "Henry", "harry": "Henry",
    "charlie": "Charles", "chuck": "Charles", "chas": "Charles",
    "ed": "Edward", "eddie": "Edward", "ted": "Edward",
    "teddy": "Edward",
    "fred": "Frederick", "freddie": "Frederick",
    "frank": "Francis", "frankie": "Francis",
    "greg": "Gregory",
    "jerry": "Gerald",
    "larry": "Lawrence",
    "ron": "Ronald", "ronnie": "Ronald",
    "don": "Donald", "donnie": "Donald",
    "ray": "Raymond",
    "pete": "Peter",
    "pat": "Patrick", "patty": "Patrick",
    "tony": "Anthony",
    "vince": "Vincent", "vinny": "Vincent",
    "jeff": "Jeffrey",
    "ken": "Kenneth", "kenny": "Kenneth",
    "tim": "Timothy", "timmy": "Timothy",
    "phil": "Philip",
    "randy": "Randall",
    "nathan": "Nathan", "nate": "Nathan",
    "kate": "Katherine", "kathy": "Katherine", "katie": "Katherine",
    "liz": "Elizabeth", "lizzie": "Elizabeth", "beth": "Elizabeth",
    "betsy": "Elizabeth", "betty": "Elizabeth",
    "becky": "Rebecca",
    "maggie": "Margaret", "margie": "Margaret", "peggy": "Margaret",
    "sandy": "Sandra",
    "sue": "Susan",
    "sally": "Sarah", "sadie": "Sarah",
    "jenny": "Jennifer", "jennie": "Jennifer",
    "jessie": "Jessica",
    "tina": "Christina",
    "shelly": "Michelle", "shelley": "Michelle",
    "debbie": "Deborah", "deb": "Deborah",
    "cathy": "Catherine",
    "cindy": "Cynthia",
    "mandy": "Amanda",
    "gabby": "Gabrielle",
    "jackie": "Jacqueline",
    "vicki": "Victoria", "vickie": "Victoria",
    "jill": "Jillian",
    "gail": "Abigail",
    "molly": "Mary", "mamie": "Mary",
    "nellie": "Eleanor", "ellie": "Eleanor",
    "bobbie": "Roberta",
    "billie": "William",
}


def now_iso() -> str:
    """Current UTC time as an ISO 8601 string (collected_at)."""
    return datetime.now(timezone.utc).isoformat()


def _get_prop(node: Any, key: str) -> Any:
    """Read a property from a FlowsintType object or a dict."""
    if isinstance(node, dict):
        props = node.get("nodeProperties") or node
        return props.get(key)
    return getattr(node, key, None)


def _set_prop(node: Any, key: str, value: Any) -> None:
    """Set a property on a FlowsintType object (extras allowed)."""
    setattr(node, key, value)


def stamp(
    node: Any,
    source: Optional[str] = None,
    classification: Optional[str] = None,
    source_reported_at: Optional[str] = None,
) -> Any:
    """Stamp provenance on a Flowsint node, in place; returns the node.

    Sets ``collected_at`` (now, UTC), and when ``source`` is given,
    ``source`` (latest reporter) plus ``sources`` (every distinct
    reporter seen on this object). ``information_classification``
    defaults to "observed"; a second independent source upgrades
    observed → corroborated. "verified" and "inferred" are never
    downgraded by stamping. Failures are logged, never swallowed:
    a node without provenance is a data-quality defect the operator
    must be able to see.

    Args:
        node: A FlowsintType instance (extras are allowed).
        source: Source identifier, e.g. "truepeoplesearch".
        classification: Explicit classification override.
        source_reported_at: Date the source itself reports for the
            fact (e.g. a record date), when the source provides one.
    """
    try:
        _set_prop(node, "collected_at", now_iso())
        sources: Set[str] = set()
        existing = _get_prop(node, "sources")
        if isinstance(existing, (list, tuple, set)):
            sources.update(str(s) for s in existing if s)
        prev_source = _get_prop(node, "source")
        if prev_source:
            sources.add(str(prev_source))
        if source:
            sources.add(source)
            _set_prop(node, "source", source)
        if sources:
            _set_prop(node, "sources", sorted(sources))
        current = _get_prop(node, "information_classification")
        if classification:
            _set_prop(node, "information_classification", classification)
        elif current == CLASS_VERIFIED:
            pass  # investigator verification outranks source stamping
        elif len(sources) >= 2 and current in (None, CLASS_OBSERVED):
            _set_prop(node, "information_classification", CLASS_CORROBORATED)
        elif not current:
            _set_prop(node, "information_classification", CLASS_OBSERVED)
        if source_reported_at:
            _set_prop(node, "source_reported_at", source_reported_at)
    except Exception as exc:  # noqa: BLE001 - log, never hide a stamp failure
        logger.warning(
            "stamp failed for node %r: %s",
            getattr(node, "label", type(node).__name__),
            exc,
        )
    return node


def provenance(source: str) -> Dict[str, str]:
    """Provenance property dict for a relationship created by an enricher."""
    return {
        "collected_at": now_iso(),
        "source": source,
        "information_classification": CLASS_OBSERVED,
    }


# ---------------------------------------------------------------------------
# Partial (masked) identifiers
#
# People-search sources mask phones/emails server-side. The masks are
# stored on the Individual as structured partials (JSON props
# ``partial_phones`` / ``partial_emails``) so they can partially
# verify later candidates and be completed when a full value from
# another source satisfies the mask (``completed_partials`` records
# each completion). Logic lives in partial_identifiers.py, shared
# with the host-side scrapers and entity resolution.
# ---------------------------------------------------------------------------

_PARTIAL_PROP_KEYS = (
    "partial_phones", "partial_emails",
    "phone_prefixes_partial", "masked_emails_partial",
    "completed_partials",
)


def _node_props_dict(node: Any) -> Dict[str, Any]:
    """Collect the partial-identifier props of a node into a dict."""
    if isinstance(node, dict):
        props = node.get("nodeProperties") or node
        return {k: props.get(k) for k in _PARTIAL_PROP_KEYS}
    return {k: _get_prop(node, k) for k in _PARTIAL_PROP_KEYS}


def _identifier_strings(value: Any, attr: str) -> List[str]:
    """Flatten Phone/Email objects or raw strings to value strings."""
    out: List[str] = []
    if value is None:
        return out
    items = value if isinstance(value, (list, tuple)) else [value]
    for item in items:
        if item is None:
            continue
        if isinstance(item, dict):
            raw = item.get(attr) or item.get("value") or item.get("email")
        else:
            raw = getattr(item, attr, None)
        text = str(raw if raw is not None else item).strip()
        if text:
            out.append(text)
    return out


def name_parts_for(individual: Any) -> Dict[str, Any]:
    """Normalized name parts for host-API people searches.

    Repairs the stored-name shape where a middle initial sits
    inside ``last_name`` ("A Labaume" for James A Labaume):
    searches must use the real surname, with the initial kept
    as a middle token for matching. Aliases that agree on
    first + surname contribute fuller variants.

    Args:
        individual: Individual entity or node-like dict.

    Returns:
        Dict with ``first``, ``last``, ``middles``, ``full``,
        and ``variants`` (fullest first).
    """
    first = str(_get_prop(individual, "first_name") or "").strip()
    last = str(_get_prop(individual, "last_name") or "").strip()
    full_name = str(_get_prop(individual, "full_name") or "").strip()
    aliases_raw = _get_prop(individual, "aliases") or []
    aliases = (
        [str(a) for a in aliases_raw if a]
        if isinstance(aliases_raw, (list, tuple)) else []
    )
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "esq", "dds"}

    def _tokens(name: str) -> List[str]:
        text = re.sub(r"[^a-z\s'-]", " ", str(name or "").lower())
        text = text.replace("-", " ").replace("'", "")
        return [t for t in text.split() if t and t not in suffixes]

    def _display(tokens: List[str]) -> str:
        return " ".join(
            t.title() if len(t) > 1 else t.upper() for t in tokens)

    full_t = _tokens(full_name)
    first_t = _tokens(first)
    last_t = _tokens(last)
    middles: List[str] = []
    if len(full_t) >= 2:
        first_tok, surname = full_t[0], full_t[-1]
        middles = full_t[1:-1]
    else:
        first_tok = first_t[0] if first_t else ""
        middles = first_t[1:]
        surname_tokens = list(last_t)
        while len(surname_tokens) >= 2 and len(surname_tokens[0]) == 1:
            middles.append(surname_tokens.pop(0))
        surname = surname_tokens[-1] if surname_tokens else ""
        if len(surname_tokens) > 1:
            middles.extend(surname_tokens[:-1])

    variants: List[str] = []

    def _add(tokens: List[str]) -> None:
        if len(tokens) >= 2:
            form = _display(tokens)
            if form and form not in variants:
                variants.append(form)

    if first_tok and surname:
        _add([first_tok] + middles + [surname])
    for alias in aliases:
        a_t = _tokens(alias)
        if len(a_t) >= 2 and a_t[0] == first_tok and a_t[-1] == surname:
            _add(a_t)
            for tok in a_t[1:-1]:
                if tok not in middles:
                    middles.append(tok)
    if first_tok and surname:
        _add([first_tok, surname])
    variants.sort(key=lambda v: len(v.split()), reverse=True)
    return {
        "first": _display([first_tok]) if first_tok else "",
        "last": _display([surname]) if surname else "",
        "middles": middles,
        "full": variants[0] if variants else full_name,
        "variants": variants,
    }


def location_from_place_text(text: Any) -> Any:
    """Build a Location from place text ("Lincoln, Logan County, IL").

    ``Individual.birth_place``/``death_place`` are Location objects;
    assigning the raw string serializes but is dropped on read-back,
    so enrichers must assign a Location. The full text rides in
    ``address`` (Location has no state field) with city/country
    parsed out when the comma shape allows.
    """
    from flowsint_types import Location

    place = str(text or "").strip()
    if not place:
        return None
    parts = [p.strip() for p in place.split(",") if p.strip()]
    city = parts[0] if parts else ""
    country = "US"
    state = ""
    if parts and parts[-1].upper() in ("USA", "US", "UNITED STATES"):
        country = "US"
        if len(parts) > 2:
            state = parts[-2]
    elif len(parts) > 2:
        country = parts[-1]
        state = parts[-2]
    elif len(parts) == 2:
        state = parts[-1]
    return Location(address=place, city=city, state=state,
                    country=country, zip="")


def residence_city_state(
    individual: Any,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """(street, city, state) from residence/address props.

    Reads ``place_of_residence`` text first, then a structured
    ``current_address`` (dict or object with city/state fields),
    so enrichers can pass place corroboration even when the
    residence string was never filled in.
    """
    street, city, state = _parse_residence(
        str(_get_prop(individual, "place_of_residence") or "")
    )
    if city and state:
        return street, city, state
    current = _get_prop(individual, "current_address")
    if isinstance(current, dict):
        return (
            str(current.get("street") or current.get("address") or "") or street,
            str(current.get("city") or "") or city,
            (str(current.get("state") or "").upper()[:2] or None) or state,
        )
    if current:
        return _parse_residence(str(current))
    return street, city, state


def known_identifiers(node: Any) -> Dict[str, Any]:
    """Known full + partial identifiers of a node, for host-API calls.

    Returns the payload fields people-search endpoints accept for
    partial verification: ``known_phones``, ``known_emails``,
    ``known_partial_phones``, ``known_partial_emails``.
    """
    phones = _identifier_strings(_get_prop(node, "phone_numbers"), "number")
    phones += _identifier_strings(_get_prop(node, "phones"), "number")
    phones += _identifier_strings(_get_prop(node, "phone"), "number")
    emails = _identifier_strings(_get_prop(node, "email_addresses"), "email")
    emails += _identifier_strings(_get_prop(node, "emails"), "email")
    emails += _identifier_strings(_get_prop(node, "email"), "email")
    partial_phones, partial_emails = _pi.partials_from_props(
        _node_props_dict(node)
    )
    return {
        "known_phones": sorted(set(phones)),
        "known_emails": sorted(set(e.lower() for e in emails)),
        "known_partial_phones": partial_phones,
        "known_partial_emails": partial_emails,
    }


def _parse_residence(text: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Parse "Street, City, ST ZIP" / "City, ST" into (street, city, state)."""
    parts = [p.strip() for p in (text or "").split(",") if p.strip()]
    if not parts:
        return None, None, None
    state = None
    city = None
    street = None
    for i, part in enumerate(parts):
        m = re.match(r"^([A-Za-z]{2})\b", part)
        if m and len(part) <= 12:
            state = m.group(1).upper()
            if i > 0:
                city = parts[i - 1]
            break
    if city is None:
        city = parts[0]
    if len(parts) >= 3 and parts[0] != city:
        street = parts[0]
    return street, city, state


def _json_prop(value: Any, kind: type) -> Any:
    """Parse a JSON-string prop into ``kind`` (dict/list), else empty."""
    if isinstance(value, kind):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return kind()
        return parsed if isinstance(parsed, kind) else kind()
    return kind()


def _seed_anchor_props(individual: Any) -> Dict[str, Any]:
    """Structured seed anchors stored on an Individual.

    Reads the ``seed_anchors`` JSON prop (written by
    create_primary_subject / create_node from the investigator's
    stated facts), falling back to the individual structured
    props (middle_name, known_addresses, prior_cities,
    employment, descriptors). Investigator prose is never parsed
    here — anchors must be structured to be checkable.
    """
    stored = _json_prop(_get_prop(individual, "seed_anchors"), dict)

    def _pick(key: str) -> Any:
        value = stored.get(key)
        return value if value not in (None, "", []) else _get_prop(individual, key)

    middle_names: List[str] = []
    raw_middles = _pick("middle_names") or _get_prop(individual, "middle_name")
    if isinstance(raw_middles, (list, tuple)):
        middle_names = [str(v).strip() for v in raw_middles if str(v).strip()]
    elif isinstance(raw_middles, str) and raw_middles.strip():
        middle_names = [raw_middles.strip()]

    addresses = _json_prop(_pick("addresses") or _pick("known_addresses"), list)
    prior_cities = _json_prop(_pick("prior_cities"), list)
    employment = _json_prop(_pick("employment"), list)
    descriptors = _json_prop(_pick("descriptors"), dict)
    for key in ("sex", "gender", "height", "weight", "ethnicity"):
        value = _get_prop(individual, key)
        if value and key not in descriptors:
            descriptors[key] = value
    return {
        "middle_names": middle_names,
        "addresses": [a for a in addresses if isinstance(a, dict)],
        "prior_cities": [p for p in prior_cities if isinstance(p, dict)],
        "employment": [e for e in employment if isinstance(e, dict)],
        "descriptors": descriptors,
    }


def _sketch_exclusions(sketch_id: Optional[str]) -> List[Dict[str, Any]]:
    """Active wrong-person exclusion fingerprints for a sketch.

    Fail-soft: any failure (service unavailable, no DB) returns
    [] and is logged — exclusions are an additional guard, and
    their absence must not break enrichment.
    """
    if not sketch_id or sketch_id == "system":
        return []
    try:
        from flowsint_core.core.services.exclusion_service import (
            active_exclusion_fingerprints,
        )

        return active_exclusion_fingerprints(sketch_id)
    except Exception as exc:  # noqa: BLE001 - fail-soft guard
        logger.warning("exclusion lookup failed for %s: %s", sketch_id, exc)
        return []


def subject_facts(
    individual: Any,
    nodes: Optional[List[Dict[str, Any]]] = None,
    edges: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Known subject facts for person-verification corroboration.

    Builds the SubjectFacts dict the host API forwards to the
    people-search scrapers, where candidates must match the name
    AND corroborate against these facts before anything fans out:

    * names/aliases, birth year, and age from the Individual;
    * cities/states/streets from ``place_of_residence`` (and a
      ``current_address`` prop when present) plus graph Location
      neighbors of the subject;
    * phones/emails/partials via :func:`known_identifiers` plus
      graph Phone/Email neighbors;
    * relative names from RELATED_TO / IS_RELATED_TO Individual
      neighbors in the graph.

    Graph-derived facts are best-effort: without nodes/edges (or
    when the subject is not in the graph yet) the Individual's
    own fields still apply.

    Seed anchors (middle names, known addresses, prior cities,
    employment, descriptors) and sketch exclusions ride along so
    the gate can use ALL investigator-stated facts: a candidate
    matching none of the strong anchors is a lead, never a match
    (Farrah E wrong-match, 2026-12-02).
    """
    parts = name_parts_for(individual)
    first = parts["first"]
    last = parts["last"]
    full_name = str(_get_prop(individual, "full_name") or "").strip()
    aliases_raw = _get_prop(individual, "aliases") or []
    aliases = [str(a) for a in aliases_raw if a] if isinstance(aliases_raw, (list, tuple)) else []
    for variant in parts["variants"]:
        if variant not in aliases:
            aliases.append(variant)
    anchor_props = _seed_anchor_props(individual)
    middle_names = anchor_props["middle_names"] or [
        str(m) for m in parts.get("middles") or []
    ]
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    birth_year_exact = False
    birth_date_raw = _get_prop(individual, "birth_date")
    if birth_date_raw:
        m = re.search(r"(\d{4})", str(birth_date_raw))
        if m:
            birth_year = int(m.group(1))
            birth_year_exact = True
        mm = re.search(r"\d{4}[-/](0?[1-9]|1[0-2])\b", str(birth_date_raw))
        if mm:
            birth_month = int(mm.group(1))
    if birth_year is None:
        raw = _get_prop(individual, "birth_year")
        if raw:
            m = re.search(r"(\d{4})", str(raw))
            if m:
                birth_year = int(m.group(1))
    age_raw = _get_prop(individual, "age")
    try:
        age = int(age_raw) if age_raw is not None else None
    except (TypeError, ValueError):
        age = None

    cities: List[str] = []
    states: List[str] = []
    streets: List[str] = []

    def _add_place(street: Any, city: Any, state: Any) -> None:
        if street:
            streets.append(str(street))
        if city:
            cities.append(str(city))
        if state:
            states.append(str(state).upper()[:2])

    street, city, state = _parse_residence(
        str(_get_prop(individual, "place_of_residence") or "")
    )
    _add_place(street, city, state)
    current = _get_prop(individual, "current_address")
    if isinstance(current, dict):
        _add_place(current.get("street"), current.get("city"), current.get("state"))
    elif current:
        _add_place(*_parse_residence(str(current)))
    for addr in anchor_props["addresses"]:
        _add_place(addr.get("street"), addr.get("city"), addr.get("state"))
    for prior in anchor_props["prior_cities"]:
        _add_place(None, prior.get("city"), prior.get("state"))

    known = known_identifiers(individual)
    phones = list(known["known_phones"])
    emails = list(known["known_emails"])
    relative_names: List[str] = []

    if nodes and edges:
        try:
            from flowsint_enrichers.report_builder import find_anchor

            anchor = find_anchor(
                nodes, full_name,
                birth_date=str(_get_prop(individual, "birth_date") or "") or None,
                age=age,
            )
        except Exception as exc:  # noqa: BLE001 - graph facts are best-effort
            logger.warning("subject_facts anchor lookup failed: %s", exc)
            anchor = None
        if anchor:
            by_id = {n["id"]: n for n in nodes}
            anchor_id = anchor["id"]
            for edge in edges:
                if edge["source"] == anchor_id:
                    other = by_id.get(edge["target"])
                elif edge["target"] == anchor_id:
                    other = by_id.get(edge["source"])
                else:
                    continue
                if not other:
                    continue
                props = other["props"]
                ntype = other["type"]
                if "location" in ntype:
                    _add_place(
                        props.get("address") or props.get("street"),
                        props.get("city"),
                        props.get("state"),
                    )
                elif "phone" in ntype:
                    number = props.get("number") or props.get("phone")
                    if number:
                        phones.append(str(number))
                elif "email" in ntype:
                    email = props.get("email") or props.get("value")
                    if email:
                        emails.append(str(email).lower())
                elif "individual" in ntype and "related" in edge["label"].lower():
                    name = props.get("full_name")
                    if name:
                        relative_names.append(str(name))

    def _dedupe(values: List[str]) -> List[str]:
        seen: Set[str] = set()
        out: List[str] = []
        for value in values:
            key = value.strip().lower()
            if key and key not in seen:
                seen.add(key)
                out.append(value.strip())
        return out

    return {
        "first": first,
        "last": last,
        "middle_names": middle_names,
        "aliases": _dedupe(aliases),
        "birth_year": birth_year,
        "birth_month": birth_month,
        "birth_year_exact": birth_year_exact,
        "age": age,
        "cities": _dedupe(cities),
        "states": _dedupe(states),
        "streets": _dedupe(streets),
        "phones": _dedupe(phones),
        "emails": _dedupe(emails),
        "partial_phones": known["known_partial_phones"],
        "partial_emails": known["known_partial_emails"],
        "relative_names": _dedupe(relative_names),
        "anchors": {
            "middle_names": middle_names,
            "addresses": anchor_props["addresses"],
            "prior_cities": anchor_props["prior_cities"],
            "employment": anchor_props["employment"],
            "descriptors": anchor_props["descriptors"],
        },
    }


def graph_subject_facts(enricher: Any, individual: Any) -> Dict[str, Any]:
    """Subject facts including graph neighbors, via an enricher's graph.

    Reads the sketch graph through the enricher's graph service;
    any failure degrades to Individual-only facts (logged, never
    fatal — verification simply has less to corroborate against).
    """
    nodes: Optional[List[Dict[str, Any]]] = None
    edges: Optional[List[Dict[str, Any]]] = None
    graph_service = getattr(enricher, "_graph_service", None)
    if graph_service is not None:
        try:
            from flowsint_enrichers.report_builder import normalize_graph

            nodes, edges = normalize_graph(graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001 - degrade to node-only facts
            logger.warning("graph_subject_facts graph read failed: %s", exc)
    facts = subject_facts(individual, nodes, edges)
    facts["exclusions"] = _sketch_exclusions(
        getattr(enricher, "sketch_id", None)
    )
    return facts


def verification_ok(result: Dict[str, Any]) -> bool:
    """True when a host people-search result carries a verified match.

    Fail-closed: a missing verification block (older host build)
    counts as unverified, so no person data fans out on trust.
    """
    verification = result.get("verification") or {}
    return bool(verification.get("verified"))


def verification_summary(verification: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compact identity-verification summary for record Documents."""
    verification = verification or {}
    chosen = verification.get("chosen_verdict") or {}
    return {
        "verified": bool(verification.get("verified")),
        "ambiguous": bool(verification.get("ambiguous")),
        "name_agreement": chosen.get("name_agreement"),
        "tier": chosen.get("tier"),
        "corroborators": chosen.get("corroborators") or [],
        "anchors_matched": chosen.get("anchors_matched") or [],
        "anchors_contradicted": chosen.get("anchors_contradicted") or [],
        "anchors_unchecked": chosen.get("anchors_unchecked") or [],
        "rejects": chosen.get("rejects") or [],
        "score": chosen.get("score"),
        "reasons": chosen.get("reasons") or [],
        "leads": [
            {
                "name": lead.get("name"),
                "age": lead.get("age"),
                "city": lead.get("city"),
                "state": lead.get("state"),
                "verdict": {
                    "name_agreement": (lead.get("verdict") or {}).get("name_agreement"),
                    "tier": (lead.get("verdict") or {}).get("tier"),
                    "rejects": (lead.get("verdict") or {}).get("rejects") or [],
                    "anchors_matched": (lead.get("verdict") or {}).get("anchors_matched") or [],
                    "anchors_contradicted": (lead.get("verdict") or {}).get("anchors_contradicted") or [],
                    "reasons": (lead.get("verdict") or {}).get("reasons") or [],
                },
            }
            for lead in verification.get("leads") or []
            if isinstance(lead, dict)
        ],
    }


def write_leads_document(
    enricher: Any,
    individual: Any,
    source_label: str,
    source: str,
    verification: Optional[Dict[str, Any]],
) -> bool:
    """Write a candidate-leads Document for an unverified search.

    When the gate verifies no candidate, the name-agreeing
    candidates are investigator leads: their scorecards (anchors
    matched/contradicted/unchecked, reject reasons) are recorded
    on a Document linked to the subject, and nothing fans out.
    Returns True when a Document was written.
    """
    verification = verification or {}
    leads = verification.get("leads") or []
    verdicts = verification.get("candidate_verdicts") or []
    if not leads and not verdicts:
        return False
    try:
        from flowsint_types import Document
    except Exception:  # noqa: BLE001 - types unavailable in unit tests
        return False
    subject_name = str(_get_prop(individual, "full_name") or "subject")
    lead_rows = []
    for lead in leads:
        if not isinstance(lead, dict):
            continue
        verdict = lead.get("verdict") or {}
        lead_rows.append({
            "name": lead.get("name"),
            "age": lead.get("age"),
            "city": lead.get("city"),
            "state": lead.get("state"),
            "name_agreement": verdict.get("name_agreement"),
            "tier": verdict.get("tier"),
            "score": verdict.get("score"),
            "anchors_matched": verdict.get("anchors_matched") or [],
            "anchors_contradicted": verdict.get("anchors_contradicted") or [],
            "anchors_unchecked": verdict.get("anchors_unchecked") or [],
            "rejects": verdict.get("rejects") or [],
            "reasons": verdict.get("reasons") or [],
        })
    rejected_rows = [
        {
            "name_agreement": v.get("name_agreement"),
            "rejects": v.get("rejects") or [],
            "reasons": v.get("reasons") or [],
        }
        for v in verdicts
        if isinstance(v, dict) and v.get("rejects")
    ]
    doc = Document(
        title=f"{source_label} candidate leads: {subject_name}",
        description=json.dumps({
            "identity_verification": verification_summary(verification),
            "leads": lead_rows,
            "rejected_candidates": rejected_rows,
            "note": (
                "No candidate passed the person-verification gate; "
                "these candidates are leads only and were not fanned out."
            ),
        }, indent=1, default=str)[:12000],
        doc_type="People Search Leads",
        created_date=datetime.now(timezone.utc).isoformat(),
        author=source,
    )
    enricher.create_node(stamp(doc, source=source))
    enricher.create_relationship(
        individual, doc, "HAS_RECORD", properties=provenance(source)
    )
    return True


def unverified_outcome(
    source_label: str,
    subject_name: str,
    verification: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Job outcome for a people-search run with no verified match."""
    verification = verification or {}
    leads = verification.get("leads") or []
    if verification.get("ambiguous"):
        reason = (
            f"{source_label}: multiple verified candidates for "
            f"{subject_name} within the ambiguity margin — "
            "investigator must disambiguate"
        )
    elif leads:
        reason = (
            f"{source_label}: no candidate passed the verification "
            f"gate for {subject_name}; {len(leads)} lead(s) recorded "
            "with scorecards"
        )
    else:
        reason = (
            f"{source_label}: no name-agreeing candidate for {subject_name}"
        )
    return {
        "status": "incomplete",
        "reason": reason,
        "sources_checked": [source_label],
        "sources_unchecked": [],
        "suggested_prerequisites": [],
        "leads": [
            {
                "name": lead.get("name"),
                "age": lead.get("age"),
                "city": lead.get("city"),
                "state": lead.get("state"),
            }
            for lead in leads
            if isinstance(lead, dict)
        ],
    }


def unverified_message(source_label: str, name: str, result: Dict[str, Any]) -> str:
    """Log line explaining why a people-search result was not used."""
    verification = result.get("verification") or {}
    verdicts = verification.get("candidate_verdicts") or []
    reasons: List[str] = []
    for verdict in verdicts[:5]:
        cand_reasons = verdict.get("reasons") or []
        if cand_reasons:
            reasons.append("; ".join(cand_reasons))
    detail = verification.get("detail_verdict") or {}
    if detail.get("reasons"):
        reasons.append("detail: " + "; ".join(detail["reasons"]))
    ambiguity = "ambiguous (multiple verified candidates)" if verification.get("ambiguous") else "no verified candidate"
    suffix = f" — {ambiguity}"
    if reasons:
        suffix += ": " + " | ".join(reasons)
    return (
        f"[{source_label}] No verified match for {name} "
        f"({len(result.get('candidates') or verdicts)} candidates){suffix}"
    )


def merge_partial_identifiers(
    node: Any,
    partial_phones: List[Dict[str, Any]],
    partial_emails: List[Dict[str, Any]],
    source: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Merge new masked identifiers into a node's stored partials.

    Compatible masks accumulate (a prefix mask plus a last-4 mask
    of the same number merge into a stronger partial); conflicting
    masks stay separate. Props are stored as JSON strings.

    Returns:
        The node's full (partial_phones, partial_emails) after merge.
    """
    existing_p, existing_e = _pi.partials_from_props(_node_props_dict(node))
    stamp_time = now_iso()
    merged_p = _pi.merge_phone_partials(
        existing_p, partial_phones or [], source, stamp_time
    )
    merged_e = _pi.merge_email_partials(
        existing_e, partial_emails or [], source, stamp_time
    )
    try:
        if merged_p:
            _set_prop(node, "partial_phones", json.dumps(merged_p))
        if merged_e:
            _set_prop(node, "partial_emails", json.dumps(merged_e))
    except Exception as exc:  # noqa: BLE001 - log, never hide a write failure
        logger.warning("merge_partial_identifiers failed: %s", exc)
    return merged_p, merged_e


def reconcile_partials(
    node: Any,
    full_phones: List[str],
    full_emails: List[str],
    source: str,
) -> List[Dict[str, Any]]:
    """Complete stored partials that new full values satisfy.

    A partial is completed when a full phone/email matches every
    visible position of the mask. Completed partials move to the
    ``completed_partials`` prop with the full value, the completing
    source, and a timestamp; the partial itself is retained there
    as evidence (nothing is deleted).

    Returns:
        The completion records created by this call.
    """
    partial_phones, partial_emails = _pi.partials_from_props(
        _node_props_dict(node)
    )
    if not (partial_phones or partial_emails):
        return []
    completions: List[Dict[str, Any]] = []
    remaining_p: List[Dict[str, Any]] = []
    for partial in partial_phones:
        record = None
        for full in full_phones or []:
            record = _pi.complete_phone_partial(partial, full, source)
            if record:
                break
        if record:
            record["completed_at"] = now_iso()
            record["partial_sources"] = partial.get("sources") or []
            completions.append(record)
        else:
            remaining_p.append(partial)
    remaining_e: List[Dict[str, Any]] = []
    for partial in partial_emails:
        record = None
        for full in full_emails or []:
            record = _pi.complete_email_partial(partial, full, source)
            if record:
                break
        if record:
            record["completed_at"] = now_iso()
            record["partial_sources"] = partial.get("sources") or []
            completions.append(record)
        else:
            remaining_e.append(partial)
    if not completions:
        return []
    try:
        _set_prop(node, "partial_phones", json.dumps(remaining_p))
        _set_prop(node, "partial_emails", json.dumps(remaining_e))
        existing = _pi._coerce_partial_list(
            _get_prop(node, "completed_partials")
        )
        _set_prop(
            node, "completed_partials", json.dumps(existing + completions)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("reconcile_partials failed: %s", exc)
        return []
    for record in completions:
        logger.info(
            "partial completed: %s %s -> %s (by %s)",
            record.get("kind"), record.get("partial_raw"),
            record.get("full"), source,
        )
    return completions


def set_node_prop(node: Any, key: str, value: Any) -> Any:
    """Set a property on a flowsint node object (public wrapper).

    Enrichers use this for investigation props (holder_kind,
    temporal_relevance, ...) that must persist as node properties.
    """
    try:
        _set_prop(node, key, value)
    except Exception as exc:  # noqa: BLE001
        logger.warning("set_node_prop %s failed: %s", key, exc)
    return node


# Sources authoritative for a person's legal name, in priority
# order. Court records and marriage licenses outrank people-search
# canonical names, which outrank the investigator's seed name.
LEGAL_NAME_SOURCES = ("mycase", "marriage_license")


def set_legal_name(node: Any, name: str, source: str) -> Any:
    """Record a court-sourced legal name on an Individual node.

    Legal name and preferred name are distinct facts: the legal
    name comes from court/marriage records (source of truth),
    the preferred name is what the person goes by. A legal name
    that differs from the display name joins the aliases (people
    legitimately carry several names — they union, never
    conflict). An existing legal name from an authoritative
    source is kept when the new one merely restates it; a
    genuinely different court name replaces it and the old one
    moves to aliases.

    Args:
        node: Individual node object.
        name: Legal name as recorded by the source.
        source: "mycase" or "marriage_license".

    Returns:
        The node, for chaining.
    """
    legal = re.sub(r"\s+", " ", str(name or "")).strip()
    if not legal or source not in LEGAL_NAME_SOURCES:
        return node
    existing = str(_get_prop(node, "legal_name") or "").strip()
    aliases_raw = _get_prop(node, "aliases") or []
    aliases = (
        [str(a) for a in aliases_raw if a]
        if isinstance(aliases_raw, (list, tuple))
        else []
    )
    display = str(getattr(node, "full_name", "") or "").strip()
    for candidate in (existing, legal):
        if candidate and candidate.lower() != display.lower() and candidate not in aliases:
            aliases.append(candidate)
    set_node_prop(node, "legal_name", legal)
    set_node_prop(node, "legal_name_source", source)
    if aliases:
        set_node_prop(node, "aliases", aliases)
    return node


def set_preferred_name(node: Any, name: str) -> Any:
    """Record the name a person goes by (investigator-stated).

    Args:
        node: Individual node object.
        name: Preferred name as stated (e.g. the seed name).

    Returns:
        The node, for chaining.
    """
    preferred = re.sub(r"\s+", " ", str(name or "")).strip()
    if preferred:
        set_node_prop(node, "preferred_name", preferred)
    return node


def mark_subject(node: Any) -> Any:
    """Mark an Individual as the primary investigation subject.

    Sets investigation_role=primary_subject and
    enrichment_allowed=True. Called for the person an Individual
    enricher was explicitly run on.
    """
    try:
        _set_prop(node, "investigation_role", ROLE_PRIMARY_SUBJECT)
        _set_prop(node, "enrichment_allowed", True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mark_subject failed: %s", exc)
    return node


def mark_family(node: Any) -> Any:
    """Mark an Individual as a family member (unrestricted relative).

    Sets investigation_role=family_member and
    enrichment_allowed=True: relatives may be enriched like a primary
    subject (Mat, 2026-12-01). Never downgrades a node already
    marked primary_subject. Family status wins over an earlier
    associate marking when a person appears in both categories.
    """
    try:
        if _get_prop(node, "investigation_role") == ROLE_PRIMARY_SUBJECT:
            return node
        _set_prop(node, "investigation_role", ROLE_FAMILY_MEMBER)
        _set_prop(node, "enrichment_allowed", True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mark_family failed: %s", exc)
    return node


def mark_related(node: Any, role: str = ROLE_RELATED_PERSON) -> Any:
    """Mark an Individual as a restricted related person.

    Sets investigation_role and enrichment_allowed=False so the
    framework gate, chat tools, and host API refuse to enrich this
    person until an investigator designates them primary_subject or
    family_member. Used for associates, co-owners, witnesses, and
    reverse-lookup discoveries. Never downgrades a node already
    marked primary_subject or family_member.
    """
    try:
        if _get_prop(node, "investigation_role") in (
            ROLE_PRIMARY_SUBJECT,
            ROLE_FAMILY_MEMBER,
        ):
            return node
        _set_prop(node, "investigation_role", role)
        _set_prop(node, "enrichment_allowed", False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mark_related failed: %s", exc)
    return node


def enrichment_blocked(node_or_props: Any) -> bool:
    """True unless the entity is an authorized subject or relative.

    Fail-closed: an Individual must carry investigation_role
    "primary_subject" or "family_member" and enrichment_allowed=true
    (bool True, "true", or 1) before enrichment may act on it.
    Associates stay restricted.
    """
    from flowsint_enrichers.osint_policy import is_enrichment_allowed

    return not is_enrichment_allowed(node_or_props)


def host_api_post(
    path: str,
    payload: Dict[str, Any],
    timeout: int = 300,
) -> Tuple[int, Dict[str, Any]]:
    """POST to the host API with its bearer token; returns (status, data).

    Delegates to host_api_client.post, which reads TPS_HOST_API_TOKEN
    and refuses to send unauthenticated requests. ``path`` is the
    endpoint path (e.g. "/trigger-tps"); the base URL comes from
    HOST_API_BASE_URL (default http://host.docker.internal:8000).
    """
    from flowsint_enrichers.host_api_client import post as _post

    base = os.environ.get(
        "HOST_API_BASE_URL", "http://host.docker.internal:8000"
    ).rstrip("/")
    try:
        response = _post(f"{base}{path}", json=payload, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - caller logs and continues
        return 0, {"error": f"host API request failed: {exc}"}
    try:
        data = response.json()
        if not isinstance(data, dict):
            data = {"result": data}
    except ValueError:
        data = {"error": response.text[:500]}
    return response.status_code, data


class RelationshipTracker:
    """Separates node deduplication from relationship deduplication.

    The old per-batch ``processed_phones`` style sets skipped BOTH
    the node and the relationship when a second person shared an
    identifier, silently dropping valid HAS_PHONE / LIVES_AT /
    RELATED_TO edges. This tracker dedupes nodes by key and
    relationships by (source_key, target_key, rel_type), so shared
    identifiers keep every person's relationship.
    """

    def __init__(self) -> None:
        self._nodes: Set[str] = set()
        self._relationships: Set[Tuple[str, str, str]] = set()

    def node_seen(self, node_key: str) -> bool:
        """True when this node key was already created in this run."""
        return node_key in self._nodes

    def mark_node(self, node_key: str) -> None:
        """Record that a node key has been created in this run."""
        self._nodes.add(node_key)

    def should_create_relationship(
        self, source_key: str, target_key: str, rel_type: str
    ) -> bool:
        """True the first time a (source, target, type) triple is seen."""
        triple = (source_key, target_key, rel_type)
        if triple in self._relationships:
            return False
        self._relationships.add(triple)
        return True


def person_key(name: str, age: Any = None) -> str:
    """Stable dedup key for a person mention (normalized name + age)."""
    norm = re.sub(r"\s+", " ", (name or "").strip().lower())
    return f"person:{norm}:{age if age is not None else ''}"


_TPS_PERSON_URL_RE = re.compile(
    r"^(?:https?://(?:www\.)?truepeoplesearch\.com)?(/find/person/[A-Za-z0-9_-]+)(?:[/?#].*)?$",
    re.IGNORECASE,
)


def normalize_tps_url(value: Any) -> Optional[str]:
    """Normalize a TruePeopleSearch ``/find/person/...`` URL, or return None."""
    if not value or not isinstance(value, str):
        return None
    m = _TPS_PERSON_URL_RE.match(value.strip())
    if not m:
        return None
    return f"https://www.truepeoplesearch.com{m.group(1)}"


def extract_tps_url(individual: Any) -> Optional[str]:
    """Extract a preserved TruePeopleSearch person profile URL from an Individual."""
    candidates: List[Any] = [
        _get_prop(individual, "tps_url"),
    ]
    source_urls = _get_prop(individual, "source_urls")
    if isinstance(source_urls, dict):
        candidates.append(source_urls.get("truepeoplesearch"))
        candidates.append(source_urls.get("tps"))
    candidates.append(_get_prop(individual, "source_url"))
    social_profiles = _get_prop(individual, "social_media_profiles")
    if isinstance(social_profiles, list):
        candidates.extend(social_profiles)
    for cand in candidates:
        normalized = normalize_tps_url(cand)
        if normalized:
            return normalized
    return None


def tps_person_to_individual(person: Dict[str, Any]) -> Any:
    """Build an Individual from a TPS person dict (name, birth, age, aliases).

    Shared by the reverse-lookup enrichers (phone/email/address), which
    each carried a copy of this logic.
    """
    from flowsint_types import Individual

    name = (
        person.get("canonical_name")
        or person.get("name")
        or person.get("full_name")
        or ""
    )
    ind = Individual.from_string(name) if name else Individual(full_name=name)
    born = person.get("born")
    yyyy_mm = born_to_yyyy_mm(born) if born else None
    if yyyy_mm:
        ind.birth_date = yyyy_mm
    if person.get("age"):
        try:
            ind.age = int(person["age"])
        except (TypeError, ValueError):
            pass
    elif yyyy_mm:
        computed = age_from_yyyy_mm(yyyy_mm)
        if computed is not None:
            ind.age = computed
    aliases = person.get("aliases") or []
    if aliases:
        ind.aliases = list(aliases)
    tps_url = normalize_tps_url(person.get("detail_url") or person.get("url"))
    if tps_url:
        _set_prop(ind, "tps_url", tps_url)
        _set_prop(ind, "source_url", tps_url)
    return ind


def _tps_address_to_location(addr: Dict[str, Any]) -> Any:
    """Convert a TPS address dict to a Location."""
    from flowsint_types import Location

    return Location(
        address=addr.get("street", ""),
        city=addr.get("city", ""),
        state=addr.get("state", ""),
        zip=addr.get("zip", ""),
        country="US",
    )


def fan_out_tps_person(
    enricher: Any,
    individual: Any,
    tps_data: Dict[str, Any],
    tracker: RelationshipTracker,
    source: str = "truepeoplesearch",
    fan_out_level: str = "full",
    subject_authorized: bool = False,
) -> None:
    """Create identifier/relative nodes + relationships for one TPS person.

    Replaces the per-enricher ``processed_*`` set pattern, which
    deduped nodes AND relationships together: when two people shared
    a phone/email/address/relative, the second person's relationship
    was silently dropped. Here nodes dedupe by key and relationships
    dedupe by (source, target, type) via ``tracker``, so shared
    identifiers keep every edge. Every created node and edge carries
    provenance (collected_at, source, classification), and edges
    carry the temporal data the source reported: HAS_PHONE gets
    ``last_reported`` (when the number was last reported for this
    person), LIVED_AT gets ``valid_from``/``valid_until`` from the
    reported residence period, LIVES_AT gets ``is_current``. Those
    dates drive temporal-relevance analysis (see
    temporal_relevance.py): a shared phone only implies a possible
    connection when the two holdings overlap in time.

    Fan-out discipline: ``fan_out_level="full"`` imports relatives
    and associates; ``"discovery"`` imports identifiers and
    addresses only (reverse-lookup discoveries). Relatives are
    marked family_member (enrichment-authorized) only when
    ``subject_authorized`` is true -- the fan-out subject is a
    designated subject or family member. The relatives of a
    discovered, restricted person stay restricted: being related to
    a phone holder does not make someone family of the subject.

    Args:
        enricher: The running enricher (create_node/create_relationship).
        individual: The subject Individual the fan-out belongs to.
        tps_data: The TPS person dict from the host API.
        tracker: Run-scoped RelationshipTracker (one per postprocess).
        source: Provenance source identifier.
        fan_out_level: "full" or "discovery".
        subject_authorized: True when the fan-out subject is an
            authorized investigation subject/relative.
    """
    from flowsint_types import Email, Individual, Phone

    src_key = person_key(
        getattr(individual, "full_name", "") or "",
        getattr(individual, "age", None),
    )
    prov = provenance(source)
    full_phones: List[str] = []
    full_emails: List[str] = []

    for phone_info in tps_data.get("phones", []):
        num = phone_info.get("number")
        if not num:
            continue
        full_phones.append(str(num))
        key = f"phone:{num}"
        phone_obj = Phone(number=num)
        if not tracker.node_seen(key):
            tracker.mark_node(key)
            enricher.create_node(stamp(phone_obj, source=source))
        if tracker.should_create_relationship(src_key, key, "HAS_PHONE"):
            phone_props = provenance(source)
            last_reported = phone_info.get("last_reported")
            if last_reported:
                normalized = _tr.format_month_index(
                    _tr.parse_month(last_reported)
                )
                phone_props["last_reported"] = normalized or str(last_reported)
            if phone_info.get("possible_primary"):
                phone_props["possible_primary"] = True
            enricher.create_relationship(
                individual, phone_obj, "HAS_PHONE", properties=phone_props
            )
        if not individual.phone_numbers:
            individual.phone_numbers = []
        if phone_obj not in individual.phone_numbers:
            individual.phone_numbers.append(phone_obj)

    for em in tps_data.get("emails", []):
        if not em:
            continue
        full_emails.append(str(em))
        key = f"email:{em.strip().lower()}"
        email_obj = Email(email=em)
        if not tracker.node_seen(key):
            tracker.mark_node(key)
            enricher.create_node(stamp(email_obj, source=source))
        if tracker.should_create_relationship(src_key, key, "HAS_EMAIL"):
            enricher.create_relationship(
                individual, email_obj, "HAS_EMAIL", properties=prov
            )
        if not individual.email_addresses:
            individual.email_addresses = []
        if email_obj not in individual.email_addresses:
            individual.email_addresses.append(email_obj)

    curr_addr = tps_data.get("current_address")
    if curr_addr:
        loc = _tps_address_to_location(curr_addr)
        key = f"address:{loc.address}_{loc.city}_{loc.zip}".lower()
        if not tracker.node_seen(key):
            tracker.mark_node(key)
            enricher.create_node(stamp(loc, source=source))
        if tracker.should_create_relationship(src_key, key, "LIVES_AT"):
            lives_props = provenance(source)
            lives_props["is_current"] = True
            curr_period = _tr.period_from_reported(
                curr_addr.get("reported_period")
            )
            valid_from = _tr.format_month_index(curr_period.start)
            if valid_from:
                lives_props["valid_from"] = valid_from
            enricher.create_relationship(
                individual, loc, "LIVES_AT", properties=lives_props
            )
        individual.current_address = loc

    for prev_addr in tps_data.get("previous_addresses", []):
        loc = _tps_address_to_location(prev_addr)
        key = f"address:{loc.address}_{loc.city}_{loc.zip}".lower()
        if not tracker.node_seen(key):
            tracker.mark_node(key)
            enricher.create_node(stamp(loc, source=source))
        if tracker.should_create_relationship(src_key, key, "LIVED_AT"):
            lived_props = provenance(source)
            period = _tr.period_from_reported(
                prev_addr.get("reported_period")
            )
            valid_from = _tr.format_month_index(period.start)
            valid_until = _tr.format_month_index(period.end)
            if valid_from:
                lived_props["valid_from"] = valid_from
            if valid_until:
                lived_props["valid_until"] = valid_until
            reported = prev_addr.get("reported_period")
            raw = (
                reported.get("raw")
                if isinstance(reported, dict)
                else reported
            )
            if raw:
                lived_props["reported_period_raw"] = str(raw)
            enricher.create_relationship(
                individual, loc, "LIVED_AT", properties=lived_props
            )
        if not individual.previous_addresses:
            individual.previous_addresses = []
        if loc not in individual.previous_addresses:
            individual.previous_addresses.append(loc)

    people_categories = (
        []
        if fan_out_level == "discovery"
        else [
            ("possible_relatives", "RELATED_TO", True),
            ("possible_associates", "ASSOCIATED_WITH", False),
        ]
    )
    for category, rel_type, is_family in people_categories:
        for person_dict in tps_data.get(category, []):
            rel_name = person_dict.get("name")
            if not rel_name:
                continue
            rel_age = person_dict.get("age")
            key = person_key(rel_name, rel_age)
            rel_individual = Individual.from_string(rel_name)
            if rel_age:
                rel_individual.age = rel_age
            rel_tps_url = normalize_tps_url(
                person_dict.get("detail_url") or person_dict.get("url")
            )
            if rel_tps_url:
                _set_prop(rel_individual, "tps_url", rel_tps_url)
                _set_prop(rel_individual, "source_url", rel_tps_url)
            if is_family and subject_authorized:
                mark_family(rel_individual)
            elif is_family:
                # Family of a restricted discovery stays restricted:
                # related to a holder is not family of the subject.
                mark_related(rel_individual, ROLE_RELATED_PERSON)
            else:
                mark_related(rel_individual, ROLE_ASSOCIATE)
            if not tracker.node_seen(key):
                tracker.mark_node(key)
                enricher.create_node(stamp(rel_individual, source=source))
            if tracker.should_create_relationship(src_key, key, rel_type):
                enricher.create_relationship(
                    individual, rel_individual, rel_type, properties=prov
                )

    # Full values from this source complete any stored masks they
    # satisfy (e.g. a That's Them prefix completed by a TPS number).
    if full_phones or full_emails:
        reconcile_partials(individual, full_phones, full_emails, source)

    # Plain-string identifier props: Phone/Email objects do not
    # survive graph serialization as node props (they live as nodes
    # + edges), so entity resolution and partial verification read
    # these string lists from the Individual itself.
    try:
        existing_phones = _identifier_strings(
            _get_prop(individual, "phones"), "number"
        )
        merged_phones = sorted(set(existing_phones) | set(full_phones))
        if merged_phones:
            _set_prop(individual, "phones", merged_phones)
        existing_emails = _identifier_strings(
            _get_prop(individual, "emails"), "email"
        )
        merged_emails = sorted(
            set(e.lower() for e in existing_emails)
            | set(e.lower() for e in full_emails)
        )
        if merged_emails:
            _set_prop(individual, "emails", merged_emails)
    except Exception as exc:  # noqa: BLE001 - log, never hide a write failure
        logger.warning("identifier string props failed: %s", exc)

    primary_tps_url = normalize_tps_url(
        tps_data.get("detail_url") or tps_data.get("url")
    )
    if primary_tps_url:
        _set_prop(individual, "tps_url", primary_tps_url)
        if not _get_prop(individual, "source_url"):
            _set_prop(individual, "source_url", primary_tps_url)

    # The subject node was created before this fan-out ran; persist
    # the props mutated above (phones/emails strings, reconciled
    # partials, current/previous addresses) with a second upsert.
    enricher.create_node(stamp(individual, source=source))


# ---------------------------------------------------------------------------
# Reverse-lookup owner resolution + same-person checks
#
# A reverse lookup (phone/email -> person) can return someone other
# than the person the graph already ties to that identifier: numbers
# and addresses are reassigned. Before fanning out a reverse-lookup
# result, resolve who the graph says owns the identifier and verify
# whether the result is that same person. A different holder gets
# holder discipline (node + annotated edge, temporal verdict), not a
# full record import. See temporal_relevance.py.
# ---------------------------------------------------------------------------


def _digits10(value: Any) -> str:
    """Last-10-digits form of a phone value."""
    return re.sub(r"\D", "", str(value or ""))[-10:]


def place_key(city: Any, state: Any) -> str:
    """Readable place key for temporal comparisons, e.g. "Terre Haute, IN"."""
    city_text = str(city or "").strip()
    state_text = str(state or "").strip().upper()
    if not city_text and not state_text:
        return ""
    if city_text and state_text:
        return f"{city_text.title()}, {state_text}"
    return city_text.title() or state_text


def _birth_year_from_props(props: Dict[str, Any]) -> Optional[int]:
    """Birth year from Individual props (birth_date YYYY[-MM[-DD]])."""
    raw = str(props.get("birth_date") or "")
    m = re.match(r"^(\d{4})", raw)
    return int(m.group(1)) if m else None


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def graph_identifier_owners(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    edge_label: str,
    identifier_match: Any,
) -> List[Dict[str, Any]]:
    """Graph Individuals linked to an identifier node, as fact dicts.

    Args:
        nodes: Normalized graph nodes (report_builder.normalize_graph).
        edges: Normalized graph edges.
        edge_label: "HAS_PHONE" or "HAS_EMAIL".
        identifier_match: Callable(identifier node dict) -> bool.

    Returns:
        One fact dict per owner Individual: node_id, name, aliases,
        birth_year, age, role, authorized, cities (place keys),
        streets, phones (digits set), emails (lowercase set),
        relatives (lowercase names), residence_periods
        [(place_key, Period)], identifier_last_reported.
    """
    by_id = {n["id"]: n for n in nodes}
    owner_ids: List[str] = []
    identifier_edge_props: Dict[str, Dict[str, Any]] = {}
    for edge in edges:
        if edge.get("label") != edge_label:
            continue
        target = by_id.get(edge.get("target"))
        if target is None or not identifier_match(target):
            continue
        source_id = edge.get("source")
        if source_id in by_id and source_id not in owner_ids:
            owner_ids.append(source_id)
            identifier_edge_props[source_id] = (
                edge.get("properties") or edge.get("props") or {}
            )
    owners: List[Dict[str, Any]] = []
    for owner_id in owner_ids:
        node = by_id[owner_id]
        props = node.get("props") or {}
        facts: Dict[str, Any] = {
            "node_id": owner_id,
            "name": str(
                props.get("full_name")
                or props.get("nodeLabel")
                or node.get("label")
                or ""
            ),
            "aliases": [str(a) for a in props.get("aliases") or []],
            "birth_year": _birth_year_from_props(props),
            "age": _int_or_none(props.get("age")),
            "role": str(props.get("investigation_role") or ""),
            "authorized": not enrichment_blocked(props),
            "cities": set(),
            "streets": set(),
            "phones": set(),
            "emails": set(),
            "relatives": set(),
            "residence_periods": [],
            "identifier_last_reported": identifier_edge_props.get(
                owner_id, {}
            ).get("last_reported"),
        }
        for raw in props.get("phones") or []:
            digits = _digits10(raw)
            if digits:
                facts["phones"].add(digits)
        for raw in props.get("emails") or []:
            text = str(raw).strip().lower()
            if text:
                facts["emails"].add(text)
        for edge in edges:
            if edge.get("source") != owner_id and edge.get("target") != owner_id:
                continue
            other_id = (
                edge.get("target")
                if edge.get("source") == owner_id
                else edge.get("source")
            )
            other = by_id.get(other_id)
            if other is None:
                continue
            other_props = other.get("props") or {}
            other_type = str(other.get("type") or "").lower()
            label = str(edge.get("label") or "")
            edge_props = edge.get("properties") or edge.get("props") or {}
            if "phone" in other_type:
                digits = _digits10(
                    other_props.get("number")
                    or other_props.get("nodeLabel")
                    or other.get("label")
                )
                if digits:
                    facts["phones"].add(digits)
            elif "email" in other_type:
                text = str(
                    other_props.get("email")
                    or other_props.get("nodeLabel")
                    or other.get("label")
                    or ""
                ).strip().lower()
                if text:
                    facts["emails"].add(text)
            elif "location" in other_type:
                key = place_key(
                    other_props.get("city"), other_props.get("state")
                )
                street = str(other_props.get("address") or "").strip().lower()
                if key:
                    facts["cities"].add(key)
                if street:
                    facts["streets"].add(street)
                if label in ("LIVES_AT", "LIVED_AT") and key:
                    facts["residence_periods"].append(
                        (
                            key,
                            _tr.Period(
                                start=_tr.parse_month(
                                    edge_props.get("valid_from")
                                ),
                                end=_tr.parse_month(
                                    edge_props.get("valid_until")
                                ),
                                current=bool(
                                    edge_props.get("is_current")
                                    or label == "LIVES_AT"
                                ),
                            ),
                        )
                    )
            elif "individual" in other_type and label in (
                "RELATED_TO",
                "ASSOCIATED_WITH",
            ):
                name = str(
                    other_props.get("full_name")
                    or other_props.get("nodeLabel")
                    or other.get("label")
                    or ""
                ).strip().lower()
                if name:
                    facts["relatives"].add(name)
        owners.append(facts)
    return owners


def merge_owner_facts(owners: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Union owner facts across duplicate nodes of one person.

    A subject often exists as several graph nodes (Kenny Ingram /
    Kenneth R Ingram) before merges run. Holder analysis must see
    the union of their temporal data, or the verdict depends on
    which duplicate the lookup happened to pick.
    """
    if not owners:
        return {}
    merged = dict(owners[0])
    for key in ("cities", "streets", "phones", "emails", "relatives"):
        union: Set[Any] = set()
        for owner in owners:
            union |= set(owner.get(key) or set())
        merged[key] = union
    periods: List[Tuple[str, Any]] = []
    for owner in owners:
        periods.extend(owner.get("residence_periods") or [])
    merged["residence_periods"] = periods
    aliases: List[str] = []
    for owner in owners:
        for name in [owner.get("name")] + list(owner.get("aliases") or []):
            if name and name not in aliases:
                aliases.append(str(name))
    merged["aliases"] = aliases
    latest: Optional[int] = None
    latest_raw: Optional[str] = None
    for owner in owners:
        idx = _tr.parse_month(owner.get("identifier_last_reported"))
        if idx is not None and (latest is None or idx > latest):
            latest = idx
            latest_raw = owner.get("identifier_last_reported")
    merged["identifier_last_reported"] = latest_raw
    merged["authorized"] = any(o.get("authorized") for o in owners)
    return merged


def tps_candidate_facts(person: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a TPS person detail dict into comparison facts.

    Mirrors the graph-owner fact shape so same_person() can compare
    the two sides symmetrically. Phone facts keep each number's
    last_reported date for tenure analysis.
    """
    name = (
        person.get("canonical_name")
        or person.get("name")
        or person.get("full_name")
        or ""
    )
    born_yyyy_mm = born_to_yyyy_mm(person.get("born")) if person.get("born") else None
    birth_year = int(born_yyyy_mm[:4]) if born_yyyy_mm else None
    facts: Dict[str, Any] = {
        "name": str(name),
        "aliases": [str(a) for a in person.get("aliases") or []],
        "birth_year": birth_year,
        "age": _int_or_none(person.get("age")),
        "cities": set(),
        "streets": set(),
        "phones": {},
        "emails": set(),
        "relatives": set(),
        "residence_periods": [],
    }
    curr = person.get("current_address") or {}
    if curr:
        key = place_key(curr.get("city"), curr.get("state"))
        if key:
            facts["cities"].add(key)
            curr_period = _tr.period_from_reported(curr.get("reported_period"))
            facts["residence_periods"].append(
                (key, _tr.Period(start=curr_period.start, current=True))
            )
        street = str(curr.get("street") or "").strip().lower()
        if street:
            facts["streets"].add(street)
    for prev in person.get("previous_addresses") or []:
        key = place_key(prev.get("city"), prev.get("state"))
        if key:
            facts["cities"].add(key)
            facts["residence_periods"].append(
                (key, _tr.period_from_reported(prev.get("reported_period")))
            )
        street = str(prev.get("street") or "").strip().lower()
        if street:
            facts["streets"].add(street)
    for phone_info in person.get("phones") or []:
        digits = _digits10(phone_info.get("number"))
        if digits:
            facts["phones"][digits] = phone_info.get("last_reported")
    for email in person.get("emails") or []:
        text = str(email).strip().lower()
        if text:
            facts["emails"].add(text)
    for category in ("possible_relatives", "possible_associates"):
        for entry in person.get(category) or []:
            rel_name = str(entry.get("name") or "").strip().lower()
            if rel_name:
                facts["relatives"].add(rel_name)
    return facts


def _name_tokens(name: str) -> List[str]:
    """Lowercase alphanumeric name tokens."""
    return re.findall(r"[a-z]+", (name or "").lower())


def _first_last(name: str) -> Tuple[str, str]:
    """(first, last) tokens of a name, empty strings when absent."""
    tokens = _name_tokens(name)
    if not tokens:
        return "", ""
    if len(tokens) == 1:
        return tokens[0], ""
    return tokens[0], tokens[-1]


def _name_agreement(owner_names: List[str], candidate_names: List[str]) -> str:
    """Name agreement kind: exact | first_last | nickname | none."""
    best = "none"
    for owner_name in owner_names:
        o_first, o_last = _first_last(owner_name)
        if not o_first:
            continue
        for cand_name in candidate_names:
            c_first, c_last = _first_last(cand_name)
            if not c_first:
                continue
            if " ".join(_name_tokens(owner_name)) == " ".join(
                _name_tokens(cand_name)
            ):
                return "exact"
            if o_last and o_last == c_last:
                if o_first == c_first:
                    best = "first_last"
                elif (
                    NICKNAME_TO_FORMAL.get(o_first) == c_first
                    or NICKNAME_TO_FORMAL.get(c_first) == o_first
                ):
                    if best == "none":
                        best = "nickname"
    return best


def same_person(
    owner: Dict[str, Any],
    candidate: Dict[str, Any],
    exclude_phone_digits: Optional[str] = None,
) -> Tuple[bool, List[str]]:
    """Whether a reverse-lookup candidate is the graph owner.

    Mirrors the person-verification gate: name agreement is
    required, a corroborating fact must agree, and birth/age
    conflicts hard-reject. The identifier that triggered the lookup
    never corroborates (both sides hold it by construction).

    Returns:
        ``(verified, reasons)`` with human-readable audit lines.
    """
    reasons: List[str] = []
    owner_names = [owner.get("name") or ""] + list(owner.get("aliases") or [])
    cand_names = [candidate.get("name") or ""] + list(
        candidate.get("aliases") or []
    )
    agreement = _name_agreement(owner_names, cand_names)
    if agreement == "none":
        return False, [
            f"candidate {candidate.get('name')!r} does not name-match "
            f"owner {owner.get('name')!r}"
        ]
    reasons.append(f"name agreement: {agreement}")
    o_birth, c_birth = owner.get("birth_year"), candidate.get("birth_year")
    if o_birth is not None and c_birth is not None:
        if abs(o_birth - c_birth) > 2:
            return False, reasons + [
                f"birth year conflict: owner {o_birth}, candidate {c_birth}"
            ]
    o_age, c_age = owner.get("age"), candidate.get("age")
    if o_age is not None and c_age is not None and abs(o_age - c_age) > 3:
        return False, reasons + [
            f"age conflict: owner {o_age}, candidate {c_age}"
        ]
    corroborators: List[str] = []
    if o_birth is not None and c_birth is not None and o_birth == c_birth:
        corroborators.append("birth_year")
    if o_age is not None and c_age is not None and abs(o_age - c_age) <= 2:
        corroborators.append("age")
    if set(owner.get("cities") or set()) & set(candidate.get("cities") or set()):
        corroborators.append("city")
    if set(owner.get("streets") or set()) & set(candidate.get("streets") or set()):
        corroborators.append("street")
    if set(owner.get("emails") or set()) & set(candidate.get("emails") or set()):
        corroborators.append("email")
    owner_phones = set(owner.get("phones") or set())
    cand_phones = set((candidate.get("phones") or {}).keys())
    shared_phones = owner_phones & cand_phones
    if exclude_phone_digits:
        shared_phones.discard(exclude_phone_digits)
    if shared_phones:
        corroborators.append("other_phone")
    if set(owner.get("relatives") or set()) & set(
        candidate.get("relatives") or set()
    ):
        corroborators.append("relative_overlap")
    if not corroborators:
        return False, reasons + ["no corroborating fact agrees"]
    reasons.append("corroborators: " + ", ".join(corroborators))
    return True, reasons


def formal_first_name(first: str) -> Optional[str]:
    """Return the formal first name for a nickname, or None."""
    if not first:
        return None
    formal = NICKNAME_TO_FORMAL.get(first.strip().lower())
    if formal and formal.lower() != first.strip().lower():
        return formal
    return None


def born_to_yyyy_mm(born: Optional[str]) -> Optional[str]:
    """Convert a TPS 'born' value ("Month YYYY") to "YYYY-MM"."""
    if not born:
        return None
    months = {
        "january": "01", "february": "02", "march": "03", "april": "04",
        "may": "05", "june": "06", "july": "07", "august": "08",
        "september": "09", "october": "10", "november": "11", "december": "12",
        "jan": "01", "feb": "02", "mar": "03", "apr": "04",
        "jun": "06", "jul": "07", "aug": "08", "sep": "09",
        "oct": "10", "nov": "11", "dec": "12",
    }
    m = re.match(r"^\s*([A-Za-z]+)\s+(\d{4})\s*$", born.strip())
    if not m:
        return None
    month = months.get(m.group(1).lower())
    if not month:
        return None
    return f"{m.group(2)}-{month}"


def age_from_yyyy_mm(yyyy_mm: Optional[str]) -> Optional[int]:
    """Compute current age from a "YYYY-MM" birth month/year."""
    if not yyyy_mm:
        return None
    m = re.match(r"^(\d{4})-(\d{2})$", yyyy_mm)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    now = datetime.now(timezone.utc)
    age = now.year - year
    if (now.month, now.day) < (month, 1):
        age -= 1
    return age


def names_match(name_a: str, name_b: str) -> bool:
    """Case-insensitive name comparison, ignoring extra whitespace."""
    if not name_a or not name_b:
        return False
    norm = lambda s: re.sub(r"\s+", " ", s.strip().lower())  # noqa: E731
    return norm(name_a) == norm(name_b)


def extract_street_address(address: str) -> str:
    """Extract ONLY the street address from a full address string.

    Beacon address search must send just the street (e.g. "1911 Spang
    Ave"), never the city/state/zip.
    """
    if not address:
        return ""
    addr = address.strip()
    if "," in addr:
        return addr.split(",", 1)[0].strip()
    m = re.match(
        r"^(.*?)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?$",
        addr,
    )
    if m:
        return m.group(1).strip()
    return addr


def fan_out_family(
    enricher: Any,
    anchor: Any,
    people: List[Dict[str, Any]],
    source: str,
    tracker: RelationshipTracker,
) -> Dict[str, Any]:
    """Create family-member nodes + RELATED_TO edges from an anchor.

    Relatives are unrestricted (Mat, 2026-12-01): every person here is
    marked family_member. Stated relationships carry classification
    observed; inferred ones carry inferred + needs_review so the
    Review tab can surface them. Survivor cities become Location
    nodes with LIVES_AT edges.

    Args:
        enricher: The running enricher (create_node/create_relationship).
        anchor: The Individual the relationships are stated against
            (the POI, or a deceased relative).
        people: Dicts with name, relationship (to anchor), basis
            ("stated"|"inferred"), and optional city, state,
            birth_year, death_year, photo_url, maiden_name,
            cited_text, memorial_id, url.
        source: Provenance source identifier.
        tracker: Run-scoped RelationshipTracker.

    Returns:
        Mapping of person name -> created Individual (for chaining).
    """
    from flowsint_types import Individual, Location

    created: Dict[str, Any] = {}
    anchor_key = person_key(
        getattr(anchor, "full_name", "") or "", getattr(anchor, "age", None)
    )
    for person in people:
        name = (person.get("name") or "").strip()
        if not name:
            continue
        if names_match(name, getattr(anchor, "full_name", "") or ""):
            continue
        birth_year = person.get("birth_year")
        age = None
        if birth_year:
            try:
                age = max(0, datetime.now(timezone.utc).year - int(birth_year))
            except (TypeError, ValueError):
                age = None
        key = person_key(name, age)
        ind = Individual.from_string(name)
        if age is not None:
            ind.age = age
        if birth_year:
            ind.birth_date = str(birth_year)
        if person.get("death_year"):
            ind.death_date = str(person["death_year"])
            ind.is_deceased = True
        if person.get("maiden_name"):
            ind.maiden_name = person["maiden_name"]
        if person.get("photo_url"):
            _set_prop(ind, "photo_url", person["photo_url"])
        if person.get("memorial_id"):
            _set_prop(ind, "findagrave_memorial_id", str(person["memorial_id"]))
        if person.get("url"):
            _set_prop(ind, "source_url", person["url"])
        mark_family(ind)
        basis = person.get("basis") or "stated"
        classification = CLASS_OBSERVED if basis == "stated" else CLASS_INFERRED
        if not tracker.node_seen(key):
            tracker.mark_node(key)
            enricher.create_node(stamp(ind, source=source, classification=classification))
        created[name] = ind
        props = provenance(source)
        props["information_classification"] = classification
        props["relationship"] = person.get("relationship") or "relative"
        props["relationship_basis"] = basis
        if person.get("cited_text"):
            props["cited_text"] = str(person["cited_text"])[:300]
        if basis != "stated":
            props["needs_review"] = True
        if tracker.should_create_relationship(anchor_key, key, "RELATED_TO"):
            enricher.create_relationship(anchor, ind, "RELATED_TO", properties=props)
        city = person.get("city")
        if city:
            loc = Location(address=city, city=city, state=person.get("state") or "", zip="", country=person.get("country") or "US")
            loc_key = f"address:_{city}_{person.get('state') or ''}".lower()
            if not tracker.node_seen(loc_key):
                tracker.mark_node(loc_key)
                enricher.create_node(stamp(loc, source=source))
            if tracker.should_create_relationship(key, loc_key, "LIVES_AT"):
                enricher.create_relationship(
                    ind, loc, "LIVES_AT", properties=provenance(source)
                )
    return created


def fan_out_obituary(
    enricher: Any,
    parsed: Dict[str, Any],
    source: str,
    tracker: RelationshipTracker,
    poi: Any = None,
    poi_relationships: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Fan out a parsed obituary: deceased + survivors + inferred links.

    The deceased becomes a family-member Individual (is_deceased)
    unless the deceased is the POI node passed in. Survivors link to
    the deceased with their stated relationships; inferred grandchild
    parent links and POI-relative labels (sibling/child/nephew)
    become inferred RELATED_TO edges flagged needs_review.

    Args:
        enricher: The running enricher.
        parsed: Output of obituary_parser.parse_obituary.
        source: Provenance source identifier.
        tracker: Run-scoped RelationshipTracker.
        poi: The POI Individual node, when the obituary was run for one.
        poi_relationships: relate_to_poi output from the host, if any.

    Returns:
        {"deceased": Individual|None, "people": {name: Individual}}.
    """
    from flowsint_types import Individual

    deceased_info = parsed.get("deceased") or {}
    deceased_name = (deceased_info.get("name") or "").strip()
    deceased_node = None
    if deceased_name:
        if poi is not None and names_match(deceased_name, getattr(poi, "full_name", "") or ""):
            deceased_node = poi
        else:
            deceased_node = Individual.from_string(deceased_name)
            mark_family(deceased_node)
        deceased_node.is_deceased = True
        if deceased_info.get("death_date"):
            deceased_node.death_date = deceased_info["death_date"]
        if deceased_info.get("death_place"):
            deceased_node.death_place = location_from_place_text(
                deceased_info["death_place"]
            )
        if deceased_info.get("age"):
            deceased_node.age = int(deceased_info["age"])
        dkey = person_key(deceased_name, getattr(deceased_node, "age", None))
        if not tracker.node_seen(dkey):
            tracker.mark_node(dkey)
            enricher.create_node(stamp(deceased_node, source=source))
    people: Dict[str, Any] = {}
    if deceased_node is not None:
        survivors = []
        for person in parsed.get("survivors", []):
            entry = dict(person)
            entry["relationship"] = person.get("relationship_to_deceased")
            survivors.append(entry)
        people = fan_out_family(enricher, deceased_node, survivors, source, tracker)
        predeceased = []
        for person in parsed.get("predeceased", []):
            entry = dict(person)
            entry["relationship"] = person.get("relationship_to_deceased")
            entry["death_year"] = entry.get("death_year") or "unknown"
            predeceased.append(entry)
        for entry in predeceased:
            if entry.get("death_year") == "unknown":
                entry.pop("death_year", None)
            pre = fan_out_family(enricher, deceased_node, [entry], source, tracker)
            for nm, node in pre.items():
                node.is_deceased = True
                people[nm] = node
        # Inferred grandchild -> parent links.
        for link in parsed.get("inferred_links", []):
            child = people.get(link.get("from") or "")
            parent = people.get(link.get("to") or "")
            if child is None or parent is None:
                continue
            props = provenance(source)
            props["information_classification"] = CLASS_INFERRED
            props["relationship"] = "child"
            props["relationship_basis"] = "inferred"
            props["needs_review"] = True
            if link.get("cited_text"):
                props["cited_text"] = str(link["cited_text"])[:300]
            ckey = person_key(link["from"], getattr(child, "age", None))
            pkey = person_key(link["to"], getattr(parent, "age", None))
            if tracker.should_create_relationship(ckey, pkey, "RELATED_TO"):
                enricher.create_relationship(child, parent, "RELATED_TO", properties=props)
    # POI-relative edges (sibling/child/nephew labels from the host).
    if poi is not None and poi_relationships:
        poi_key = person_key(getattr(poi, "full_name", "") or "", getattr(poi, "age", None))
        for entry in poi_relationships:
            node = people.get(entry.get("name") or "")
            rel = entry.get("relationship_to_poi")
            if node is None or not rel or rel == "self":
                continue
            props = provenance(source)
            props["information_classification"] = (
                CLASS_OBSERVED if entry.get("poi_basis") == "stated" else CLASS_INFERRED
            )
            props["relationship"] = rel
            props["relationship_basis"] = entry.get("poi_basis") or "inferred"
            if entry.get("poi_basis") != "stated":
                props["needs_review"] = True
            if entry.get("cited_text"):
                props["cited_text"] = str(entry["cited_text"])[:300]
            nkey = person_key(entry["name"], getattr(node, "age", None))
            if tracker.should_create_relationship(poi_key, nkey, "RELATED_TO"):
                enricher.create_relationship(poi, node, "RELATED_TO", properties=props)
    return {"deceased": deceased_node, "people": people}
