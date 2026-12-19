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


def _address_key(normalized: str) -> str:
    """Grouping key: house number + street tokens + ZIP when present.

    City/state spelling variance should not split one address into
    two candidates, so when a house number and ZIP exist the key
    is house number + following street tokens up to the ZIP.
    """
    tokens = normalized.split()
    if not tokens:
        return ""
    zip5 = next((t for t in reversed(tokens) if re.fullmatch(r"\d{5}", t)), None)
    house = tokens[0] if tokens[0].isdigit() else None
    if house and zip5:
        street = [t for t in tokens[1:] if t != zip5]
        # Street name+suffix sit before city tokens; keep first 4.
        return " ".join([house] + street[:4] + [zip5])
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
) -> Dict[str, Any]:
    """Score address evidence and return a current-address verdict.

    Args:
        evidence: Items with ``address`` and ``source`` plus any of
            ``reported_date``/``last_reported``/``valid_from``/
            ``valid_until``/``first_reported``/``reported_period``/
            ``source_reported_at``, ``collected_at``, ``is_current``,
            ``url``, ``relation``.
        today: Reference date for recency (defaults to UTC today);
            injectable for deterministic tests.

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
        group = groups.setdefault(
            key,
            {
                "address": address,
                "normalized": normalized,
                "key": key,
                "is_current_flag": False,
                "sources": [],
                "_seen": set(),
            },
        )
        # Prefer the longest (fullest) display form of the address.
        if len(address) > len(group["address"]):
            group["address"] = address
        if item.get("is_current") in (True, "true", "True"):
            group["is_current_flag"] = True
        dedup = (source.lower(), reported.isoformat() if reported else "")
        if dedup in group["_seen"]:
            continue
        group["_seen"].add(dedup)
        group["sources"].append(
            {
                "source": source,
                "tier": classify_source_tier(source),
                "seed": is_seed_source(source),
                "reported_date": reported.isoformat() if reported else None,
                "collected_at": (
                    str(item["collected_at"]) if item.get("collected_at") else None
                ),
                "url": str(item["url"]) if item.get("url") else None,
            }
        )

    candidates: List[Dict[str, Any]] = []
    for group in groups.values():
        sources = group["sources"]
        # Seed evidence is provenance only: excluded from tier,
        # independence, and recency so a historical seed address
        # can never corroborate its own currency.
        scoring_sources = [s for s in sources if not s.get("seed")]
        tiers = [s["tier"] for s in scoring_sources]
        best_tier = min(tiers) if tiers else 2
        # Independence: distinct tier-1/tier-2 sources each count;
        # all aggregators together count as one recycled unit.
        independent_names = {
            s["source"].lower() for s in scoring_sources if s["tier"] <= 2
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
        score = _recency_points(latest, today, group["is_current_flag"])
        score += min(independent, 4) * 10
        score += {1: 20, 2: 12, 3: 5}[best_tier]
        if group["is_current_flag"]:
            score += 5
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
                "is_current_flag": group["is_current_flag"],
                "stale_flag": False,
                "sources": sorted(
                    sources, key=lambda s: (s["tier"], s["source"].lower())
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
        and top["recent_dated"]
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
        is_current = ep.get("is_current") in (True, "true") or rel == "LIVES_AT"
        names = _source_names(ep, np) or ["unknown"]
        for name in names:
            evidence.append(
                {
                    "address": address,
                    "source": name,
                    "valid_from": ep.get("valid_from") or np.get("valid_from"),
                    "valid_until": ep.get("valid_until") or np.get("valid_until"),
                    "last_reported": ep.get("last_reported") or np.get("last_reported"),
                    "first_reported": ep.get("first_reported") or np.get("first_reported"),
                    "reported_period": (
                        ep.get("reported_period_raw")
                        or ep.get("reported_period")
                        or np.get("reported_period")
                    ),
                    # Parcel/assessor edges carry harvest/assessment
                    # dates as reported_date / source_reported_at;
                    # without reading them here that tier-1 evidence
                    # would score as undated.
                    "reported_date": (
                        ep.get("reported_date")
                        or np.get("reported_date")
                    ),
                    "source_reported_at": (
                        ep.get("source_reported_at")
                        or np.get("source_reported_at")
                    ),
                    "collected_at": ep.get("collected_at") or np.get("collected_at"),
                    "is_current": is_current,
                    "relation": rel,
                    "url": np.get("source_url") or ep.get("source_url"),
                }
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
                }
                names = _source_names(entry, props) or ["investigator seed"]
            elif isinstance(entry, str) and entry.strip():
                address = entry.strip()
                entry_dates = {}
                names = _source_names(props) or ["investigator seed"]
            else:
                continue
            if not address:
                continue
            for name in names:
                evidence.append(
                    {
                        "address": address,
                        "source": name,
                        "is_current": is_current,
                        "collected_at": props.get("collected_at"),
                        **entry_dates,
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
        evidence.append(
            {
                "address": address,
                "source": str(obs.get("source") or "unknown"),
                "source_reported_at": obs.get("source_reported_at"),
                "collected_at": obs.get("collected_at"),
                "is_current": "current" in prop_name,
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
    result = score_address_evidence(evidence, today=today)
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
                }
            )
    return score_address_evidence(evidence, today=today)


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
            stale = " [STALE/SUPERSEDED]" if cand.get("stale_flag") else ""
            lines.append(
                f"  - [{cand.get('category')}] {cand.get('address')} "
                f"— score {cand.get('score')}, "
                f"{cand.get('independent_sources')} independent "
                f"source unit(s){stale}; sources: {cited}"
            )
    lines.append("")
    return lines
