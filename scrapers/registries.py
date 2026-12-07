"""Gift-registry search: The Knot + The Bump (T155).

Drives the public registry finders from Mat's real Chrome via
CDP (the shared bot-avoidance pattern):

- The Knot couple search
  (theknot.com/registry/couplesearch?firstName=&lastName=)
  returns a server-rendered results table: registrant,
  co-registrant, wedding date, wedding location, website and
  registry links.
- The Bump baby-registry finder
  (registry.thebump.com/babyregistrysearch?firstName=&lastName=)
  returns registrant, co-registrant, due date, location, and a
  registry link.

Registries are family-enrichment gold — partner names, maiden
names, wedding dates, locations — but namesakes are common, so
every result is corroboration-checked deterministically: the
subject's name must agree with the registrant or co-registrant
AND the registry location must match a known subject
city/state, or the partner name must match a known
relative/partner name. Uncorroborated results are returned as
leads for a review Document; they never fan out.

Free-tier reality (verified live 2026-12-02): both finders work
without an account. The Knot covers active registries roughly
a year before through a few months after the wedding; The Bump
covers current baby registries. A zero-match answer is a
finding, not a failure.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

import person_verification as pv

logger = logging.getLogger(__name__)

KNOT_BASE = "https://www.theknot.com"
BUMP_BASE = "https://registry.thebump.com"

_STATE_ABBR = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT",
    "delaware": "DE", "district of columbia": "DC", "florida": "FL",
    "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY",
    "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH",
    "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY",
}
_ABBR_SET = set(_STATE_ABBR.values())


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    text = el.get_text("|", strip=True)
    return [s.strip() for s in text.split("|") if s.strip()]


def _iso_date(raw: str) -> Optional[str]:
    """'5-1-2026' or '02/23/2027' -> '2026-05-01' (ISO), else None."""
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$", (raw or "").strip())
    if not m:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _location_parts(raw: str) -> Dict[str, str]:
    """Split a registry location cell into city/state when possible.

    Locations render as a state abbreviation ("OH"), a state name
    ("Texas"), a city ("Victoria"), or "-" for unreported.
    """
    text = (raw or "").strip()
    if not text or text == "-":
        return {"city": "", "state": ""}
    if text.upper() in _ABBR_SET:
        return {"city": "", "state": text.upper()}
    lowered = text.lower()
    if lowered in _STATE_ABBR:
        return {"city": "", "state": _STATE_ABBR[lowered]}
    m = re.match(r"^(.+?),\s*([A-Z]{2})$", text)
    if m:
        return {"city": m.group(1).strip(), "state": m.group(2)}
    return {"city": text, "state": ""}


def _match_count(html: str) -> Optional[int]:
    """'We found 191 matches' -> 191 (None when absent).

    Runs on tag-stripped text: both sites wrap the number in
    markup, so a raw-HTML regex misses it.
    """
    text = " ".join(_soup(html).get_text(" ", strip=True).split())
    m = re.search(r"found\s+([\d,]+)\s+match", text, re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1).replace(",", ""))


def _clean_name(text: str) -> str:
    """Strip leading '&' and whitespace from a registrant cell."""
    return re.sub(r"^\s*&\s*", "", (text or "").strip())


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_FIRST_NAME_STOPWORDS = {
    "the", "a", "an", "and", "registry", "registries", "wedding",
    "baby", "shower", "gift", "gifts", "due", "date", "location",
    "welcome", "our", "join", "celebrate", "celebration", "event",
    "home", "search", "find", "knot", "bump", "target", "amazon",
    "walmart", "crate", "pottery", "buybuy",
}
_LAST_NAME_STOPWORDS = {
    "registry", "registries", "wedding", "baby", "shower", "gift",
    "gifts", "date", "location", "event", "home", "search", "find",
    "knot", "bump", "target", "amazon", "walmart",
}
_NAME_TOKEN = r"[A-Z][A-Za-z'-]*"
_FULL_NAME = rf"{_NAME_TOKEN}(?:\s+[A-Z]\.?)?\s+{_NAME_TOKEN}"


def _iso_date_any(raw: str) -> Optional[str]:
    """Parse numeric, ISO, or 'Month D, YYYY' dates to ISO form."""
    text = (raw or "").strip()
    numeric = _iso_date(text)
    if numeric:
        return numeric
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", text)
    if m:
        year, month, day = (int(part) for part in m.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
        return None
    m = re.match(
        r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,\s*(\d{4})$",
        text,
    )
    if m:
        month = _MONTHS.get(m.group(1).lower()[:3])
        day, year = int(m.group(2)), int(m.group(3))
        if month and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def _clean_person_name(text: str) -> str:
    """Normalize a candidate person name from registry page text."""
    cleaned = _clean_name(text)
    cleaned = re.sub(r"['’]s\b", "", cleaned)
    tokens = re.findall(r"[A-Za-z][A-Za-z'-]*", cleaned)
    if len(tokens) > 3:
        tokens = [tokens[0], tokens[-1]]
    return " ".join(tokens)


def _valid_person_name(name: str) -> bool:
    """True when a candidate looks like a person name, not page chrome."""
    tokens = re.findall(r"[A-Za-z][A-Za-z'-]*", name or "")
    if len(tokens) < 2:
        return False
    lowered = [token.lower() for token in tokens]
    if lowered[0] in _FIRST_NAME_STOPWORDS:
        return False
    if lowered[-1] in _LAST_NAME_STOPWORDS:
        return False
    return not any(
        token in {"registry", "wedding", "baby", "shower"}
        for token in lowered
    )


def _name_pairs(text: str) -> List[Tuple[str, str]]:
    """Couple-name pairs ('A B & C D', 'A & C D') found in text."""
    pairs: List[Tuple[str, str]] = []
    seen = set()

    def _add(first: str, second: str) -> None:
        first = _clean_person_name(first)
        second = _clean_person_name(second)
        if not (_valid_person_name(first) and _valid_person_name(second)):
            return
        key = (first.lower(), second.lower())
        if key not in seen:
            seen.add(key)
            pairs.append((first, second))

    for match in re.finditer(
        rf"\b({_FULL_NAME})\s*(?:&|and)\s*({_FULL_NAME})\b", text or ""
    ):
        _add(match.group(1), match.group(2))
    for match in re.finditer(
        rf"\b({_NAME_TOKEN})\s*(?:&|and)\s*({_NAME_TOKEN})\s+({_NAME_TOKEN})\b",
        text or "",
    ):
        _add(
            f"{match.group(1)} {match.group(3)}",
            f"{match.group(2)} {match.group(3)}",
        )
    return pairs


def _single_names(text: str) -> List[str]:
    """Single registrant names from 'X Y Registry' style text."""
    names: List[str] = []
    patterns = [
        rf"\b({_FULL_NAME})(?:['’]s)?\s+(?:baby\s+)?registry\b",
        rf"(?i:registry\s+for)\s+({_FULL_NAME})\b",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text or ""):
            name = _clean_person_name(match.group(1))
            if _valid_person_name(name) and name not in names:
                names.append(name)
    return names


def _name_in_text(name: str, text: str) -> bool:
    """True when a known name appears as a phrase in page text."""
    if not name:
        return False
    return bool(
        re.search(rf"\b{re.escape(name.lower())}\b", (text or "").lower())
    )


def _extract_registry_names(
    priority_text: str,
    full_text: str,
    subject_names: List[str],
    known_partners: List[str],
) -> Tuple[str, str]:
    """Registrant/co-registrant names from a registry detail page.

    Heading/title text is preferred. A pair naming the subject
    wins over an unrelated pair elsewhere on the page; known
    subject/partner phrases are the fallback when the page does
    not render a clean couple heading.
    """
    scored_pairs: List[Tuple[int, str, str]] = []
    for priority, text in ((1, priority_text), (0, full_text)):
        for first, second in _name_pairs(text):
            score = priority
            if pv.name_agreement(subject_names, [first]) != "none":
                score += 4
            if pv.name_agreement(subject_names, [second]) != "none":
                score += 4
            if pv.name_agreement(known_partners, [first]) != "none":
                score += 2
            if pv.name_agreement(known_partners, [second]) != "none":
                score += 2
            scored_pairs.append((score, first, second))
    agreeing = [pair for pair in scored_pairs if pair[0] >= 4]
    if agreeing:
        _score, first, second = max(agreeing, key=lambda pair: pair[0])
        return first, second

    subject = next(
        (name for name in subject_names if _name_in_text(name, full_text)),
        "",
    )
    if subject:
        partner = next(
            (
                name for name in known_partners
                if _name_in_text(name, full_text)
            ),
            "",
        )
        return subject, partner

    if scored_pairs:
        _score, first, second = max(scored_pairs, key=lambda pair: pair[0])
        return first, second

    singles: List[Tuple[int, str]] = []
    for priority, text in ((1, priority_text), (0, full_text)):
        for name in _single_names(text):
            score = priority
            if pv.name_agreement(subject_names, [name]) != "none":
                score += 4
            singles.append((score, name))
    if singles:
        _score, name = max(singles, key=lambda item: item[0])
        return name, ""
    return "", ""


def _extract_event_date(text: str) -> Tuple[Optional[str], str]:
    """Best event date from detail text, keyword-context ranked."""
    candidates: List[Tuple[int, int, Optional[str], str]] = []
    patterns = [
        r"\b\d{1,2}[-/]\d{1,2}[-/]\d{4}\b",
        r"\b\d{4}-\d{1,2}-\d{1,2}\b",
        r"\b(?:January|February|March|April|May|June|July|August|"
        r"September|October|November|December|Jan\.?|Feb\.?|Mar\.?|"
        r"Apr\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Sept\.?|Oct\.?|Nov\.?|"
        r"Dec\.?)\s+\d{1,2}(?:st|nd|rd|th)?,\s*\d{4}\b",
    ]
    keywords = (
        "wedding", "due", "event", "shower", "date", "celebration",
        "married", "arrival",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text or "", re.IGNORECASE):
            raw = match.group(0)
            iso = _iso_date_any(raw)
            if not iso:
                continue
            context = (text or "")[
                max(0, match.start() - 80):match.end() + 80
            ].lower()
            score = sum(1 for word in keywords if word in context)
            candidates.append((score, -match.start(), iso, raw))
    if not candidates:
        return None, ""
    _score, _neg_start, iso, raw = max(candidates)
    return iso, raw


def _extract_location(
    text: str,
    subject_cities: List[str],
    subject_states: List[str],
) -> Dict[str, str]:
    """City/state from detail text: explicit, then subject phrases."""
    for match in re.finditer(
        r"\b([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,3}),\s*([A-Z]{2})\b",
        text or "",
    ):
        city, state = match.group(1).strip(), match.group(2)
        if state in _ABBR_SET and city.lower() not in _FIRST_NAME_STOPWORDS:
            return {
                "city": city, "state": state,
                "raw": f"{city}, {state}",
            }
    lowered = (text or "").lower()
    city_found = next(
        (city for city in subject_cities if _name_in_text(city, text)),
        "",
    )
    state_found = ""
    state_names = {abbr: name for name, abbr in _STATE_ABBR.items()}
    for abbr in subject_states:
        abbr = (abbr or "").upper()
        state_name = state_names.get(abbr, "")
        if state_name and _name_in_text(state_name, text):
            state_found = abbr
            break
        if city_found and re.search(
            rf"{re.escape(city_found)}\s*,\s*{abbr}\b",
            text or "", re.IGNORECASE,
        ):
            state_found = abbr
            break
    if not state_found:
        for state_name, abbr in _STATE_ABBR.items():
            if re.search(rf"\b{re.escape(state_name)}\b", lowered):
                state_found = abbr
                break
    raw = ", ".join(part for part in (city_found, state_found) if part)
    return {"city": city_found, "state": state_found, "raw": raw}


def parse_registry_detail_html(
    html: str,
    direct_url: str,
    subject_names: Optional[List[str]] = None,
    subject_cities: Optional[List[str]] = None,
    subject_states: Optional[List[str]] = None,
    known_partners: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Parse one direct-fetched registry detail page.

    Detail pages are retailer/Knot/Bump pages rather than the
    finder tables, so names, event date, and location are read
    from headings/title/body text. The result carries the same
    fields as a search result and still goes through
    ``corroborate_registry`` before anything fans out.
    """
    soup = _soup(html)
    priority_parts: List[str] = []
    if soup.title:
        priority_parts.append(soup.title.get_text(" ", strip=True))
    meta = soup.find("meta", attrs={"property": "og:title"})
    if meta and meta.get("content"):
        priority_parts.append(str(meta["content"]))
    for tag in soup.find_all(["h1", "h2", "h3"]):
        priority_parts.append(tag.get_text(" ", strip=True))
    priority_text = " ".join(part for part in priority_parts if part)
    full_text = " ".join(soup.get_text(" ", strip=True).split())
    registrant, co_registrant = _extract_registry_names(
        priority_text, full_text,
        subject_names or [], known_partners or [],
    )
    event_date, event_raw = _extract_event_date(
        f"{priority_text} {full_text}"
    )
    location = _extract_location(
        full_text, subject_cities or [], subject_states or []
    )
    host = urlparse(direct_url or "").netloc.lower()
    lowered = f"{direct_url} {full_text}".lower()
    if "thebump" in host:
        source, registry_type = "thebump", "baby"
    elif "theknot" in host:
        source, registry_type = "theknot", "wedding"
    elif any(word in lowered for word in ("baby", "due date", "shower")):
        source, registry_type = "registry", "baby"
    elif "wedding" in lowered or "married" in lowered:
        source, registry_type = "registry", "wedding"
    else:
        source, registry_type = "registry", "gift"
    return {
        "source": source,
        "registry_type": registry_type,
        "registrant": registrant,
        "co_registrant": co_registrant,
        "event_date": event_date,
        "event_date_raw": event_raw,
        "location_raw": location["raw"],
        "location_city": location["city"],
        "location_state": location["state"],
        "registry_url": direct_url,
        "record_url": direct_url,
        "website_url": "",
    }


def _verification_for_registry(
    registry: Dict[str, Any], verdict: Dict[str, Any]
) -> Dict[str, Any]:
    """Verification block in the shape enrichers/leads docs consume."""
    verified = bool(verdict.get("verified"))
    reasons = [str(r) for r in verdict.get("reasons") or []]
    name_agreement = "exact" if registry.get("subject_role") else "none"
    verdict_obj: Dict[str, Any] = {
        "verified": verified,
        "name_agreement": name_agreement,
        "tier": None,
        "score": 1.0 if verified else 0.0,
        "corroborators": reasons if verified else [],
        "anchors_matched": reasons if verified else [],
        "anchors_contradicted": [] if verified else reasons,
        "anchors_unchecked": [],
        "rejects": [] if verified else reasons,
        "reasons": reasons,
    }
    lead_name = " & ".join(
        name for name in (
            registry.get("registrant"), registry.get("co_registrant")
        ) if name
    ) or "direct registry"
    return {
        "verified": verified,
        "ambiguous": False,
        "chosen_verdict": verdict_obj if verified else None,
        "detail_verdict": verdict_obj,
        "candidate_verdicts": [verdict_obj],
        "leads": [{
            "name": lead_name,
            "age": None,
            "city": registry.get("location_city"),
            "state": registry.get("location_state"),
            "verdict": verdict_obj,
        }],
    }


def _direct_fetch_registry(
    result: Dict[str, Any],
    direct_url: str,
    subject_names: List[str],
    subject_cities: List[str],
    subject_states: List[str],
    known_partners: List[str],
) -> Dict[str, Any]:
    """Fetch a stored registry URL directly; corroborate, never search."""
    result.update({
        "direct_fetch": True,
        "direct_url": direct_url,
        "record_url": direct_url,
    })
    try:
        html = _fetch_cdp(direct_url, timeout_ms=45000, detail=True)
    except Exception as exc:  # noqa: BLE001 - direct fetch must not raise
        html = None
        result["source_errors"]["direct"] = str(exc)
    if not html or _is_interstitial(html):
        reason = (
            "direct registry fetch failed"
            if not html else
            "bot-check page did not clear in the real browser"
        )
        verdict = {
            "verified": False, "fetch_failed": True, "reasons": [reason],
        }
        result["direct_verdict"] = verdict
        result["verification"] = _verification_for_registry({}, verdict)
        result["error"] = reason
        return result

    registry = parse_registry_detail_html(
        html, direct_url, subject_names, subject_cities,
        subject_states, known_partners,
    )
    if not (registry.get("registrant") or registry.get("co_registrant")):
        verdict = {
            "verified": False, "fetch_failed": False,
            "reasons": [
                "direct-fetched registry page did not name a registrant"
            ],
        }
        result["direct_verdict"] = verdict
        result["verification"] = _verification_for_registry(registry, verdict)
        return result

    corroborate_registry(
        registry, subject_names, subject_cities,
        subject_states, known_partners,
    )
    verified = bool(registry.get("corroborated"))
    verdict = {
        "verified": verified, "fetch_failed": False,
        "reasons": list(registry.get("corroboration_reasons") or []),
    }
    result["registries"] = [registry]
    result["knot_count"] = 1 if registry.get("source") == "theknot" else 0
    result["bump_count"] = 1 if registry.get("source") == "thebump" else 0
    result["direct_verdict"] = verdict
    result["verification"] = _verification_for_registry(registry, verdict)
    return result


def parse_knot_html(html: str) -> List[Dict[str, Any]]:
    """Parse The Knot couplesearch results table."""
    soup = _soup(html)
    registries: List[Dict[str, Any]] = []
    for row in soup.find_all("tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) < 5:
            continue
        cell_text = [c.get_text(" ", strip=True) for c in cells]
        if cell_text[0].lower().startswith("registrant"):
            continue  # header row
        registrant = _clean_name(cell_text[0])
        co_registrant = _clean_name(cell_text[1]) if len(cell_text) > 1 else ""
        # The Knot's registrant cell can carry the couple display
        # ("Ilarie Ionescu & Emily Smith"); keep only the primary.
        if co_registrant and registrant.endswith(f"& {co_registrant}"):
            registrant = registrant[: -len(f"& {co_registrant}")].strip()
        if " & " in registrant and not co_registrant:
            registrant, _, co_registrant = registrant.partition(" & ")
            registrant = registrant.strip()
            co_registrant = co_registrant.strip()
        if not registrant:
            continue
        date_raw = ""
        location_raw = ""
        for text in cell_text:
            m = re.search(r"(\d{1,2}-\d{1,2}-\d{4})", text)
            if m and not date_raw:
                date_raw = m.group(1)
        # Location is the cell after the date cell (or 4th cell).
        if len(cell_text) > 3:
            location_raw = cell_text[3]
            if re.search(r"\d{1,2}-\d{1,2}-\d{4}", location_raw):
                location_raw = cell_text[4] if len(cell_text) > 4 else ""
        website_url = ""
        registry_url = ""
        for a in row.find_all("a", href=True):
            label = a.get_text(" ", strip=True).lower()
            href = a["href"]
            if "registry" in label:
                registry_url = href
            elif "website" in label:
                website_url = href
        loc = _location_parts(location_raw)
        registries.append({
            "source": "theknot",
            "registry_type": "wedding",
            "registrant": registrant,
            "co_registrant": co_registrant,
            "event_date": _iso_date(date_raw),
            "event_date_raw": date_raw,
            "location_raw": location_raw,
            "location_city": loc["city"],
            "location_state": loc["state"],
            "registry_url": registry_url,
            "website_url": website_url,
        })
    return registries


def parse_bump_html(html: str) -> List[Dict[str, Any]]:
    """Parse The Bump babyregistrysearch results table."""
    soup = _soup(html)
    registries: List[Dict[str, Any]] = []
    for row in soup.find_all("tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) < 4:
            continue
        cell_text = [c.get_text(" ", strip=True) for c in cells]
        if cell_text[0].lower().startswith("registrant"):
            continue
        registrant = _clean_name(cell_text[0])
        if not registrant:
            continue
        co_registrant = _clean_name(cell_text[1]) if len(cell_text) > 1 else ""
        if co_registrant == "-":
            co_registrant = ""
        date_raw = ""
        location_raw = ""
        for text in cell_text:
            m = re.search(r"(\d{1,2}/\d{1,2}/\d{4})", text)
            if m and not date_raw:
                date_raw = m.group(1)
        if len(cell_text) > 3:
            location_raw = cell_text[3]
            if re.search(r"\d{1,2}/\d{1,2}/\d{4}", location_raw):
                location_raw = cell_text[4] if len(cell_text) > 4 else ""
        registry_url = ""
        for a in row.find_all("a", href=True):
            if "registry" in a.get_text(" ", strip=True).lower():
                registry_url = a["href"]
                if registry_url.startswith("/"):
                    registry_url = BUMP_BASE + registry_url
                break
        loc = _location_parts(location_raw)
        registries.append({
            "source": "thebump",
            "registry_type": "baby",
            "registrant": registrant,
            "co_registrant": co_registrant,
            "event_date": _iso_date(date_raw),
            "event_date_raw": date_raw,
            "location_raw": location_raw,
            "location_city": loc["city"],
            "location_state": loc["state"],
            "registry_url": registry_url,
            "website_url": "",
        })
    return registries


def _subject_names(
    first: str, last: str, subject_facts: Optional[Dict[str, Any]]
) -> List[str]:
    """All name forms the subject is known by (for agreement checks)."""
    facts = pv.SubjectFacts.from_dict(subject_facts or {})
    names = list(facts.subject_names())
    parts = pv.normalize_name_parts(first, last)
    for variant in parts["variants"]:
        if variant not in names:
            names.append(variant)
    return names


def corroborate_registry(
    registry: Dict[str, Any],
    subject_names: List[str],
    subject_cities: List[str],
    subject_states: List[str],
    known_partner_names: List[str],
) -> Dict[str, Any]:
    """Judge one registry against the subject; annotate in place.

    Corroboration requires name agreement (registrant or
    co-registrant agrees with a subject name form) PLUS at least
    one of: registry state matches a subject state, registry
    city matches a subject city, or the partner name matches a
    known relative/partner name. Sets ``corroborated``,
    ``corroboration_reasons``, ``subject_role``, and
    ``partner_name`` on the registry dict.
    """
    reasons: List[str] = []
    registrant = registry.get("registrant") or ""
    co_registrant = registry.get("co_registrant") or ""
    subject_role = ""
    partner_name = ""
    if registrant and pv.name_agreement(subject_names, [registrant]) != "none":
        subject_role = "registrant"
        partner_name = co_registrant
        reasons.append("subject is the registrant")
    elif co_registrant and pv.name_agreement(
        subject_names, [co_registrant]
    ) != "none":
        subject_role = "co-registrant"
        partner_name = registrant
        reasons.append("subject is the co-registrant")
    registry["subject_role"] = subject_role
    registry["partner_name"] = partner_name
    if not subject_role:
        registry["corroborated"] = False
        registry["corroboration_reasons"] = [
            "neither registrant nor co-registrant agrees with the "
            "subject name"
        ]
        return registry

    corroborated = False
    reg_state = (registry.get("location_state") or "").upper()
    reg_city = (registry.get("location_city") or "").strip().lower()
    states = {s.upper() for s in subject_states if s}
    cities = {c.strip().lower() for c in subject_cities if c}
    if reg_state and reg_state in states:
        corroborated = True
        reasons.append(f"registry state {reg_state} matches subject state")
    if reg_city and reg_city in cities:
        corroborated = True
        reasons.append(
            f"registry location {registry.get('location_city')} "
            "matches a subject city"
        )
    if partner_name and known_partner_names:
        if pv.name_agreement(known_partner_names, [partner_name]) != "none":
            corroborated = True
            reasons.append(
                f"partner {partner_name} matches a known "
                "relative/partner name"
            )
    if not corroborated:
        reasons.append(
            "name agrees but no city/state or partner corroboration "
            "(possible namesake)"
        )
    registry["corroborated"] = corroborated
    registry["corroboration_reasons"] = reasons
    return registry


def _is_interstitial(html: str) -> bool:
    """True when a Cloudflare-style check page was served."""
    lowered = (html or "").lower()
    return (
        "just a moment" in lowered
        or "enable javascript and cookies" in lowered
        or "checking your browser" in lowered
    )


def _page_content(page: Any, attempts: int = 5) -> str:
    """Read page HTML, retrying through navigation races."""
    last_exc: Optional[Exception] = None
    for _ in range(attempts):
        try:
            return page.content()
        except Exception as exc:  # noqa: BLE001 - navigation race, retry
            last_exc = exc
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001
                page.wait_for_timeout(1000)
    raise last_exc  # type: ignore[misc]


def _fetch_cdp(
    url: str, timeout_ms: int = 60000, detail: bool = False
) -> Optional[str]:
    """Fetch a registry page via Mat's real Chrome; tab closed after.

    Search pages wait for the results table (or the "matches"
    count); detail pages wait for rendered body text. Both poll
    through any bot-check page rather than using a fixed delay.
    """
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        logger.warning("chrome_cdp unavailable: %s", exc)
        return None
    with ChromeSession() as browser:
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            waited = 0
            html = ""
            while waited < timeout_ms:
                page.wait_for_timeout(3000)
                waited += 3000
                html = _page_content(page)
                if _is_interstitial(html):
                    continue
                if detail:
                    text_len = len(
                        " ".join(
                            _soup(html).get_text(" ", strip=True).split()
                        )
                    )
                    if text_len > 200:
                        break
                elif "matches" in html.lower() or "<table" in html.lower():
                    break
            page.wait_for_timeout(1500)
            return _page_content(page)
        finally:
            page.close()


def search_registries(
    first: str,
    last: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
    direct_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Search The Knot + The Bump registries for a person.

    With ``direct_url`` (a stored registry record URL) the
    finder searches are skipped: that page is fetched directly
    and still corroborated against the subject before it may
    fan out. Returns every result with a deterministic
    corroboration verdict. Only corroborated registries may fan
    out; the rest are namesake leads for a review Document.

    Returns:
        Dict with registries (annotated), counts per source,
        search URLs, per-source errors, and error. Never raises.
    """
    parts = pv.normalize_name_parts(first, last)
    first = parts["first"] or (first or "").strip()
    last = parts["last"] or (last or "").strip()
    knot_url = (
        f"{KNOT_BASE}/registry/couplesearch"
        f"?firstName={quote(first)}&lastName={quote(last)}"
    )
    bump_url = (
        f"{BUMP_BASE}/babyregistrysearch"
        f"?firstName={quote(first)}&lastName={quote(last)}"
    )
    result: Dict[str, Any] = {
        "registries": [],
        "knot_count": None,
        "bump_count": None,
        "knot_search_url": knot_url,
        "bump_search_url": bump_url,
        "source_errors": {},
        "error": None,
        "name_parts": parts,
        "direct_fetch": bool(direct_url),
        "direct_url": direct_url,
        "record_url": direct_url,
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result

    facts = pv.SubjectFacts.from_dict(subject_facts or {})
    subject_names = _subject_names(first, last, subject_facts)
    subject_cities = list(facts.cities or [])
    if city and city not in subject_cities:
        subject_cities.append(city)
    subject_states = list(facts.states or [])
    if state and state not in subject_states:
        subject_states.append(state)
    known_partners = list(facts.relative_names or [])

    if direct_url:
        return _direct_fetch_registry(
            result, direct_url, subject_names, subject_cities,
            subject_states, known_partners,
        )

    registries: List[Dict[str, Any]] = []
    # Track J: search per surname variant — a wedding registry
    # sits under the married name, a baby registry under either.
    # Pool, annotate the producing surname, dedupe by record
    # URL, then corroborate once.
    forms = pv.search_name_forms(first, last, subject_facts)
    result["searched_names"] = [
        {
            "surname": form["surname"],
            "full_name": form["full_name"],
            "source": form["source"],
        }
        for form in forms
    ]
    seen_registries: set = set()

    def _absorb(found: List[Dict[str, Any]], form: Dict[str, Any]) -> None:
        for registry in found:
            key = str(
                registry.get("record_url")
                or registry.get("url")
                or registry.get("detail_url")
                or ""
            )
            if key and key in seen_registries:
                continue
            if key:
                seen_registries.add(key)
            registry["searched_surname"] = form["surname"]
            registry["variant_source"] = form["source"]
            registries.append(registry)

    for form in forms:
        form_knot_url = (
            f"{KNOT_BASE}/registry/couplesearch"
            f"?firstName={quote(form['first'])}&lastName={quote(form['last'])}"
        )
        form_bump_url = (
            f"{BUMP_BASE}/babyregistrysearch"
            f"?firstName={quote(form['first'])}&lastName={quote(form['last'])}"
        )
        try:
            knot_html = _fetch_cdp(form_knot_url)
        except Exception as exc:  # noqa: BLE001
            knot_html = None
            result["source_errors"]["theknot"] = str(exc)
        if knot_html:
            if _is_interstitial(knot_html):
                result["source_errors"]["theknot"] = (
                    "bot-check page did not clear in the real browser"
                )
            else:
                count = _match_count(knot_html)
                if result["knot_count"] is None:
                    result["knot_count"] = count
                _absorb(parse_knot_html(knot_html), form)
        elif "theknot" not in result["source_errors"]:
            result["source_errors"]["theknot"] = "page fetch failed"

        try:
            bump_html = _fetch_cdp(form_bump_url)
        except Exception as exc:  # noqa: BLE001
            bump_html = None
            result["source_errors"]["thebump"] = str(exc)
        if bump_html:
            if _is_interstitial(bump_html):
                result["source_errors"]["thebump"] = (
                    "bot-check page did not clear in the real browser"
                )
            else:
                count = _match_count(bump_html)
                if result["bump_count"] is None:
                    result["bump_count"] = count
                _absorb(parse_bump_html(bump_html), form)
        elif "thebump" not in result["source_errors"]:
            result["source_errors"]["thebump"] = "page fetch failed"

    for registry in registries:
        corroborate_registry(
            registry, subject_names, subject_cities,
            subject_states, known_partners,
        )
    registries.sort(
        key=lambda r: (not r.get("corroborated"), r.get("event_date") or "")
    )
    result["registries"] = registries
    if result["source_errors"] and not registries:
        result["error"] = "; ".join(
            f"{k}: {v}" for k, v in result["source_errors"].items()
        )
    return result
