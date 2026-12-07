"""AnyWho people search (T82).

Drives anywho.com from Mat's real Chrome via CDP. Search results
live at /people/{first+last}[/{state-slug}/{city-slug}] as report
cards; each card's View Details link opens a profile page with
phone prefixes + carriers, masked emails, address history with
year ranges, relatives with ages, and online-presence data.

Candidates pass a deterministic identity-verification gate
(person_verification.py): name agreement plus at least one
corroborating fact (age/birth year, known city, identifier
corroboration, relative or street overlap) is required before any
detail page is fetched, and the detail data is re-verified before
the candidate is returned as chosen. Unverified or ambiguous
candidates are reported with their verdicts, never chosen.
Free-tier masking is recorded as partial data: phone prefixes with
carrier and city, emails as first-letter + domain, addresses
without house numbers — completions are never fabricated.

Surname-variant pooling (Track J): every known surname variant
(primary + alternate surnames from the subject facts) is searched
with the same city/state URL, each candidate is annotated with
the surname that produced it (``searched_surname`` /
``variant_source``), candidates are pooled and deduped, and one
verification pass over the pool decides identity — records filed
under a maiden/married name are found instead of missed, at the
same gate strength.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import partial_identifiers as pi
import person_verification as pv

logger = logging.getLogger(__name__)

BASE = "https://www.anywho.com"
_STATE_NAMES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas",
    "CA": "california", "CO": "colorado", "CT": "connecticut",
    "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii",
    "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa",
    "KS": "kansas", "KY": "kentucky", "LA": "louisiana", "ME": "maine",
    "MD": "maryland", "MA": "massachusetts", "MI": "michigan",
    "MN": "minnesota", "MS": "mississippi", "MO": "missouri",
    "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new+hampshire", "NJ": "new+jersey", "NM": "new+mexico",
    "NY": "new+york", "NC": "north+carolina", "ND": "north+dakota",
    "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode+island", "SC": "south+carolina", "SD": "south+dakota",
    "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont",
    "VA": "virginia", "WA": "washington", "WV": "west+virginia",
    "WI": "wisconsin", "WY": "wyoming", "DC": "district+of+columbia",
}


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    return [s.strip() for s in el.get_text("|", strip=True).split("|") if s.strip()]


def _parse_address_text(text: str) -> Dict[str, Any]:
    """Parse 'S Bell St, Lot , Sullivan, IN' style partial addresses."""
    text = re.sub(r"\s+", " ", text or "").strip(" ,")
    m = re.match(r"^(.*?),\s*([^,]+),\s*([A-Z]{2})(?:,?\s*(\d{5}))?$", text)
    if not m:
        return {"street": text, "city": "", "state": "", "zip": "", "partial": True}
    return {
        "street": m.group(1).strip(" ,"),
        "city": m.group(2).strip(),
        "state": m.group(3),
        "zip": m.group(4) or "",
        "partial": True,
    }


def _card_root(link: Any) -> Any:
    """Climb from a detail link to its report-card container."""
    el = link
    while el.parent is not None:
        parent = el.parent
        hrefs = {
            a.get("href")
            for a in parent.find_all("a", href=re.compile(r"/a\d+"))
        }
        if len(hrefs) > 1:
            break
        el = parent
        if "lives in" in el.get_text(" ", strip=True).lower():
            return el
    return el


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Parse AnyWho report cards from a results page."""
    soup = _soup(html)
    candidates: List[Dict[str, Any]] = []
    seen_urls = set()
    for link in soup.find_all("a", href=re.compile(r"/people/[^\"']+/a\d+")):
        href = link.get("href") or ""
        if href in seen_urls:
            continue
        seen_urls.add(href)
        card = _card_root(link)
        segments = _segments(card)
        text = " ".join(segments)
        cand: Dict[str, Any] = {
            "name": "", "age": None, "aliases": [],
            "detail_url": href if href.startswith("http") else BASE + href,
            "lives_in": None, "previous": [], "phone_prefixes": [],
            "related": [], "counts": {},
        }
        cand["record_url"] = cand["detail_url"]
        # Segment-wise header: [Name] [,] [Age NN] [View Details] [AKA:] ...
        for idx, seg in enumerate(segments):
            age_m = re.match(r"^Age\s+(\d+)$", seg)
            if age_m:
                cand["age"] = int(age_m.group(1))
                name_parts = [
                    s for s in segments[:idx] if s not in (",", "View Details")
                ]
                cand["name"] = " ".join(name_parts).strip(" ,")
                break
        if not cand["name"]:
            m = re.search(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){1,3}),\s*Age\s+(\d+)", text)
            if m:
                cand["name"] = m.group(1).strip()
                cand["age"] = int(m.group(2))
        upper = text.upper()
        m = re.search(r"AKA:\s*(.+?)\s+LIVES IN:", upper)
        if m:
            cand["aliases"] = [
                a.strip().title() if a.isupper() else a.strip()
                for a in m.group(1).split("•") if a.strip()
            ]
            # Restore original casing from the segment text.
            raw = re.search(r"AKA:\s*(.+?)\s+Lives in:", text, re.IGNORECASE)
            if raw:
                cand["aliases"] = [a.strip() for a in raw.group(1).split("•") if a.strip()]
        m = re.search(r"LIVES IN:\s*(.+?)\s+USED TO LIVE IN:", upper)
        if m:
            raw = re.search(r"Lives in:\s*(.+?)\s+Used to live in:", text, re.IGNORECASE)
            cand["lives_in"] = _parse_address_text(raw.group(1) if raw else m.group(1))
        m = re.search(r"USED TO LIVE IN:\s*(.+?)\s+PHONE NUMBER", upper)
        if m:
            raw = re.search(r"Used to live in:\s*(.+?)\s+Phone number", text, re.IGNORECASE)
            source = raw.group(1) if raw else m.group(1)
            cand["previous"] = [
                _parse_address_text(p) for p in source.split("•")
                if p.strip() and "more" not in p.lower()
            ]
        m = re.search(r"PHONE NUMBER\(S\):\s*(.+?)\s+MAY BE RELATED TO:", upper)
        if m:
            cand["phone_prefixes"] = re.findall(r"\(\d{3}\)\s*\d{3}-", m.group(1))
            cand["partial_phones"] = [
                p for p in (
                    pi.parse_partial_phone(prefix)
                    for prefix in cand["phone_prefixes"]
                ) if p
            ]
        m = re.search(r"MAY BE RELATED TO:\s*(.+?)\s+PHONE NUMBERS \(", upper)
        if m:
            raw = re.search(r"May be related to:\s*(.+?)\s+Phone Numbers \(", text, re.IGNORECASE)
            source = raw.group(1) if raw else m.group(1)
            cand["related"] = [r.strip() for r in source.split("•") if r.strip()]
        for label in ("Phone Numbers", "Addresses", "Email Addresses",
                      "Social Profiles", "Relatives"):
            cm = re.search(rf"{label} \((\d+)\)", text)
            if cm:
                cand["counts"][label.lower()] = int(cm.group(1))
        if cand["name"]:
            candidates.append(cand)
    return candidates


def parse_detail_html(html: str) -> Dict[str, Any]:
    """Parse an AnyWho profile detail page."""
    soup = _soup(html)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    out: Dict[str, Any] = {
        "name": "", "age": None, "aliases": [], "phones": [],
        "masked_emails": [], "addresses": [], "relatives": [],
        "online_presence": "", "legal_records": None,
    }
    m = re.search(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){1,3})\s*,\s*(\d{1,3})\s+Aka:", text)
    if m:
        out["age"] = int(m.group(2))
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    tm = re.match(r"^(.+?),\s*.+\|\s*Anywho", title)
    if tm:
        out["name"] = tm.group(1).strip()
    elif m:
        out["name"] = m.group(1).strip()
    m = re.search(r"Aka:\s*(.+?)\s+Background Check", text)
    if m:
        out["aliases"] = [
            a.strip() for a in re.split(r"\s+or\s+|•", m.group(1)) if a.strip()
        ]

    # Phones: "(812) 251- Terre Haute, IN • AT&T"
    phone_section = ""
    m = re.search(r"Phone Numbers \(\d+\)(.+?)Email Contacts", text)
    if m:
        phone_section = m.group(1)
    for pm in re.finditer(r"\((\d{3})\)\s*(\d{3})-\s*([^•]+?)•\s*([^()]+?)(?=\(\d{3}\)|View|Email|$)", phone_section):
        out["phones"].append({
            "prefix": f"({pm.group(1)}) {pm.group(2)}-",
            "city_state": pm.group(3).strip(),
            "carrier": pm.group(4).strip(),
        })
    out["partial_phones"] = []
    for phone in out["phones"]:
        parsed = pi.parse_partial_phone(phone["prefix"])
        if parsed:
            parsed["carrier"] = phone["carrier"]
            parsed["city_state"] = phone["city_state"]
            out["partial_phones"].append(parsed)

    m = re.search(r"Email Contacts \(\d+\)(.+?)Address History", text)
    if m:
        for em in re.finditer(r"(\w)\s*@([\w.-]+)\s+(\w+)\s*•\s*(\d+)\s+Profiles?", m.group(1)):
            out["masked_emails"].append({
                "masked": f"{em.group(1)}@{em.group(2)}",
                "provider": em.group(3),
                "profiles": int(em.group(4)),
            })
    out["partial_emails"] = []
    for masked in out["masked_emails"]:
        parsed = pi.parse_partial_email(masked["masked"])
        if parsed:
            parsed["provider"] = masked["provider"]
            parsed["profiles"] = masked["profiles"]
            out["partial_emails"].append(parsed)

    # Address history: segment triples "Street" | "City, ST" | "YYYY-YYYY".
    addr_h2 = soup.find("h2", string=lambda s: s and "Address History" in s)
    if addr_h2 is not None:
        section = addr_h2.parent
        for _ in range(4):
            if section is None or len(section.get_text(" ", strip=True)) > 400:
                break
            section = section.parent
        if section is not None:
            segs = _segments(section)
            city_re = re.compile(r"^(.+?),\s*([A-Z]{2})$")
            years_re = re.compile(r"^(\d{4})-(\d{4})$")
            skip = {
                "current address", "residents", "past addresses", "neighbors",
                "view address history",
            }
            i = 0
            while i < len(segs):
                cm = city_re.match(segs[i])
                if cm and i > 0:
                    street = segs[i - 1]
                    if street.lower() not in skip and not street.startswith("Address History"):
                        valid_from = valid_until = None
                        residence_type = ""
                        j = i + 1
                        if j < len(segs) and segs[j] == "•":
                            j += 1
                        if j < len(segs):
                            ym = years_re.match(segs[j])
                            if ym:
                                valid_from, valid_until = ym.group(1), ym.group(2)
                                j += 1
                        if j < len(segs) and "lived here" in segs[j] or (j < len(segs) and "resided here" in segs[j]):
                            tm = re.search(r"in this (.+?) from", segs[j])
                            if tm:
                                residence_type = tm.group(1)
                        out["addresses"].append({
                            "street": street.strip(" ,"),
                            "city": cm.group(1).strip(),
                            "state": cm.group(2),
                            "zip": "",
                            "partial": True,
                            "valid_from": valid_from,
                            "valid_until": valid_until,
                            "residence_type": residence_type,
                        })
                i += 1

    for h3 in soup.find_all("h3"):
        label = h3.get_text(" ", strip=True)
        if label.startswith("Relative data result:"):
            name = label.split(":", 1)[1].strip()
            block = h3.parent.get_text(" ", strip=True) if h3.parent else ""
            age_m = re.search(r"Age\s+(\d+)", block)
            out["relatives"].append({
                "name": name,
                "age": int(age_m.group(1)) if age_m else None,
            })
    # Fill relative ages from the POSSIBLE RELATIVES summary line.
    m = re.search(r"POSSIBLE RELATIVES:\s*(.+?)\s+ONLINE PROFILES:", text)
    summary_ages: Dict[str, int] = {}
    if m:
        for rm in re.finditer(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+)+),\s*Age\s+(\d+)", m.group(1)):
            summary_ages[rm.group(1).strip().lower()] = int(rm.group(2))
    for rel in out["relatives"]:
        if rel.get("age") is None:
            rel["age"] = summary_ages.get(rel["name"].lower())
    if not out["relatives"]:
        out["relatives"] = [
            {"name": name.title(), "age": age}
            for name, age in summary_ages.items()
        ]

    m = re.search(r"Online Presence(.+?)Family Records", text)
    if m:
        out["online_presence"] = m.group(1).strip()[:600]
    m = re.search(r"Legal Records \((\d+)\)", text)
    if m:
        out["legal_records"] = int(m.group(1))
    return out


def _facts_from_args(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> pv.SubjectFacts:
    """Subject facts from an explicit dict or the legacy search args."""
    parts = pv.normalize_name_parts(first, last)
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        facts.first = facts.first or parts["first"] or first
        facts.last = facts.last or parts["last"] or last
        if not facts.middle_names:
            facts.middle_names = [
                m.title() if len(m) > 1 else m.upper()
                for m in parts["middles"]
            ]
        return facts
    return pv.SubjectFacts.from_dict({
        "first": parts["first"] or first,
        "last": parts["last"] or last,
        "middle_names": [
            m.title() if len(m) > 1 else m.upper() for m in parts["middles"]
        ],
        "age": age,
        "cities": [city] if city else [],
        "states": [state] if state else [],
        "phones": known_phones or [],
        "emails": known_emails or [],
        "partial_phones": known_partial_phones or [],
        "partial_emails": known_partial_emails or [],
    })


def _verification_candidate(
    cand: Dict[str, Any], detail: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Adapt an AnyWho card (+ optional detail) to verifier fields."""
    detail = detail or {}
    cities: List[str] = []
    states: List[str] = []
    streets: List[str] = []
    places: List[Dict[str, Any]] = []
    address_dicts: List[Dict[str, Any]] = []

    def _add_address(addr: Optional[Dict[str, Any]]) -> None:
        if not addr:
            return
        city = str(addr["city"]) if addr.get("city") else None
        state = str(addr["state"]) if addr.get("state") else None
        street = str(addr["street"]) if addr.get("street") else None
        if city:
            cities.append(city)
        if state:
            states.append(state)
        if street:
            streets.append(street)
        if city or state:
            places.append({"city": city, "state": state})
        address_dicts.append({
            "street": street, "city": city, "state": state,
            "zip": addr.get("zip"),
        })

    _add_address(cand.get("lives_in"))
    for addr in cand.get("previous") or []:
        _add_address(addr)
    for addr in detail.get("addresses") or []:
        _add_address(addr)
    relatives = [str(r) for r in cand.get("related") or [] if r]
    for rel in detail.get("relatives") or []:
        if rel.get("name"):
            relatives.append(str(rel["name"]))
    return {
        "name": detail.get("name") or cand.get("name") or "",
        "aliases": list(cand.get("aliases") or [])
        + list(detail.get("aliases") or []),
        # Track J: the surname whose search produced this card;
        # the gate echoes it into the verdict for audit.
        "searched_surname": str(cand.get("searched_surname") or ""),
        "age": detail.get("age") if detail.get("age") is not None else cand.get("age"),
        "birth_year": None,
        "cities": cities,
        "states": states,
        "streets": streets,
        "places": places,
        "addresses": address_dicts,
        "phones": [],
        "emails": [],
        "partial_phones": list(cand.get("partial_phones") or [])
        + list(detail.get("partial_phones") or []),
        "partial_emails": list(cand.get("partial_emails") or [])
        + list(detail.get("partial_emails") or []),
        "relatives": relatives,
    }


def score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
) -> float:
    """Verification ranking score 0..1 for an AnyWho candidate.

    Delegates to person_verification: the score ranks candidates,
    but selection is rule-based (name agreement + corroboration),
    not threshold-based. Sets ``cand["partial_corroboration"]``
    and ``cand["verification"]`` for downstream reporting.
    """
    facts = _facts_from_args(
        first, last, age, city, state,
        known_phones, known_emails,
        known_partial_phones, known_partial_emails,
    )
    verdict = pv.verify_candidate(facts, _verification_candidate(cand))
    cand["verification"] = verdict
    cand["partial_corroboration"] = partial_corroboration(
        cand, known_phones, known_emails,
        known_partial_phones, known_partial_emails,
    )
    return verdict["score"]


def partial_corroboration(
    cand: Dict[str, Any],
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Corroboration of a candidate's masks against known identifiers.

    Checks candidate partials (card-level, plus detail-level when
    present) against known full values and stored partials.
    """
    detail = cand.get("detail") or {}
    cand_phones = list(cand.get("partial_phones") or []) + list(
        detail.get("partial_phones") or []
    )
    cand_emails = list(cand.get("partial_emails") or []) + list(
        detail.get("partial_emails") or []
    )
    facts = pv.SubjectFacts.from_dict({
        "phones": known_phones or [],
        "emails": known_emails or [],
        "partial_phones": known_partial_phones or [],
        "partial_emails": known_partial_emails or [],
    })
    return pv.partial_corroboration(cand_phones, cand_emails, facts)


def _is_interstitial(html: str) -> bool:
    """True when AnyWho served its Turnstile browser-check page."""
    lowered = (html or "").lower()
    return "checking your browser" in lowered or "sentinel:turnstile" in lowered


def _fetch_cdp(url: str, wait_ms: int = 5000, timeout_ms: int = 45000) -> Optional[str]:
    """Fetch an AnyWho page via Mat's real Chrome; tab closed after.

    AnyWho fronts searches with a Turnstile "Checking your browser"
    interstitial that usually auto-clears in a real browser after a
    few seconds. Poll until the interstitial is gone (bounded by
    timeout_ms) instead of returning the challenge page as if it
    were a zero-result search.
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
            page.wait_for_timeout(wait_ms)
            html = _page_content(page)
            waited = wait_ms
            while _is_interstitial(html) and waited < timeout_ms:
                page.wait_for_timeout(2000)
                waited += 2000
                html = _page_content(page)
            if not _is_interstitial(html):
                page.wait_for_timeout(1500)
                html = _page_content(page)
            return html
        finally:
            page.close()


def _page_content(page: Any, attempts: int = 5) -> str:
    """Read page HTML, retrying through navigation races.

    Playwright raises "Unable to retrieve content because the page
    is navigating" when content() lands mid-navigation. Wait for
    the page to settle and retry instead of failing the fetch.
    """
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


def _search_url(
    first: str,
    last: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> str:
    """AnyWho search URL for one name form (Mat's scheme).

    ``/people/{first}+{last}/{state-full}/{city+}`` — city and
    state ride in the request whenever known.
    """
    slug = f"{quote(first.lower())}+{quote(last.lower())}"
    url = f"{BASE}/people/{slug}"
    if state and _STATE_NAMES.get(state.upper()):
        url += f"/{_STATE_NAMES[state.upper()]}"
        if city:
            url += f"/{quote(city.lower().replace(' ', '+'), safe='+')}"
    return url


def _variant_search_forms(
    first: str,
    last: str,
    subject_facts: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Ordered surname forms to search (primary + variants).

    Wraps ``pv.search_name_forms`` (Track J). The primary form
    is pinned to the search args so the single-surname search
    URL stays byte-identical to the pre-variant search; variant
    forms keep their form first/last from the subject facts.

    Args:
        first: Primary first name.
        last: Primary surname.
        subject_facts: Subject facts dict carrying any surname
            variants, or None.

    Returns:
        Form dicts ({first, last, full_name, surname, source,
        source_url, is_primary}), primary first.
    """
    forms = pv.search_name_forms(first, last, subject_facts)
    primary_key = last.strip().lower()
    pinned: List[Dict[str, Any]] = []
    for form in forms:
        if form["is_primary"]:
            form = {**form, "first": first, "last": last, "surname": last}
        elif form["surname"].strip().lower() == primary_key:
            continue  # variant duplicates the pinned primary
        pinned.append(form)
    if not pinned:
        pinned.append({
            "first": first, "last": last,
            "full_name": f"{first} {last}".strip(),
            "surname": last, "source": "primary",
            "source_url": "", "is_primary": True,
        })
    return pinned


def _searched_names(
    forms: List[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """Result-level record of the name forms actually searched."""
    return [
        {
            "surname": form["surname"],
            "full_name": form["full_name"],
            "source": form["source"],
        }
        for form in forms
    ]


def _embed_searched_names(
    result: Dict[str, Any], searched_names: List[Dict[str, str]]
) -> None:
    """Record searched name forms on the result + verification."""
    result["searched_names"] = searched_names
    verification = result.get("verification")
    if isinstance(verification, dict):
        verification["searched_names"] = searched_names


def _direct_fetch_person(
    direct_url: str,
    facts: pv.SubjectFacts,
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """Fetch a stored AnyWho profile URL directly; verify, never search.

    The detail page is parsed and run through the full
    person-verification gate. A contradicting record returns
    unverified (``detail_verdict``) so the caller flags the URL
    suspect — direct fetch skips candidate matching, not
    verification.
    """
    result["direct_fetch"] = True
    result["direct_url"] = direct_url
    result["search_url"] = direct_url
    try:
        html = _fetch_cdp(direct_url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    if _is_interstitial(html):
        result["error"] = (
            "AnyWho bot-check interstitial (Turnstile) did not clear "
            "in the real browser within the wait window"
        )
        return result
    detail = parse_detail_html(html)
    addresses = detail.get("addresses") or []
    stub: Dict[str, Any] = {
        "name": detail.get("name") or "",
        "age": detail.get("age"),
        "aliases": list(detail.get("aliases") or []),
        "detail_url": direct_url,
        "record_url": direct_url,
        "lives_in": addresses[0] if addresses else None,
        "previous": addresses[1:],
        "phone_prefixes": [
            p.get("prefix") for p in detail.get("phones") or []
            if p.get("prefix")
        ],
        "partial_phones": list(detail.get("partial_phones") or []),
        "related": [
            r.get("name") for r in detail.get("relatives") or []
            if r.get("name")
        ],
        "counts": {},
        # Track J annotation contract: direct fetch searched
        # no surname form, so the candidate carries the primary.
        "searched_surname": facts.last or "",
        "variant_source": "primary",
        "also_found_via": [],
    }
    verdict = pv.verify_candidate(facts, _verification_candidate(stub, detail))
    stub["verification"] = verdict
    stub["score"] = verdict["score"]
    stub["partial_corroboration"] = pv.partial_corroboration(
        list(detail.get("partial_phones") or []),
        list(detail.get("partial_emails") or []),
        facts,
    )
    result["candidates"] = [stub]
    if verdict["verified"]:
        stub["detail"] = detail
        stub["detail_verification"] = verdict
        result["chosen"] = stub
        result["record_url"] = direct_url
        result["verification"] = {
            "verified": True, "ambiguous": False,
            "chosen_verdict": verdict,
            "candidate_verdicts": [verdict],
        }
    else:
        result["verification"] = {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None,
            "candidate_verdicts": [verdict],
            "detail_verdict": verdict,
        }
    return result


def search_person(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
    direct_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Search AnyWho for a person; return only a verified match.

    Candidates must pass the person-verification gate (name
    agreement + at least one corroborating fact) before any detail
    page is fetched, and the fetched detail is re-verified before
    the candidate is returned as chosen. Known full/partial
    identifiers partially verify candidates via their masked phone
    prefixes and emails.

    Every known surname variant (primary + alternates from
    ``subject_facts``) is searched; candidates are annotated
    with the surname that produced them, pooled, deduped, and
    verified in one pass (Track J). A fetch failure (including
    a bot-check interstitial) on one variant form never
    discards candidates pooled from other forms; only when
    every form fails does the result carry the fetch error.

    Returns:
        Dict with candidates (each scored + carrying its verdict,
        record_url, searched_surname, variant_source, and
        also_found_via), chosen (verified card + detail merged,
        else None), record_url, verification ({verified,
        ambiguous, chosen_verdict, candidate_verdicts,
        searched_names}), searched_names (every surname form
        actually searched), search_url, direct_fetch/direct_url
        when a stored URL was fetched, error. Never raises.
    """
    first, last = (first or "").strip(), (last or "").strip()
    # City/state from explicit args, else the subject facts'
    # first known place — the search URL carries both.
    if subject_facts and not (city and state):
        fact_cities = subject_facts.get("cities") or []
        fact_states = subject_facts.get("states") or []
        city = city or (str(fact_cities[0]) if fact_cities else None)
        state = state or (str(fact_states[0]) if fact_states else None)
    url = _search_url(first, last, city, state)
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "search_url": url,
        "search_urls_tried": [], "record_url": None,
        "direct_fetch": False, "direct_url": None, "error": None,
        "searched_names": [],
        "verification": {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None, "candidate_verdicts": [],
            "searched_names": [],
        },
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result
    if direct_url:
        facts = _facts_from_args(
            first, last, age, city, state,
            known_phones, known_emails,
            known_partial_phones, known_partial_emails,
            subject_facts=subject_facts,
        )
        _direct_fetch_person(direct_url, facts, result)
        _embed_searched_names(result, result.get("searched_names") or [])
        return result
    # Track J: search every surname form (primary + variants),
    # annotate each candidate with the surname that produced
    # it, pool, and dedupe before the single verification pass.
    forms = _variant_search_forms(first, last, subject_facts)
    searched_names = _searched_names(forms)
    _embed_searched_names(result, searched_names)
    pooled: List[Dict[str, Any]] = []
    fetched_any = False
    form_errors: List[str] = []
    for form in forms:
        form_url = _search_url(form["first"], form["last"], city, state)
        result["search_urls_tried"].append(form_url)
        try:
            html = _fetch_cdp(form_url)
        except Exception as exc:  # noqa: BLE001
            form_errors.append(str(exc))
            logger.warning(
                "anywho fetch failed for surname %s (%s): %s",
                form["surname"], form_url, exc,
            )
            continue
        if not html:
            form_errors.append("page fetch failed")
            continue
        if _is_interstitial(html):
            form_errors.append(
                "AnyWho bot-check interstitial (Turnstile) did not clear "
                "in the real browser within the wait window"
            )
            logger.warning(
                "anywho interstitial for surname %s (%s)",
                form["surname"], form_url,
            )
            continue
        fetched_any = True
        for raw_cand in parse_search_html(html):
            # Copy before annotating: pooled forms must never
            # share a candidate dict, or one form's annotation
            # would overwrite another's.
            cand = dict(raw_cand)
            cand["searched_surname"] = form["surname"]
            cand["variant_source"] = form["source"]
            cand["also_found_via"] = []
            pooled.append(cand)
    if not fetched_any:
        # Every form failed: surface the primary form's error,
        # exactly as the single-surname search did.
        result["error"] = form_errors[0] if form_errors else "page fetch failed"
        return result
    facts = _facts_from_args(
        first, last, age, city, state,
        known_phones, known_emails,
        known_partial_phones, known_partial_emails,
        subject_facts=subject_facts,
    )
    candidates = pv.dedupe_pooled_candidates(pooled)
    for cand in candidates:
        cand.setdefault("also_found_via", [])
    adapted = [_verification_candidate(cand) for cand in candidates]
    selection = pv.select_verified(facts, adapted)
    for cand, verdict in zip(candidates, selection["verdicts"]):
        cand["score"] = verdict["score"]
        cand["verification"] = verdict
        cand["partial_corroboration"] = pv.partial_corroboration(
            cand.get("partial_phones") or [],
            cand.get("partial_emails") or [],
            facts,
        )
    chosen_ref = (
        candidates[selection["chosen_index"]]
        if selection["chosen"] is not None
        else None
    )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    result["candidates"] = candidates
    result["verification"] = pv.verification_block(selection)
    _embed_searched_names(result, searched_names)
    if chosen_ref is None:
        return result
    chosen = dict(chosen_ref)
    detail_url = chosen.get("detail_url") or ""
    if detail_url.startswith("/"):
        detail_url = BASE + detail_url
    try:
        detail_html = _fetch_cdp(detail_url)
        if detail_html:
            detail = parse_detail_html(detail_html)
            # Detail data can corroborate further — or contradict
            # the card (different age, no overlap). Re-verify with
            # the merged record before trusting it.
            detail_verdict = pv.verify_candidate(
                facts, _verification_candidate(chosen, detail)
            )
            chosen["detail_verification"] = detail_verdict
            if not detail_verdict["verified"]:
                result["verification"] = {
                    "verified": False,
                    "ambiguous": False,
                    "chosen_verdict": None,
                    "candidate_verdicts": selection["verdicts"],
                    "detail_verdict": detail_verdict,
                    "searched_names": searched_names,
                }
                logger.info(
                    "anywho detail re-verification failed for %s %s: %s",
                    first, last, detail_verdict["reasons"],
                )
                return result
            chosen["detail"] = detail
            chosen["verification"] = detail_verdict
            chosen["score"] = detail_verdict["score"]
            # Detail-level masks (carriers, masked emails) can
            # corroborate beyond the card-level prefixes.
            chosen["partial_corroboration"] = pv.partial_corroboration(
                list(chosen.get("partial_phones") or [])
                + list(detail.get("partial_phones") or []),
                list(detail.get("partial_emails") or []),
                facts,
            )
            result["verification"]["chosen_verdict"] = detail_verdict
    except Exception as exc:  # noqa: BLE001
        logger.warning("anywho detail fetch failed: %s", exc)
    result["chosen"] = chosen
    result["record_url"] = chosen.get("record_url") or detail_url or None
    return result
