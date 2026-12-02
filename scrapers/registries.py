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
from typing import Any, Dict, List, Optional
from urllib.parse import quote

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


def _fetch_cdp(url: str, timeout_ms: int = 60000) -> Optional[str]:
    """Fetch a registry page via Mat's real Chrome; tab closed after.

    Waits for the results table (or the "matches" count) rather
    than a fixed delay, polling through any bot-check page.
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
                if "matches" in html.lower() or "<table" in html.lower():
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
) -> Dict[str, Any]:
    """Search The Knot + The Bump registries for a person.

    Returns every result with a deterministic corroboration
    verdict. Only corroborated registries may fan out; the rest
    are namesake leads for a review Document.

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

    registries: List[Dict[str, Any]] = []
    try:
        knot_html = _fetch_cdp(knot_url)
    except Exception as exc:  # noqa: BLE001
        knot_html = None
        result["source_errors"]["theknot"] = str(exc)
    if knot_html:
        if _is_interstitial(knot_html):
            result["source_errors"]["theknot"] = (
                "bot-check page did not clear in the real browser"
            )
        else:
            result["knot_count"] = _match_count(knot_html)
            registries.extend(parse_knot_html(knot_html))
    elif "theknot" not in result["source_errors"]:
        result["source_errors"]["theknot"] = "page fetch failed"

    try:
        bump_html = _fetch_cdp(bump_url)
    except Exception as exc:  # noqa: BLE001
        bump_html = None
        result["source_errors"]["thebump"] = str(exc)
    if bump_html:
        if _is_interstitial(bump_html):
            result["source_errors"]["thebump"] = (
                "bot-check page did not clear in the real browser"
            )
        else:
            result["bump_count"] = _match_count(bump_html)
            registries.extend(parse_bump_html(bump_html))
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
