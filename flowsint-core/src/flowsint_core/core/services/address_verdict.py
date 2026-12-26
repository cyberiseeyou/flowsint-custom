"""Deterministic current-address verdict service.

Adjudicates "what is this person's most current address, and how
well is that verified?" from recorded address evidence only — no
LLM. Evidence is grouped by normalized address and scored by
recency, independent-source count, and source quality tier.

Source tiers:
    1: Official/dated records — court (MyCase, JudyRecords),
        property/parcel (Beacon, assessor), registries, marriage
        licenses. These carry real reported dates.
    2: Other/unknown sources. Investigator-seeded values are
        listed for provenance but never count as an independent
        unit or as recency: a seed is what the investigator
        already believed (often explicitly historical), not
        corroboration that the person lives there now.
    3: People-search aggregators (TruePeopleSearch, FamilyTreeNow,
        FastPeopleSearch, ThatsThem, AnyWho, IDCrawl, Nuwber,
        ...). Aggregators recycle each other's data, so any
        number of them counts as ONE independent source unit —
        circular corroboration never verifies an address by
        itself.

Verdict categories: ``verified_current`` (>=2 independent source
units, >=1 source dated within 12 months, at least one non-
aggregator source, no newer conflicting address), ``conflict``
(two different addresses both recently dated), ``latest_reported``
(best dated evidence, but verification bar not met), ``stale``
(best evidence is old/superseded), ``unverified_lead`` (single
undated/aggregator claim), ``no_data``.

Court evidence (MyCase, JudyRecords, dockets) is residency
evidence ONLY when the case is identity-attributed to the
subject, the address is the subject party's own party address
(not another party's, counsel's, or the court's), and it is
dated by the filing/party-address date. Anything else —
wrong-person or unattributed cases, other-party addresses,
undated court claims (e.g. a subject-copy observation stamped
with the court enricher's source) — is context only and never
creates a tier-1 unit or lends recency. A dated historical
court party address counts as historical evidence at its
filing date, never as current. MyCase and JudyRecords read
the same court record: one independent unit together.

Parcel/assessor evidence is residency evidence ONLY when the
subject matches the record's owner/mailing/occupant name
(see ``owner_matches_subject``) or the graph asserts the
subject OWNS the location. This gate applies on EVERY gather
path — location edges, inline ``current_address`` /
``previous_addresses`` props, observations, and dossier
addresses — and empty/missing owner text fails closed: a
property record with no documented owner-name match is
context/contradiction for the subject, never a corroborating
unit, and never lends its date to aggregator claims. DLGF,
IGIO, Beacon, and parcel enrichers are one official
property-record unit, not independent units. Inline address
props are attributed only to sources recorded on the address
entry itself, never to every person-level source: the person
node's source list proves those enrichers touched the person,
not that each of them reported that address.

Nothing is deleted or overwritten: superseded ``is_current`` flags
are annotated as stale in the verdict output only.
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

# --- Source classification -------------------------------------------------

_TIER1_MARKERS: Tuple[str, ...] = (
    "mycase", "judyrecords", "judy records", "court", "docket",
    "beacon", "parcel", "assessor", "property record", "recorder",
    "voter", "registry", "marriage", "imll", "license lookup",
    "deed", "tax record", "government", "official",
)
# Every aggregator source name the enrichers actually write
# (audited 2026-12-19: familytreenow, truepeoplesearch,
# thatsthem, anywho, idcrawl, nuwber, fastpeoplesearch — plus
# their enricher-name forms, which contain these markers) must
# land here, or that aggregator counts as an independent
# non-aggregator unit and circular corroboration verifies.
_TIER3_MARKERS: Tuple[str, ...] = (
    "truepeoplesearch", "true people search", "tps",
    "familytreenow", "family tree now", "ftn",
    "fastpeoplesearch", "fast people search", "thatsthem",
    "thats them", "anywho", "idcrawl", "beenverified",
    "peoplefinders", "spokeo", "whitepages", "radaris",
    "nuwber", "relatedb", "searchpeople", "usphonebook",
    "oldphonebook", "cyberbackgroundchecks", "clustrmaps",
    "neighborwho", "peekyou", "intelius", "truthfinder",
    "instantcheckmate", "peoplelooker", "publicrecords",
    "checkpeople", "people-search", "people search",
    "aggregator",
)

# Investigator-seeded provenance. The seed states what the
# investigator supplied (frequently a historical address); it is
# never independent corroboration of current residence and its
# inherited edge dates are not recency evidence.
_SEED_MARKERS: Tuple[str, ...] = (
    "investigator_seed", "investigator seed", "investigator",
    "seed_anchor", "seed anchor",
)

_SUFFIX_MAP: Dict[str, str] = {
    "street": "st", "st.": "st", "avenue": "ave", "ave.": "ave",
    "road": "rd", "rd.": "rd", "drive": "dr", "dr.": "dr",
    "lane": "ln", "ln.": "ln", "court": "ct", "ct.": "ct",
    "boulevard": "blvd", "place": "pl", "circle": "cir",
    "highway": "hwy", "parkway": "pkwy", "trail": "trl",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northeast": "ne", "northwest": "nw", "southeast": "se",
    "southwest": "sw", "apartment": "apt", "suite": "ste",
    "unit": "apt",
}


# Deliverability/standardization sources (USPS validation, local
# USPS-style formatting, geocoders): they prove an address exists
# or how it is formatted, never that a person resides there, so
# they must never count as residency corroboration in a verdict.
_NON_RESIDENCY_MARKERS: Tuple[str, ...] = (
    "usps", "deliverability", "dpv", "zip+4 validation",
    "address standardization", "local_usps_style",
    "us_census_geocoder", "nominatim", "geocode",
)


def is_non_residency_source(source: str) -> bool:
    """Whether a source is deliverability/formatting, not residency.

    Args:
        source: Source/enricher name as recorded on the evidence.

    Returns:
        True for USPS deliverability validation, local address
        standardization, and geocoding sources. Such evidence is
        excluded from verdict scoring entirely.
    """
    name = (source or "").strip().lower()
    return any(marker in name for marker in _NON_RESIDENCY_MARKERS)


def is_seed_source(source: str) -> bool:
    """Whether a source is investigator-seeded provenance.

    Args:
        source: Source/enricher name as recorded on the evidence.

    Returns:
        True for investigator seed values. Seed evidence stays
        visible in the candidate's source list but is excluded
        from independence counting, best-tier, and recency: it
        cannot corroborate current residence.
    """
    name = (source or "").strip().lower()
    return any(marker in name for marker in _SEED_MARKERS)


# Property-record sources: parcel/assessor/Beacon/DLGF/IGIO.
# These prove who OWNS a parcel and where tax mail goes; they
# prove subject residency only on an owner-name match.
_PROPERTY_MARKERS: Tuple[str, ...] = (
    "parcel", "assessor", "beacon", "schneider", "dlgf", "igio",
    "property", "deed", "tax record", "recorder",
)


def is_property_source(source: str) -> bool:
    """Whether a source is a parcel/assessor property record."""
    name = (source or "").strip().lower()
    return any(marker in name for marker in _PROPERTY_MARKERS)


# Court-record sources: MyCase/JudyRecords/dockets. Their
# address claims are party addresses on a case, so residency
# credit requires case identity attribution + subject-party
# address + a filing date (see module docstring). Marriage
# licenses and registries are tier-1 but not court party
# records, so they stay outside this gate.
_COURT_MARKERS: Tuple[str, ...] = (
    "mycase", "judyrecords", "judy records", "court", "docket",
)


def is_court_source(source: str) -> bool:
    """Whether a source is a court/MyCase/JudyRecords record."""
    name = (source or "").strip().lower()
    return any(marker in name for marker in _COURT_MARKERS)


def _court_attribution(item: Dict[str, Any]) -> Dict[str, Any]:
    """Court attribution fields from an evidence item.

    Writers that actually read a subject party address off an
    identity-attributed case stamp ``case_identity_attributed``
    (bool), ``address_party`` (``"subject"`` for the subject's
    own party address; anything else is another party's),
    and ``case_number`` — flat on the evidence item or nested
    under ``court_attribution``. Absence fails closed.
    """
    nested = item.get("court_attribution")
    bag: Dict[str, Any] = dict(nested) if isinstance(nested, dict) else {}
    for key in (
        "case_identity_attributed", "identity_attributed",
        "court_identity_attributed", "address_party",
        "party_role", "address_party_role", "case_number",
    ):
        if item.get(key) is not None:
            bag[key] = item[key]
    identity = any(
        bag.get(key) in (True, "true", "True", 1)
        for key in (
            "case_identity_attributed", "identity_attributed",
            "court_identity_attributed",
        )
    )
    party = str(
        bag.get("address_party")
        or bag.get("address_party_role")
        or bag.get("party_role")
        or ""
    ).strip().lower()
    return {
        "identity_attributed": identity,
        "address_party": party,
        "case_number": str(bag.get("case_number") or ""),
    }


_COURT_ATTRIBUTION_KEYS: Tuple[str, ...] = (
    "case_identity_attributed", "identity_attributed",
    "court_identity_attributed", "address_party",
    "party_role", "address_party_role", "case_number",
    "court_attribution",
)


def _attribution_fields(bag: Any) -> Dict[str, Any]:
    """Court attribution fields present on one evidence bag."""
    if not isinstance(bag, dict):
        return {}
    return {
        key: bag[key]
        for key in _COURT_ATTRIBUTION_KEYS
        if bag.get(key) is not None
    }


_OWNER_TEXT_KEYS: Tuple[str, ...] = (
    "owner_name", "owner_name_raw", "occupant_name",
    "mailing_name", "taxpayer_name", "owner",
)


def _owner_text(bag: Any) -> str:
    """Owner/mailing/occupant name text from an evidence bag.

    Every gather path (location node/edge, inline address
    entry, observation payload, dossier entry, scored item)
    reads the owner name through this one key list, so no path
    can bypass the parcel-owner gate by storing the name under
    a variant key.
    """
    if not isinstance(bag, dict):
        return ""
    for key in _OWNER_TEXT_KEYS:
        value = bag.get(key)
        if value and str(value).strip():
            return str(value).strip()
    return ""


_NAME_SUFFIX_TOKENS = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})
_NAME_NOISE_TOKENS = frozenset({
    "trust", "trustee", "estate", "et", "al", "llc", "inc",
    "corp", "company", "revocable", "living", "family",
})


def _name_tokens(text: Any) -> List[str]:
    """Lowercase name tokens without suffix/entity noise."""
    tokens = re.findall(r"[a-z]+", str(text or "").lower())
    return [
        t for t in tokens
        if t not in _NAME_SUFFIX_TOKENS and t not in _NAME_NOISE_TOKENS
    ]


def _subject_name_forms(
    subject_names: Sequence[str],
) -> List[Dict[str, str]]:
    """(first, surname, middle_initial) forms for subject names.

    Each supplied name form (display, legal, alias, maiden/
    married variant) contributes one form: first token, last
    token, and the middle initial when a middle token exists.
    """
    forms: List[Dict[str, str]] = []
    seen = set()
    for name in subject_names or ():
        tokens = _name_tokens(name)
        if len(tokens) < 2:
            continue
        form = {
            "first": tokens[0],
            "surname": tokens[-1],
            "middle_initial": tokens[1][0] if len(tokens) > 2 else "",
        }
        key = (form["first"], form["surname"], form["middle_initial"])
        if key not in seen:
            seen.add(key)
            forms.append(form)
    return forms


def owner_matches_subject(
    owner_text: Any,
    subject_names: Sequence[str],
) -> bool:
    """Whether a parcel owner/mailing/occupant name is the subject.

    Documented match logic (fail-closed): the owner string is
    split into co-owner segments on ``&``/``and``/``;``/``/``.
    A segment matches a subject name form when it contains
    BOTH the subject surname and the subject first name (any
    order — roll form ``STEVENS NOAH L``, comma form
    ``STEVENS, NOAH L``, and plain ``Noah L Stevens`` all
    match), or the surname plus first initial plus matching
    middle initial. A later co-owner segment carrying only
    first + middle initial (``Conder Malcolm L Jr & Rhonda
    L``) matches when another segment carries the surname.
    Surname alone, first name alone, or initial alone never
    match: relatives share surnames and households share
    addresses, so anything weaker credits other people's
    parcels to the subject.

    Args:
        owner_text: Owner/mailing/occupant name from the record.
        subject_names: Subject name forms (display/legal/alias/
            variant full names).

    Returns:
        True only on a documented name match.
    """
    forms = _subject_name_forms(subject_names)
    if not forms or not str(owner_text or "").strip():
        return False
    segments = [
        _name_tokens(part)
        for part in re.split(
            r"&|;|/|\band\b", str(owner_text), flags=re.IGNORECASE
        )
    ]
    segments = [seg for seg in segments if seg]
    if not segments:
        return False
    for form in forms:
        first = form["first"]
        surname = form["surname"]
        middle = form["middle_initial"]
        for seg in segments:
            if surname in seg and first in seg:
                return True
            if (
                surname in seg
                and first[0] in seg
                and middle
                and middle in seg
                and first not in seg
            ):
                return True
            # Shared-surname co-owner: "Conder Malcolm L Jr &
            # Rhonda L" — second segment is first + middle
            # initial, surname rides the first segment.
            if (
                first in seg
                and middle
                and middle in seg
                and surname not in seg
                and any(surname in other for other in segments)
            ):
                return True
    return False


def _source_unit_key(source: str) -> str:
    """Independent-unit key for a non-aggregator source.

    DLGF, IGIO, Beacon, and the parcel enrichers all read the
    same county property record: one official unit per record,
    however many of those names appear on the evidence. Court
    sources (MyCase/JudyRecords) likewise collapse to one
    court-record unit.
    """
    if is_property_source(source):
        return "official_property_record"
    if is_court_source(source):
        # MyCase and JudyRecords read the same court record;
        # counting both manufactures independence.
        return "court_record"
    return source.strip().lower()


_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_STREET_SUFFIXES = frozenset({
    "st", "street", "ave", "avenue", "rd", "road", "dr", "drive",
    "ln", "lane", "ct", "court", "blvd", "boulevard", "pl",
    "place", "cir", "circle", "hwy", "highway", "pkwy",
    "parkway", "trl", "trail", "way", "ter", "terrace", "sq",
    "square", "aly", "alley", "xing", "crossing", "fwy",
    "freeway", "box",
})


def is_plausible_address(value: str) -> bool:
    """Whether an evidence value looks like an address at all.

    Observation subfields leak into address evidence as junk
    candidates ("2012-11", "47805", "False", "IN", a location
    UUID, raw JSON, leaked ``key=value`` parameter strings).
    Those must never become verdict candidates.

    Args:
        value: Raw address candidate text.

    Returns:
        True only for text with letters plus an address signal:
        a house/box number, a street suffix, or a comma
        city/state form. Single tokens, bare dates/ZIPs/state
        codes/booleans, UUIDs, JSON, and parameter strings are
        rejected.
    """
    text = (value or "").strip()
    if len(text) < 5:
        return False
    if text[0] in "{[" or "=" in text:
        return False
    if _UUID_RE.match(text):
        return False
    lowered = text.lower()
    if lowered in ("true", "false", "none", "null", "unknown", "n/a"):
        return False
    if not re.search(r"[a-z]", lowered):
        return False
    tokens = re.findall(r"[a-z0-9#]+", lowered)
    if len(tokens) < 2:
        return False
    if any(tok.isdigit() for tok in tokens):
        return True
    if any(tok in _STREET_SUFFIXES for tok in tokens):
        return True
    return "," in text


def classify_source_tier(source: str) -> int:
    """Classify a source name into quality tier 1 (best) to 3.

    Args:
        source: Source/enricher name as recorded on the evidence.

    Returns:
        1 for official/dated records, 3 for people-search
        aggregators, 2 for everything else (including unknown
        and investigator-seeded values).
    """
    name = (source or "").strip().lower()
    if not name:
        return 2
    if any(marker in name for marker in _TIER3_MARKERS):
        return 3
    if any(marker in name for marker in _TIER1_MARKERS):
        return 1
    return 2


def normalize_address(address: str) -> str:
    """Normalize an address string for same-address grouping.

    Lowercases, strips punctuation, canonicalizes street suffixes
    and directionals, and reduces ZIP+4 to ZIP5.

    Args:
        address: Free-form address text.

    Returns:
        Normalized single-line address (may be empty).
    """
    text = (address or "").lower()
    text = re.sub(r"\b(\d{5})-\d{4}\b", r"\1", text)
    text = re.sub(r"[^a-z0-9# ]+", " ", text)
    tokens = [_SUFFIX_MAP.get(tok, tok) for tok in text.split()]
    # Drop trailing country tokens that add no discrimination.
    while tokens and tokens[-1] in ("us", "usa", "united", "states"):
        tokens.pop()
    return " ".join(tokens).strip()


_DIRECTIONALS = frozenset({"n", "s", "e", "w", "ne", "nw", "se", "sw"})


def _address_key(normalized: str) -> str:
    """Grouping key: house number + street + ZIP when present.

    City/state variance must not split one address into two
    candidates: "3930 Bertrand Rd, IN, 46222" and "3930
    Bertrand Rd, Indianapolis, IN, 46222" are one candidate.
    The street part is the tokens after the house number up
    to and including the street suffix (directional after the
    suffix, "Richmond Ave N", normalizes to the front; a unit
    designator is kept). Everything after the suffix — city,
    state — is grouping noise when a ZIP is present.
    """
    tokens = normalized.split()
    if not tokens:
        return ""
    zip5 = next(
        (t for t in reversed(tokens) if re.fullmatch(r"\d{5}", t)), None
    )
    # PO Box forms group on box number (+ZIP), city-free.
    if tokens[:2] == ["po", "box"] and len(tokens) > 2:
        key = f"po box {tokens[2]}"
        return f"{key} {zip5}" if zip5 else key
    house = tokens[0] if tokens[0].isdigit() else None
    if house and zip5:
        rest = [t for t in tokens[1:] if t != zip5]
        street: List[str] = []
        for idx, tok in enumerate(rest):
            street.append(tok)
            if tok in _STREET_SUFFIXES:
                # Trailing directional belongs to the street.
                nxt = rest[idx + 1] if idx + 1 < len(rest) else ""
                if nxt in _DIRECTIONALS and street[0] not in _DIRECTIONALS:
                    street.insert(0, nxt)
                break
            if len(street) >= 5:
                break
        # Keep a unit designator so distinct units stay distinct.
        for idx, tok in enumerate(rest):
            if tok in ("apt", "ste", "#") and idx + 1 < len(rest):
                street.extend([tok, rest[idx + 1]])
                break
        return " ".join([house] + street + [zip5])
    return normalized


_MONTH_NAMES: Dict[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3,
    "march": 3, "apr": 4, "april": 4, "may": 5, "jun": 6,
    "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12,
    "december": 12,
}


def _month_end(year: int, month: int) -> Optional[date]:
    """Last day of a month, or None for an invalid month."""
    if not 1 <= month <= 12:
        return None
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_reported_date(value: Any) -> Optional[date]:
    """Parse a reported-date value into a ``date`` when possible.

    Accepts ISO dates/datetimes, ``MM/DD/YYYY``, month-precision
    values (``Nov 2026``, ``2026-11``, ``11/2026`` — resolved to
    that month's actual last day, never rounded up to Dec 31),
    periods (``Nov 2012 - Nov 2026`` -> the period-end month),
    bare years, and year ranges. Returns ``None`` for
    unparseable values rather than guessing. Callers cap the
    result at today: a period ending in the future is evidence
    through today, not future-dated recency.

    Args:
        value: Raw date-ish value from node/edge/observation props.

    Returns:
        Parsed date, or ``None``.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(1)), int(match.group(2)))
        except ValueError:
            return None
    # Month-name + year anywhere in the text (periods included):
    # the latest such bound is the last-reported month.
    month_years = [
        (_MONTH_NAMES[name.lower()], int(year))
        for name, year in re.findall(
            r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|"
            r"May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|"
            r"Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
            r"((?:19|20)\d{2})\b",
            text,
            flags=re.IGNORECASE,
        )
    ]
    if month_years:
        month, year = max(month_years, key=lambda my: (my[1], my[0]))
        return _month_end(year, month)
    # YYYY-MM (but not a year range like 2019-2022) and MM/YYYY.
    match = re.search(r"\b((?:19|20)\d{2})-(0[1-9]|1[0-2])\b", text)
    if match:
        return _month_end(int(match.group(1)), int(match.group(2)))
    match = re.search(r"\b(0?[1-9]|1[0-2])/((?:19|20)\d{2})\b", text)
    if match:
        return _month_end(int(match.group(2)), int(match.group(1)))
    full_years = [int(y) for y in re.findall(r"\b(?:19|20)\d{2}\b", text)]
    if full_years:
        # Bare year / year range: the latest year is the
        # last-reported bound (capped at today by the caller).
        return date(max(full_years), 12, 31)
    return None


def _evidence_date(evidence: Dict[str, Any]) -> Optional[date]:
    """Best reported date for one evidence item (never collected_at).

    Collection time is when WE fetched it, not when the source
    reported the person there, so it never counts as recency.
    """
    for key in (
        "reported_date", "last_reported", "valid_until",
        "valid_from", "first_reported", "reported_period",
        "source_reported_at",
    ):
        parsed = parse_reported_date(evidence.get(key))
        if parsed:
            return parsed
    return None


def _recency_points(latest: Optional[date], today: date, is_current: bool) -> int:
    """Score recency of the latest reported date (0-40)."""
    if latest is None:
        return 8 if is_current else 3
    age_days = (today - latest).days
    if age_days <= 366:
        return 40
    if age_days <= 731:
        return 30
    if age_days <= 1096:
        return 20
    if age_days <= 1826:
        return 10
    return 5


def _admiralty(best_tier: int, independent: int, score: int) -> str:
    """Admiralty-style confidence code, e.g. ``B2``.

    Letter = source reliability (best tier + independence),
    number = information credibility (score band).
    """
    if best_tier == 1 and independent >= 2:
        letter = "A"
    elif best_tier == 1 or (best_tier == 2 and independent >= 2):
        letter = "B"
    elif best_tier == 2 or independent >= 2:
        letter = "C"
    elif independent == 1:
        letter = "D"
    else:
        letter = "E"
    if score >= 85:
        number = 1
    elif score >= 70:
        number = 2
    elif score >= 55:
        number = 3
    elif score >= 40:
        number = 4
    elif score >= 25:
        number = 5
    else:
        number = 6
    return f"{letter}{number}"


def score_address_evidence(
    evidence: Sequence[Dict[str, Any]],
    *,
    today: Optional[date] = None,
    subject_names: Sequence[str] = (),
) -> Dict[str, Any]:
    """Score address evidence and return a current-address verdict.

    Args:
        evidence: Items with ``address`` and ``source`` plus any of
            ``reported_date``/``last_reported``/``valid_from``/
            ``valid_until``/``first_reported``/``reported_period``/
            ``source_reported_at``, ``collected_at``, ``is_current``,
            ``url``, ``relation``, and parcel owner fields
            ``owner_name``/``occupant_name``/``mailing_name``.
        today: Reference date for recency (defaults to UTC today);
            injectable for deterministic tests.
        subject_names: Subject name forms for the parcel-owner
            gate. Property-record evidence naming other owners
            is context/contradiction only: never a corroborating
            unit, never a date source for other claims.

    Returns:
        Dict with ``verdict`` and ranked ``candidates`` per the
        API contract (category, address, confidence_admiralty,
        score, rationale, what_would_confirm; candidates carry
        sources with tier/dates, stale flags, independence).
    """
    today = today or datetime.now(timezone.utc).date()
    groups: Dict[str, Dict[str, Any]] = {}
    for item in evidence:
        address = str(item.get("address") or "").strip()
        if not address or not is_plausible_address(address):
            # Junk observation subfields (dates, ZIPs, booleans,
            # state codes, UUIDs, JSON, parameter strings) are
            # not address evidence.
            continue
        normalized = normalize_address(address)
        key = _address_key(normalized)
        if not key:
            continue
        source = str(item.get("source") or "unknown").strip() or "unknown"
        if is_non_residency_source(source):
            # Deliverability/formatting only (e.g. USPS): a real
            # delivery point is not evidence anyone lives there.
            continue
        reported = _evidence_date(item)
        if reported is not None and reported > today:
            # Never future-date recency: a period ending after
            # today (or a year rounded to Dec 31) is evidence
            # through today at most.
            reported = today
        # Parcel-credit gate: a property record counts as
        # subject residency only when the subject matches the
        # owner/mailing/occupant name (or the graph asserts
        # the subject OWNS it). Other-owner parcel evidence is
        # context/contradiction: listed, never scored, and its
        # date never lends recency to aggregator claims.
        owner_text = _owner_text(item)
        item_subject_names = item.get("subject_names") or subject_names
        context_only = False
        context_reason = ""
        if is_court_source(source) and not is_seed_source(source):
            # Court-credit gate (Scott Stevens verdict,
            # 2026-12-19): indiana_mycase counted as a tier-1
            # unit for 1911 Spang Ave with a null reported
            # date — a subject-copy observation stamped with
            # the enricher's source, not a party address read
            # off an attributed case. Court address evidence
            # counts only when (a) the case is
            # identity-attributed to the subject, (b) the
            # address is the subject party's own party
            # address, and (c) it is dated by the filing /
            # party-address date. Wrong-person/unattributed
            # cases, other-party/counsel/court addresses, and
            # undated court claims contribute zero.
            attribution = _court_attribution(item)
            case_ref = (
                f"case {attribution['case_number']} "
                if attribution["case_number"] else ""
            )
            if not attribution["identity_attributed"]:
                context_only = True
                context_reason = (
                    f"court record {case_ref}is not "
                    "identity-attributed to the subject; not "
                    "subject residency evidence"
                )
            elif attribution["address_party"] not in (
                "subject", "subject_party", "self",
            ):
                context_only = True
                context_reason = (
                    f"court record {case_ref}address is not "
                    "documented as the subject party's own "
                    "party address; not subject residency "
                    "evidence"
                )
            elif reported is None:
                context_only = True
                context_reason = (
                    f"court record {case_ref}party address "
                    "carries no filing/party-address date; "
                    "undated court evidence never creates a "
                    "current tier-1 unit"
                )
        if is_property_source(source):
            # Fail closed: empty owner text is NOT a match.
            # Inline/observation property evidence frequently
            # carries no owner name at all (the parcel enricher
            # wrote the subject copy), and crediting it made
            # other owners' parcels the subject's tier-1 unit.
            if item.get("owner_match") is True or owner_matches_subject(
                owner_text, item_subject_names
            ):
                pass
            else:
                context_only = True
                if owner_text:
                    context_reason = (
                        f"property record names {owner_text} as "
                        "owner; not subject residency evidence"
                    )
                else:
                    context_reason = (
                        "property record carries no documented "
                        "owner-name match (owner/mailing/"
                        "occupant) for "
                        "the subject; not subject residency "
                        "evidence"
                    )
        group = groups.setdefault(
            key,
            {
                "address": address,
                "normalized": normalized,
                "key": key,
                "is_current_flag": False,
                "sources": [],
                "context_sources": [],
                "_seen": set(),
            },
        )
        # Prefer the longest (fullest) display form of the address.
        if len(address) > len(group["address"]):
            group["address"] = address
        if (
            not context_only
            and not is_court_source(source)
            and item.get("is_current") in (True, "true", "True")
        ):
            # Court party addresses are as-of the filing date;
            # they never assert current residence beyond it.
            group["is_current_flag"] = True
        dedup = (
            source.lower(),
            reported.isoformat() if reported else "",
            context_only,
        )
        if dedup in group["_seen"]:
            continue
        group["_seen"].add(dedup)
        entry = {
            "source": source,
            "tier": classify_source_tier(source),
            "seed": is_seed_source(source),
            "reported_date": reported.isoformat() if reported else None,
            "collected_at": (
                str(item["collected_at"]) if item.get("collected_at") else None
            ),
            "url": str(item["url"]) if item.get("url") else None,
        }
        if context_only:
            entry["owner_name"] = str(owner_text)
            entry["context_reason"] = context_reason
            group["context_sources"].append(entry)
        else:
            group["sources"].append(entry)

    candidates: List[Dict[str, Any]] = []
    for group in groups.values():
        sources = group["sources"]
        # The same source+date may arrive twice: once
        # attributed (edge bag) and once unattributed (node
        # source union). The attributed copy already scored;
        # the unattributed twin is not separate context.
        scoring_keys = {
            (src["source"].lower(), src["reported_date"])
            for src in sources
        }
        group["context_sources"] = [
            ctx for ctx in group["context_sources"]
            if (ctx["source"].lower(), ctx["reported_date"])
            not in scoring_keys
        ]
        # Seed evidence is provenance only: excluded from tier,
        # independence, and recency so a historical seed address
        # can never corroborate its own currency.
        scoring_sources = [s for s in sources if not s.get("seed")]
        tiers = [s["tier"] for s in scoring_sources]
        best_tier = min(tiers) if tiers else 2
        # Independence: distinct tier-1/tier-2 units each count;
        # all aggregators together count as one recycled unit,
        # and DLGF/IGIO/Beacon/parcel are one official
        # property-record unit however many names appear.
        independent_names = {
            _source_unit_key(s["source"])
            for s in scoring_sources if s["tier"] <= 2
        }
        independent = len(independent_names) + (
            1 if any(s["tier"] == 3 for s in scoring_sources) else 0
        )
        dated = [
            parse_reported_date(s["reported_date"])
            for s in scoring_sources
            if s["reported_date"]
        ]
        dated = [d for d in dated if d is not None]
        latest = max(dated) if dated else None
        recent_dated = bool(latest and (today - latest).days <= 366)
        # Verification recency must come from a non-aggregator
        # source: a recent aggregator claim plus a historical
        # tier-1 record (e.g. a 2020 court party address)
        # proves past residence + a recycled current claim,
        # not verified current residence.
        recent_nonaggregator = any(
            s["tier"] <= 2
            and s["reported_date"]
            and (parsed := parse_reported_date(s["reported_date"]))
            is not None
            and (today - parsed).days <= 366
            for s in scoring_sources
        )
        score = _recency_points(latest, today, group["is_current_flag"])
        score += min(independent, 4) * 10
        score += {1: 20, 2: 12, 3: 5}[best_tier] if scoring_sources else 0
        if group["is_current_flag"]:
            score += 5
        if not scoring_sources:
            # Context-only candidate (e.g. other-owner parcel):
            # visible, but never scored as residency evidence.
            score = min(score, 20)
        candidates.append(
            {
                "address": group["address"],
                "normalized": group["normalized"],
                "category": "unverified_lead",
                "score": min(score, 100),
                "independent_sources": independent,
                "source_tiers": sorted(set(tiers)),
                "best_tier": best_tier,
                "latest_reported_date": latest.isoformat() if latest else None,
                "recent_dated": recent_dated,
                "recent_nonaggregator": recent_nonaggregator,
                "is_current_flag": group["is_current_flag"],
                "stale_flag": False,
                "sources": sorted(
                    sources, key=lambda s: (s["tier"], s["source"].lower())
                ),
                "context_sources": sorted(
                    group["context_sources"],
                    key=lambda s: (s["tier"], s["source"].lower()),
                ),
                "_latest": latest,
            }
        )

    candidates.sort(
        key=lambda c: (
            -c["score"],
            -(c["_latest"].toordinal() if c["_latest"] else 0),
            c["address"].lower(),
        )
    )

    if not candidates:
        return {
            "verdict": {
                "category": "no_data",
                "address": None,
                "confidence_admiralty": "E6",
                "score": 0,
                "rationale": ["No address evidence recorded for this person."],
                "what_would_confirm": [
                    "Run people-search enrichers on the primary subject, "
                    "then a dated source (MyCase for Indiana, Beacon "
                    "property) to anchor recency."
                ],
            },
            "candidates": [],
        }

    top = candidates[0]
    # Stale/superseded annotation: a candidate flagged is_current
    # (or any candidate) whose latest dated evidence predates a
    # different candidate's dated evidence is superseded — annotate,
    # never delete. Also flag candidates last reported >3 years ago
    # when a newer candidate exists.
    newest_other: Dict[int, Optional[date]] = {}
    for idx, cand in enumerate(candidates):
        others = [
            c["_latest"]
            for j, c in enumerate(candidates)
            if j != idx and c["_latest"] is not None
        ]
        newest_other[idx] = max(others) if others else None
        superseded = bool(
            cand["_latest"]
            and newest_other[idx]
            and newest_other[idx] > cand["_latest"]
        )
        old = bool(
            cand["_latest"] and (today - cand["_latest"]).days > 1096
        )
        cand["stale_flag"] = bool(
            superseded and (cand["is_current_flag"] or old)
        )
        if cand["stale_flag"]:
            cand["category"] = "stale"
            if cand["is_current_flag"]:
                cand["score"] = max(cand["score"] - 5, 0)

    # Conflict: a different address also dated within 12 months
    # with comparable strength — the evidence genuinely disagrees.
    conflict_with: Optional[Dict[str, Any]] = None
    for other in candidates[1:]:
        if (
            other["recent_dated"]
            and top["recent_dated"]
            and other["score"] >= top["score"] - 10
            and other["independent_sources"] >= 1
        ):
            conflict_with = other
            break

    newer_conflicting = any(
        c["_latest"] and top["_latest"] and c["_latest"] > top["_latest"]
        for c in candidates[1:]
    )
    aggregator_only = top["best_tier"] == 3
    verified = bool(
        top["independent_sources"] >= 2
        and top["recent_nonaggregator"]
        and not aggregator_only
        and not newer_conflicting
        and conflict_with is None
        and top["score"] >= 60
    )

    rationale: List[str] = []
    confirm: List[str] = []
    if conflict_with is not None:
        category = "conflict"
        rationale.append(
            f"Two different addresses are both dated within 12 months: "
            f"{top['address']} (latest {top['latest_reported_date']}) and "
            f"{conflict_with['address']} "
            f"(latest {conflict_with['latest_reported_date']})."
        )
        confirm.append(
            "A newer dated record (court filing, property/assessor, "
            "voter or utility-type source) naming one address after "
            "the other's latest reported date."
        )
    elif verified:
        category = "verified_current"
        rationale.append(
            f"{top['independent_sources']} independent source units "
            f"(aggregators counted once), best tier {top['best_tier']}, "
            f"latest reported {top['latest_reported_date']} "
            f"(within 12 months), no newer conflicting address."
        )
    elif top["stale_flag"] or (
        top["_latest"] and (today - top["_latest"]).days > 1096
    ):
        category = "stale"
        rationale.append(
            "Best available address evidence is old or superseded "
            f"(latest reported {top['latest_reported_date']})."
        )
    elif top["latest_reported_date"]:
        category = "latest_reported"
        rationale.append(
            f"Latest dated evidence is {top['latest_reported_date']} "
            f"from {top['independent_sources']} independent source "
            f"unit(s), best tier {top['best_tier']} — verification "
            f"bar not met."
        )
    else:
        category = "unverified_lead"
        rationale.append(
            "Only undated and/or aggregator evidence supports this "
            "address; aggregators recycle each other and cannot "
            "verify currency alone."
        )

    for ctx in top.get("context_sources") or []:
        if ctx.get("context_reason"):
            detail = ctx["context_reason"]
        elif ctx.get("owner_name"):
            detail = (
                f"property record names {ctx['owner_name']} as "
                "owner; not subject residency evidence"
            )
        else:
            detail = (
                "property record carries no documented "
                "owner-name match for the subject; not subject "
                "residency evidence"
            )
        rationale.append(
            f"Context only: {ctx['source']} record for this "
            f"address — {detail}. Counted as "
            "contradiction/context, not as subject residency "
            "corroboration, and its date does not support "
            "the aggregator claim."
        )
    if category != "verified_current":
        if top["independent_sources"] < 2:
            confirm.append(
                "A second independent source — aggregator sites "
                "(TPS/FamilyTreeNow/FastPeopleSearch/ThatsThem/"
                "AnyWho/IDCrawl/Nuwber) count as "
                "one unit together, so this must be a court, "
                "property, registry, or other non-aggregator record."
            )
        if not top["recent_dated"]:
            confirm.append(
                "A source dated within the last 12 months (MyCase "
                "filing for Indiana, Beacon/assessor property "
                "record, voter/registry record)."
            )
        if aggregator_only:
            confirm.append(
                "Any non-aggregator source: aggregator-only evidence "
                "is never presented as verified current."
            )
    top["category"] = category
    for cand in candidates[1:]:
        if cand["category"] == "unverified_lead" and cand["latest_reported_date"]:
            cand["category"] = "latest_reported"

    verdict = {
        "category": category,
        "address": top["address"],
        "confidence_admiralty": _admiralty(
            top["best_tier"], top["independent_sources"], top["score"]
        ),
        "score": top["score"],
        "rationale": rationale,
        "what_would_confirm": confirm,
    }
    for cand in candidates:
        cand.pop("_latest", None)
    return {"verdict": verdict, "candidates": candidates}


# --- Evidence gathering from graph + observations --------------------------


def _props(node: Dict[str, Any]) -> Dict[str, Any]:
    """Node properties from either normalized or raw graph shape."""
    props = (
        node.get("props") or node.get("properties")
        or node.get("nodeProperties") or {}
    )
    return props if isinstance(props, dict) else {}


def _node_type(node: Dict[str, Any]) -> str:
    """Lowercased node type from either graph shape."""
    return str(node.get("type") or node.get("nodeType") or "").lower()


def _node_id(node: Dict[str, Any]) -> str:
    """Durable node identifier (uuid preferred, element id fallback)."""
    props = _props(node)
    return str(
        node.get("uuid") or props.get("uuid") or node.get("id") or ""
    )


def _source_names(*bags: Dict[str, Any]) -> List[str]:
    """Unique source names from property bags."""
    found: List[str] = []
    for bag in bags:
        for key in ("sources", "source"):
            raw = bag.get(key)
            values = raw if isinstance(raw, list) else [raw]
            for value in values:
                if value and str(value) not in found:
                    found.append(str(value))
    return found


def _format_props_address(props: Dict[str, Any], fallback: str = "") -> str:
    """One-line address from a Location/inline address prop dict."""
    parts = [
        str(props.get(k)).strip()
        for k in ("address", "street", "city", "state", "zip")
        if props.get(k) and str(props.get(k)).strip()
    ]
    # Avoid "123 Main St, 123 Main St" when street repeats address.
    deduped: List[str] = []
    for part in parts:
        if part.lower() not in [p.lower() for p in deduped]:
            deduped.append(part)
    return ", ".join(deduped) if deduped else fallback


def _as_list(value: Any) -> List[Any]:
    """Coerce a prop that may be JSON text/list/dict into a list."""
    if isinstance(value, str) and value.strip().startswith(("[", "{")):
        try:
            value = json.loads(value)
        except ValueError:
            return [value]
    if isinstance(value, list):
        return value
    return [value] if value else []


def find_person_node(
    nodes: Sequence[Dict[str, Any]],
    person_uuid: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Find the target Individual node in a normalized graph.

    Args:
        nodes: Normalized graph node dicts.
        person_uuid: Explicit person uuid/element id, or ``None``
            to select the primary_subject (then highest-degree
            Individual by role priority).

    Returns:
        The node dict, or ``None`` when no Individual exists.
    """
    individuals = [n for n in nodes if _node_type(n) == "individual"]
    if person_uuid:
        for node in individuals:
            if person_uuid in (_node_id(node), str(node.get("element_id") or "")):
                return node
        return None
    role_rank = {"primary_subject": 0, "family_member": 1}
    individuals.sort(
        key=lambda n: (
            role_rank.get(str(_props(n).get("investigation_role") or ""), 2),
            str(n.get("label") or n.get("nodeLabel") or "").lower(),
        )
    )
    return individuals[0] if individuals else None


def person_subject_names(person: Dict[str, Any]) -> List[str]:
    """Subject name forms for the parcel-owner gate.

    Display/legal/preferred names, aliases, and first-name +
    surname-variant combinations (maiden/married), so a parcel
    owned under a variant surname still matches its owner.
    """
    props = _props(person)
    names: List[str] = []

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in names:
            names.append(text)

    for key in ("full_name", "legal_name", "preferred_name"):
        _add(props.get(key))
    _add(person.get("label") or person.get("nodeLabel"))
    first = str(props.get("first_name") or "").strip()
    middle = str(
        props.get("middle_name") or props.get("middle_initial") or ""
    ).strip()
    last = str(props.get("last_name") or "").strip()
    if first and last:
        _add(f"{first} {middle} {last}" if middle else f"{first} {last}")
    for alias in _as_list(props.get("aliases")):
        _add(alias)
    surnames: List[str] = []
    for raw in _as_list(props.get("alternate_surnames")):
        if isinstance(raw, str) and raw.strip():
            surnames.append(raw.strip())
    for entry in _as_list(props.get("name_variants")):
        if isinstance(entry, dict) and entry.get("surname"):
            surnames.append(str(entry["surname"]).strip())
    if first:
        for surname in surnames:
            _add(f"{first} {middle} {surname}" if middle else f"{first} {surname}")
    return names



def _party_name_matches(name: str, subject_names: Sequence[str]) -> bool:
    """Whether a court party name is a subject name form.

    Comma form (``STEVENS, SCOTT``), roll form, and plain form
    all match on first + surname; a middle initial present on
    both sides must agree. Surname or first name alone never
    matches.
    """
    tokens = _name_tokens(name)
    if len(tokens) < 2:
        return False
    for form in _subject_name_forms(subject_names):
        if form["first"] not in tokens or form["surname"] not in tokens:
            continue
        party_middles = {
            t[0] for t in tokens
            if t not in (form["first"], form["surname"])
        }
        if (
            form["middle_initial"] and party_middles
            and form["middle_initial"] not in party_middles
        ):
            continue
        return True
    return False


def _parse_courtcase_parties(evidence_text: str) -> List[Dict[str, str]]:
    """Party rows (name + address) from MyCase evidence text.

    Rows look like ``2. Name=STEVENS, SCOTT; PartyKey=...;
    Address={'Line1': '6429 N Fruitridge St', 'City': ...}``.
    Deterministic parse only; rows without an address dict are
    returned with an empty address.
    """
    parties: List[Dict[str, str]] = []
    for match in re.finditer(
        r"Name=([^;\n]+);(?:\s*PartyKey=[^;\n]+;)?\s*"
        r"Address=(\{[^}]*\}|None)?",
        evidence_text or "",
    ):
        name = match.group(1).strip()
        blob = match.group(2) or ""
        fields: Dict[str, str] = {}
        for key in ("Line1", "Line2", "City", "State", "Zip"):
            found = re.search(
                rf"['\"]{key}['\"]\s*:\s*['\"]([^'\"]*)['\"]",
                blob,
            )
            if found and found.group(1).strip():
                fields[key] = found.group(1).strip()
        address = ", ".join(
            fields[k] for k in ("Line1", "City", "State", "Zip")
            if fields.get(k)
        )
        parties.append({"name": name, "address": address})
    return parties


def _courtcase_party_evidence(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    person: Dict[str, Any],
    person_aliases: set,
    by_id: Dict[str, Dict[str, Any]],
    known_address_keys: set,
) -> List[Dict[str, Any]]:
    """Subject party-address evidence from adjacent court cases.

    The MyCase writer stamps a LIVED_AT edge when its identity
    gate passes at enrichment time, but legacy cases (and cases
    whose gate anchors were absent then) carry the party
    address only inside the CourtCase node evidence text, so
    the verdict never saw it (Scott Stevens Fruitridge,
    2026-12-26: MyCase 2023 party address + voter 2026 scored
    as voter-only). This gather path reads that text under a
    strict identity gate: subject INVOLVED_IN the case, the
    party row name matches a subject name form, a filing date
    is present, AND an identity corroborator beyond the name
    — another party who is a graph-linked relative/spouse of
    the subject, or the party address independently recorded
    for the subject by a non-court source. Without a
    corroborator the item is emitted unattributed and scoring
    treats it as context only (wrong-person prevention).
    """
    subject_names = person_subject_names(person)
    if not subject_names:
        return []
    # Graph-linked relatives/spouses (live edges only).
    related_names: List[str] = []
    for edge in edges:
        rel = str(edge.get("label") or "").upper()
        if rel not in (
            "MARRIED_TO", "RELATED_TO", "FAMILY_MEMBER",
            "SPOUSE", "PARENT_OF", "CHILD_OF", "SIBLING_OF",
        ):
            continue
        source_id = str(edge.get("source") or "")
        target_id = str(edge.get("target") or "")
        if not ({source_id, target_id} & person_aliases):
            continue
        ep = (
            edge.get("props") or edge.get("properties")
            or edge.get("relationshipProperties") or {}
        )
        if ep.get("deleted_at"):
            continue
        other = by_id.get(
            target_id if source_id in person_aliases else source_id
        )
        if other is None or _node_type(other) != "individual":
            continue
        if _props(other).get("deleted_at"):
            continue
        for key in ("full_name", "legal_name", "preferred_name"):
            value = str(_props(other).get(key) or "").strip()
            if value:
                related_names.append(value)
        label = str(other.get("label") or other.get("nodeLabel") or "")
        if label.strip():
            related_names.append(label.strip())

    evidence: List[Dict[str, Any]] = []
    seen_cases = set()
    for edge in edges:
        source_id = str(edge.get("source") or "")
        target_id = str(edge.get("target") or "")
        if not ({source_id, target_id} & person_aliases):
            continue
        other = by_id.get(
            target_id if source_id in person_aliases else source_id
        )
        if other is None or _node_type(other) != "courtcase":
            continue
        case_id = _node_id(other)
        if case_id in seen_cases:
            continue
        seen_cases.add(case_id)
        ep = (
            edge.get("props") or edge.get("properties")
            or edge.get("relationshipProperties") or {}
        )
        if ep.get("deleted_at"):
            continue
        np = _props(other)
        if np.get("deleted_at"):
            continue
        source_names = _source_names(np) or _source_names(ep)
        court_source = next(
            (n for n in source_names if is_court_source(n)), ""
        )
        if not court_source:
            continue
        filing_date = (
            np.get("filing_date") or np.get("source_reported_at")
            or ep.get("source_reported_at")
        )
        parties = _parse_courtcase_parties(
            str(np.get("evidence") or "")
        )
        subject_rows = [
            row for row in parties
            if row["address"]
            and _party_name_matches(row["name"], subject_names)
        ]
        if not subject_rows:
            continue
        other_parties = [
            row["name"] for row in parties
            if not _party_name_matches(row["name"], subject_names)
        ]
        for row in subject_rows:
            anchors: List[str] = []
            for party_name in other_parties:
                if any(
                    _party_name_matches(party_name, [related])
                    for related in related_names
                ):
                    anchors.append(
                        f"counterparty_is_linked_relative:{party_name}"
                    )
                    break
            address_key = _address_key(
                normalize_address(row["address"])
            )
            if address_key and address_key in known_address_keys:
                anchors.append(
                    "party_address_corroborated_by_non_court_source"
                )
            item: Dict[str, Any] = {
                "address": row["address"],
                "source": court_source,
                "reported_date": filing_date,
                "source_reported_at": filing_date,
                "collected_at": np.get("collected_at"),
                "is_current": False,
                "relation": "INVOLVED_IN",
                "url": np.get("url") or np.get("source_url"),
                "case_number": str(np.get("case_number") or ""),
                "address_party": "subject",
            }
            if anchors and filing_date:
                item["case_identity_attributed"] = True
                item["identity_anchors"] = anchors
            evidence.append(item)
    return evidence


def gather_address_evidence(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    person: Dict[str, Any],
    observations: Sequence[Dict[str, Any]] = (),
) -> List[Dict[str, Any]]:
    """Collect address evidence for one person from graph + observations.

    Sources: adjacent Location nodes (edge/node dates and sources),
    inline ``current_address``/``previous_addresses`` props, and
    address Observations recorded against the person node.

    Args:
        nodes: Normalized graph nodes.
        edges: Normalized graph edges.
        person: The target Individual node dict.
        observations: Observation row dicts for the sketch.

    Returns:
        Evidence items for :func:`score_address_evidence`.
    """
    person_id = _node_id(person)
    # Raw graph edges key on element ids while normalized edges key
    # on uuids; accept every alias of the person and of neighbors.
    person_aliases = {
        person_id,
        str(person.get("id") or ""),
        str(person.get("element_id") or ""),
        str(_props(person).get("uuid") or ""),
    } - {""}
    by_id: Dict[str, Dict[str, Any]] = {}
    for node in nodes:
        for alias in (
            _node_id(node),
            str(node.get("id") or ""),
            str(node.get("element_id") or ""),
            str(_props(node).get("uuid") or ""),
        ):
            if alias:
                by_id[alias] = node
    evidence: List[Dict[str, Any]] = []

    for edge in edges:
        source_id = str(edge.get("source") or "")
        target_id = str(edge.get("target") or "")
        if not ({source_id, target_id} & person_aliases):
            continue
        other = by_id.get(target_id if source_id in person_aliases else source_id)
        if other is None or _node_type(other) != "location":
            continue
        np = _props(other)
        ep = (
            edge.get("props") or edge.get("properties")
            or edge.get("relationshipProperties") or {}
        )
        rel = str(edge.get("label") or "").upper()
        address = _format_props_address(np, fallback=str(other.get("label") or other.get("nodeLabel") or ""))
        if not address:
            continue
        person_is_source = source_id in person_aliases
        is_current = ep.get("is_current") in (True, "true") or rel == "LIVES_AT"
        # Source/date pairing: a date belongs to the source
        # that recorded it. Edge sources take edge dates, node
        # sources take node dates; crossing them let a parcel
        # harvest date (written on the Location node) become
        # the reported date of an aggregator LIVES_AT claim.
        # Fallback across bags only when the other bag carries
        # no source attribution at all.
        edge_names = _source_names(ep)
        node_names = _source_names(np)
        names = edge_names + [n for n in node_names if n not in edge_names]
        if not names:
            names = ["unknown"]
        owner_text = _owner_text(np) or _owner_text(ep)
        for name in names:
            # Unattributed dates (a bag with no source names)
            # may pair with the other bag's sources; attributed
            # dates stay with their own source.
            from_edge = name in edge_names or not edge_names
            from_node = name in node_names or not node_names
            if name == "unknown":
                from_edge = from_node = True

            def _pick(key: str, _fe=from_edge, _fn=from_node) -> Any:
                if _fe and ep.get(key):
                    return ep.get(key)
                if _fn and np.get(key):
                    return np.get(key)
                return None

            evidence.append(
                {
                    "address": address,
                    "source": name,
                    "valid_from": _pick("valid_from"),
                    "valid_until": _pick("valid_until"),
                    "last_reported": _pick("last_reported"),
                    "first_reported": _pick("first_reported"),
                    "reported_period": (
                        _pick("reported_period_raw")
                        or _pick("reported_period")
                    ),
                    # Parcel/assessor records carry harvest/
                    # assessment dates as reported_date /
                    # source_reported_at on their own edge/node.
                    "reported_date": _pick("reported_date"),
                    "source_reported_at": _pick("source_reported_at"),
                    "collected_at": _pick("collected_at"),
                    "is_current": is_current,
                    "relation": rel,
                    "url": np.get("source_url") or ep.get("source_url"),
                    "owner_name": str(owner_text or ""),
                    # Graph-asserted ownership: subject -OWNS->
                    # location is subject residency evidence
                    # even when the record owner string is a
                    # form the name matcher cannot parse.
                    "owner_match": bool(
                        rel == "OWNS" and person_is_source
                    ),
                    # Court attribution rides the bag that
                    # carries the source name, like dates: an
                    # edge stamped by the court enricher with
                    # case attribution proves a subject party
                    # address; a Location node merely touched
                    # by that source does not.
                    **(
                        _attribution_fields(ep)
                        if name in edge_names
                        else _attribution_fields(np)
                        if name in node_names
                        else {}
                    ),
                }
            )

    known_keys = {
        _address_key(normalize_address(str(item.get("address") or "")))
        for item in evidence
        if not is_court_source(str(item.get("source") or ""))
    } - {""}
    evidence.extend(
        _courtcase_party_evidence(
            nodes, edges, person, person_aliases, by_id, known_keys
        )
    )

    props = _props(person)
    for prop_key, is_current in (
        ("current_address", True),
        ("previous_addresses", False),
    ):
        for entry in _as_list(props.get(prop_key)):
            if isinstance(entry, dict):
                address = _format_props_address(entry)
                entry_dates = {
                    "valid_from": entry.get("valid_from"),
                    "valid_until": entry.get("valid_until"),
                    "last_reported": entry.get("last_reported"),
                    "first_reported": entry.get("first_reported"),
                    "reported_date": entry.get("reported_date"),
                    "reported_period": (
                        entry.get("reported_period_raw")
                        or entry.get("reported_period")
                    ),
                    "source_reported_at": entry.get(
                        "source_reported_at"
                    ),
                }
                # Attribution is entry-only. Inheriting every
                # person-level source manufactured independent
                # units (a DLGF/IMLL/Judy source on the person
                # node became a tier-1 claim for an address it
                # never reported, with empty owner text
                # bypassing the parcel gate). An unattributed
                # inline address is provenance, not
                # corroboration; the LIVES_AT/LIVED_AT edge
                # written with it carries the real claim.
                names = _source_names(entry) or ["investigator seed"]
            elif isinstance(entry, str) and entry.strip():
                address = entry.strip()
                entry_dates = {}
                names = ["investigator seed"]
            else:
                continue
            if not address:
                continue
            owner_text = _owner_text(entry)
            for name in names:
                evidence.append(
                    {
                        "address": address,
                        "source": name,
                        "is_current": is_current,
                        "collected_at": props.get("collected_at"),
                        "owner_name": owner_text,
                        **entry_dates,
                        **(
                            _attribution_fields(entry)
                            if isinstance(entry, dict) else {}
                        ),
                    }
                )

    for obs in observations:
        if str(obs.get("node_uuid") or "") not in person_aliases:
            continue
        prop_name = str(obs.get("property_name") or "").lower()
        if "address" not in prop_name and "residence" not in prop_name:
            continue
        value = obs.get("value_json") or obs.get("value_text")
        if isinstance(value, dict):
            address = _format_props_address(value)
        else:
            address = str(value or "").strip()
        if not address:
            continue
        # A property-source observation on the subject node
        # (the parcel enricher wrote the subject copy) is
        # gated exactly like a location-edge parcel record:
        # owner name comes from the payload when present, and
        # empty owner text fails closed in scoring. Payload
        # dates belong to the observation's own source.
        payload = value if isinstance(value, dict) else {}
        obs_source = str(obs.get("source") or "unknown")
        if "voter" in obs_source.lower() and not (
            prop_name == "voter_residence_address"
            or any(
                "voter" in name.lower()
                for name in _source_names(payload)
            )
        ):
            # Snapshot leakage: the observation writer restamps
            # every person prop with the running enricher's
            # source, so a current_address snapshot stamped
            # indiana_voter_registration would credit the voter
            # record to an address it never reported (Scott
            # Stevens Spang Ave, 2026-12-26). The voter claim
            # itself rides voter_residence_address / the
            # REGISTERED_AT edge.
            continue
        evidence.append(
            {
                "address": address,
                "source": obs_source,
                "source_reported_at": obs.get("source_reported_at"),
                "reported_date": payload.get("reported_date"),
                "last_reported": payload.get("last_reported"),
                "valid_from": payload.get("valid_from"),
                "valid_until": payload.get("valid_until"),
                "reported_period": (
                    payload.get("reported_period_raw")
                    or payload.get("reported_period")
                ),
                "collected_at": obs.get("collected_at"),
                "is_current": "current" in prop_name,
                "owner_name": _owner_text(payload),
                # A bare subject-copy observation stamped with
                # a court source carries no attribution and
                # fails the court gate in scoring; only a
                # payload documenting an attributed subject
                # party address passes.
                **_attribution_fields(payload),
            }
        )
    return evidence


def address_verdict_for_person(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    person_uuid: Optional[str] = None,
    observations: Sequence[Dict[str, Any]] = (),
    *,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Full verdict payload for one person in a sketch graph.

    Args:
        nodes: Normalized graph nodes.
        edges: Normalized graph edges.
        person_uuid: Target Individual uuid, or ``None`` for the
            primary subject.
        observations: Observation row dicts for the sketch.
        today: Reference date override for tests.

    Returns:
        ``{person_uuid, person_label, verdict, candidates,
        generated_at}``; ``person_uuid`` is ``None`` with a
        ``no_data`` verdict when no Individual exists.
    """
    generated_at = datetime.now(timezone.utc).isoformat()
    person = find_person_node(nodes, person_uuid)
    if person is None:
        result = score_address_evidence([], today=today)
        return {
            "person_uuid": person_uuid,
            "person_label": None,
            "generated_at": generated_at,
            **result,
        }
    evidence = gather_address_evidence(nodes, edges, person, observations)
    result = score_address_evidence(
        evidence, today=today,
        subject_names=person_subject_names(person),
    )
    return {
        "person_uuid": _node_id(person),
        "person_label": str(person.get("label") or person.get("nodeLabel") or ""),
        "generated_at": generated_at,
        **result,
    }


def verdict_from_dossier_addresses(
    addresses: Sequence[Dict[str, Any]],
    *,
    today: Optional[date] = None,
    subject_names: Sequence[str] = (),
) -> Dict[str, Any]:
    """Verdict from dossier ``addresses`` entries (sources expanded).

    Args:
        addresses: Dossier address dicts (``full_address``,
            ``sources``, ``valid_from``/``valid_until``,
            ``reported_period``, ``is_current``).
        today: Reference date override for tests.

    Returns:
        ``{verdict, candidates}`` from :func:`score_address_evidence`.
    """
    evidence: List[Dict[str, Any]] = []
    for entry in addresses:
        address = str(entry.get("full_address") or "").strip()
        if not address:
            continue
        names = [str(s) for s in (entry.get("sources") or [])] or ["unknown"]
        for name in names:
            evidence.append(
                {
                    "address": address,
                    "source": name,
                    "valid_from": entry.get("valid_from"),
                    "valid_until": entry.get("valid_until"),
                    "reported_period": entry.get("reported_period"),
                    "last_reported": entry.get("last_reported"),
                    "collected_at": entry.get("collected_at"),
                    "is_current": bool(entry.get("is_current")),
                    "owner_name": _owner_text(entry),
                    **_attribution_fields(entry),
                }
            )
    return score_address_evidence(
        evidence, today=today, subject_names=subject_names
    )


def render_verdict_markdown(result: Dict[str, Any]) -> List[str]:
    """Markdown lines for a verdict section (dossier/report use).

    Args:
        result: ``{verdict, candidates}`` payload.

    Returns:
        Markdown lines including cited sources and dates.
    """
    verdict = result.get("verdict") or {}
    lines = ["## Current Address Verdict", ""]
    category = str(verdict.get("category") or "no_data")
    if verdict.get("address"):
        lines.append(
            f"- **{category}** (Admiralty "
            f"{verdict.get('confidence_admiralty')}, score "
            f"{verdict.get('score')}): {verdict['address']}"
        )
    else:
        lines.append(f"- **{category}**: no address evidence recorded.")
    for reason in verdict.get("rationale") or []:
        lines.append(f"- {reason}")
    for need in verdict.get("what_would_confirm") or []:
        lines.append(f"- To confirm: {need}")
    candidates = result.get("candidates") or []
    if candidates:
        lines.append("- Candidates:")
        for cand in candidates:
            cited = "; ".join(
                f"{s['source']} (tier {s['tier']}"
                + (f", reported {s['reported_date']}" if s.get("reported_date") else ", undated")
                + ")"
                for s in cand.get("sources") or []
            )
            for ctx in cand.get("context_sources") or []:
                if ctx.get("owner_name"):
                    cited += (
                        f"; context only: {ctx['source']} names "
                        f"{ctx['owner_name']} as owner"
                    )
                else:
                    cited += (
                        f"; context only: {ctx['source']} "
                        "with no documented owner-name match"
                    )
            stale = " [STALE/SUPERSEDED]" if cand.get("stale_flag") else ""
            lines.append(
                f"  - [{cand.get('category')}] {cand.get('address')} "
                f"— score {cand.get('score')}, "
                f"{cand.get('independent_sources')} independent "
                f"source unit(s){stale}; sources: {cited}"
            )
    lines.append("")
    return lines
