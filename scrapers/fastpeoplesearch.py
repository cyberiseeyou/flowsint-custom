"""Fast People Search people search (T152).

Drives fastpeoplesearch.com from Mat's real Chrome via CDP (the
shared bot-avoidance pattern). The /name/{first}-{last} page
renders one ``div.card-block`` per candidate; the verified
candidate's profile page (/{slug}_id_G...) carries the full free
record: full name, birth month/year, current address with a
since-date and property facts, full phone numbers with carrier
and first/last reported dates, full emails, AKAs, previous
addresses with recorded dates, relatives and associates with
ages, marital status, and employment.

Bazzell's note (OSINT Techniques ch. 17): Fast People Search
often retains data removed elsewhere, so it serves as a
corroboration engine alongside TPS/ThatsThem/AnyWho. Candidates
must pass the deterministic identity-verification gate
(person_verification.py): name agreement plus at least one
corroborating fact. Only a verified, unambiguous candidate's
detail page is fetched, and the merged record is re-verified
before it is returned as chosen.

Free-tier reality (verified live 2026-12-02): phone numbers and
emails are shown in full (unlike ThatsThem's masks); the parser
still routes any masked value it encounters through
partial_identifiers and never fabricates completions. The site
fronts searches with a Cloudflare "Just a moment" interstitial
that clears in a real browser; the fetch polls through it.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import partial_identifiers as pi
import person_verification as pv

logger = logging.getLogger(__name__)

BASE = "https://www.fastpeoplesearch.com"
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june",
         "july", "august", "september", "october", "november", "december"]
    )
}
_MONTH_ABBR = {k[:3]: v for k, v in _MONTHS.items()}
_PROFILE_RE = re.compile(r"^/([a-z0-9-]+)_id_(G-?\d+)$", re.IGNORECASE)
_ADDRESS_LINK_RE = re.compile(
    r"^/address/(.+)_([a-z-]+)-([a-z]{2})-(\d{5})$", re.IGNORECASE
)
_FULL_PHONE_RE = re.compile(r"\((\d{3})\)\s*(\d{3})-(\d{4})")
_CITY_STATE_RE = re.compile(r"^(.+?),\s*([A-Z]{2})$")
_CITY_STATE_ZIP_RE = re.compile(r"^(.+?)\s+([A-Z]{2})\s+(\d{5})$")
_MONTH_YEAR_RE = re.compile(
    r"(January|February|March|April|May|June|July|August|September|"
    r"October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|"
    r"Nov|Dec)\.?\s+(\d{4})",
    re.IGNORECASE,
)
_AGE_BIRTH_RE = re.compile(
    r"Age\s+(\d+)\s*\(\s*([A-Za-z]{3,9})\s+(\d{4})\s*\)"
)


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    text = el.get_text("|", strip=True)
    return [s.strip() for s in text.split("|") if s.strip()]


def _month_year(text: str) -> Optional[str]:
    """'September 2019' -> '2019-09' (month precision), else None."""
    m = _MONTH_YEAR_RE.search(text or "")
    if not m:
        return None
    month = _MONTHS.get(m.group(1).lower()) or _MONTH_ABBR.get(
        m.group(1)[:3].lower()
    )
    if not month:
        return None
    return f"{int(m.group(2)):04d}-{month:02d}"


def _street_from_slug(slug: str) -> str:
    """'403-w-logan-st' -> '403 W Logan St'."""
    parts = []
    for tok in slug.split("-"):
        if tok.isdigit():
            parts.append(tok)
        elif len(tok) == 1:
            parts.append(tok.upper())
        else:
            parts.append(tok.title())
    return " ".join(parts)


def _address_from_link(href: str) -> Optional[Dict[str, str]]:
    """Parse an /address/{street}_{city}-{st}-{zip} link."""
    m = _ADDRESS_LINK_RE.match(href or "")
    if not m:
        return None
    return {
        "street": _street_from_slug(m.group(1)),
        "city": m.group(2).replace("-", " ").title(),
        "state": m.group(3).upper(),
        "zip": m.group(4),
    }


def _split_bullets(segments: List[str]) -> List[str]:
    """Flatten bullet-separated segments into individual values."""
    out: List[str] = []
    for seg in segments:
        for part in seg.split("•"):
            part = part.strip()
            if part:
                out.append(part)
    return out


def parse_card(card: Any) -> Dict[str, Any]:
    """Parse one Fast People Search result card."""
    link = None
    for a in card.find_all("a", href=True):
        if _PROFILE_RE.match(a["href"]):
            link = a
            break
    profile_path = link["href"] if link else ""
    profile_id = ""
    m = _PROFILE_RE.match(profile_path)
    if m:
        profile_id = m.group(2)

    segments = _segments(card)
    name = segments[0] if segments else ""
    age: Optional[int] = None
    city = state = None
    aliases: List[str] = []
    relatives: List[str] = []
    cities: List[Dict[str, str]] = []
    section: Optional[str] = None
    for seg in segments[1:]:
        low = seg.lower()
        age_match = re.match(r"Age\s+(\d+)\s*(?:•\s*(.+))?$", seg)
        if age_match:
            age = int(age_match.group(1))
            rest = (age_match.group(2) or "").strip()
            cs = _CITY_STATE_RE.match(rest)
            if cs:
                city, state = cs.group(1).strip(), cs.group(2)
            continue
        if low == "addresses:":
            section = "addresses"
            continue
        if low == "relatives:":
            section = "relatives"
            continue
        if low == "aka:":
            section = "aka"
            continue
        if low.startswith("view free details"):
            section = None
            continue
        if section == "addresses":
            for part in _split_bullets([seg]):
                cs = _CITY_STATE_RE.match(part)
                if cs:
                    cities.append(
                        {"city": cs.group(1).strip(), "state": cs.group(2)}
                    )
        elif section == "relatives":
            relatives.extend(_split_bullets([seg]))
        elif section == "aka":
            aliases.extend(_split_bullets([seg]))

    addresses: List[Dict[str, str]] = []
    for a in card.find_all("a", href=True):
        addr = _address_from_link(a["href"])
        if addr and addr not in addresses:
            addresses.append(addr)
    if city and not any(
        a["city"].lower() == city.lower() for a in addresses
    ):
        addresses.append({"street": "", "city": city, "state": state or "", "zip": ""})

    return {
        "name": name,
        "age": age,
        "city": city,
        "state": state,
        "aliases": aliases,
        "relatives": relatives,
        "addresses": addresses,
        "profile_id": profile_id,
        "detail_url": (BASE + profile_path) if profile_path else "",
        "record_url": (BASE + profile_path) if profile_path else "",
    }


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Parse all candidate cards from a Fast People Search page."""
    soup = _soup(html)
    candidates: List[Dict[str, Any]] = []
    seen_ids = set()
    for card in soup.select("div.card-block"):
        try:
            rec = parse_card(card)
        except Exception as exc:  # noqa: BLE001 - drop bad cards, keep run
            logger.warning("fastpeoplesearch card parse failed: %s", exc)
            continue
        if not rec.get("name"):
            continue
        pid = rec.get("profile_id") or ""
        if pid and pid in seen_ids:
            continue
        seen_ids.add(pid)
        candidates.append(rec)
    return candidates


def _section_segments(soup: Any) -> Dict[str, List[str]]:
    """Map detail-page h2 titles to their section text segments."""
    sections: Dict[str, List[str]] = {}
    for h2 in soup.find_all("h2"):
        title = h2.get_text(" ", strip=True)
        segs: List[str] = []
        node = h2
        for _ in range(40):
            node = node.find_next_sibling()
            if node is None or node.name == "h2":
                break
            segs.extend(_segments(node))
        if title:
            sections.setdefault(title, segs)
    return sections


def _find_section(
    sections: Dict[str, List[str]], *prefixes: str
) -> List[str]:
    """First section whose title starts with any given prefix."""
    for title, segs in sections.items():
        lowered = title.lower()
        if any(lowered.startswith(p.lower()) for p in prefixes):
            return segs
    return []


def _parse_address_block(segments: List[str]) -> Optional[Dict[str, Any]]:
    """Parse 'Street / City ST ZIP / County' segments into an address."""
    for idx, seg in enumerate(segments):
        m = _CITY_STATE_ZIP_RE.match(seg)
        if m and idx > 0:
            street = segments[idx - 1]
            if _CITY_STATE_ZIP_RE.match(street):
                continue
            county = ""
            if idx + 1 < len(segments) and segments[idx + 1].endswith("County"):
                county = segments[idx + 1]
            return {
                "street": street,
                "city": m.group(1).strip(),
                "state": m.group(2),
                "zip": m.group(3),
                "county": county,
            }
    return None


def _parse_phones(segments: List[str]) -> List[Dict[str, Any]]:
    """Parse the Phone Numbers section into structured entries."""
    phones: List[Dict[str, Any]] = []
    i = 0
    while i < len(segments):
        m = _FULL_PHONE_RE.search(segments[i])
        if not m:
            i += 1
            continue
        entry: Dict[str, Any] = {
            "number": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
            "line_type": "",
            "carrier": "",
            "first_reported": None,
            "last_reported": None,
            "is_current": False,
        }
        j = i + 1
        while j < len(segments) and not _FULL_PHONE_RE.search(segments[j]):
            seg = segments[j]
            low = seg.lower()
            if "current" in low:
                entry["is_current"] = True
            elif low in ("wireless", "landline", "voip"):
                entry["line_type"] = seg.title()
            elif low == "last reported" and j + 1 < len(segments):
                entry["last_reported"] = _month_year(segments[j + 1])
                j += 1
            elif low == "first reported" and j + 1 < len(segments):
                entry["first_reported"] = _month_year(segments[j + 1])
                j += 1
            elif seg and not _month_year(seg):
                entry["carrier"] = seg
            j += 1
        phones.append(entry)
        i = j
    return phones


def _parse_people(segments: List[str]) -> List[Dict[str, Any]]:
    """Parse Relatives/Associates sections (Name / Age N (Mon YYYY))."""
    people: List[Dict[str, Any]] = []
    i = 0
    while i < len(segments):
        seg = segments[i]
        if seg.lower().startswith("show more"):
            i += 1
            continue
        age_match = _AGE_BIRTH_RE.search(seg)
        if age_match:
            i += 1
            continue
        # A name segment: 2-4 capitalized tokens, no digits.
        tokens = seg.split()
        if (
            2 <= len(tokens) <= 4
            and not any(ch.isdigit() for ch in seg)
            and all(t[0].isupper() for t in tokens if t[0].isalpha())
        ):
            person: Dict[str, Any] = {"name": seg}
            if i + 1 < len(segments):
                m = _AGE_BIRTH_RE.search(segments[i + 1])
                if m:
                    person["age"] = int(m.group(1))
                    month = _MONTH_ABBR.get(m.group(2)[:3].lower())
                    person["birth_year"] = int(m.group(3))
                    if month:
                        person["birth_month"] = month
                    i += 1
            people.append(person)
        i += 1
    return people


def parse_detail_html(html: str) -> Dict[str, Any]:
    """Parse a Fast People Search profile page into structured fields."""
    soup = _soup(html)
    sections = _section_segments(soup)
    text = " ".join(_segments(soup.body)) if soup.body else ""

    detail: Dict[str, Any] = {
        "full_name": "",
        "age": None,
        "birth_month": None,
        "birth_year": None,
        "city": None,
        "state": None,
        "current_address": None,
        "current_since": None,
        "property": {},
        "phones": [],
        "emails": [],
        "aliases": [],
        "previous_addresses": [],
        "relatives": [],
        "associates": [],
        "marital_status": "",
        "employment": {},
        "work_experience": [],
        "partial_phones": [],
        "partial_emails": [],
    }

    m = re.search(r"Age\s+(\d+),\s*Born\s+([A-Za-z]+)\s+(\d{4})", text)
    if m:
        detail["age"] = int(m.group(1))
        detail["birth_month"] = _MONTHS.get(m.group(2).lower())
        detail["birth_year"] = int(m.group(3))
    m = re.search(r"Lives in\s+(.+?),\s*([A-Z]{2})\b", text)
    if m:
        detail["city"], detail["state"] = m.group(1).strip(), m.group(2)

    for title in sections:
        if title.lower().startswith("full name:"):
            detail["full_name"] = title.split(":", 1)[1].strip()

    current_segs: List[str] = []
    for title, segs in sections.items():
        if title.lower().startswith("current address (since"):
            detail["current_since"] = _month_year(title)
            current_segs = segs
            break
    if not current_segs:
        current_segs = _find_section(sections, "Current Address")
    detail["current_address"] = _parse_address_block(current_segs)
    prop_segs = _find_section(sections, "Current Address Property Details")
    prop_labels = {
        "bedrooms": "bedrooms", "bathrooms": "bathrooms",
        "square feet": "square_feet", "year built": "year_built",
        "estimated value": "estimated_value",
        "last sale amount": "last_sale_amount",
        "last sale date": "last_sale_date",
        "occupancy type": "occupancy_type",
        "ownership type": "ownership_type",
        "land use": "land_use", "property class": "property_class",
        "lot sqft.": "lot_sqft",
    }
    for idx, seg in enumerate(prop_segs):
        key = prop_labels.get(seg.lower())
        if key and idx + 1 < len(prop_segs):
            detail["property"][key] = prop_segs[idx + 1]

    detail["phones"] = _parse_phones(_find_section(sections, "Phone Numbers"))
    email_segs = _find_section(sections, "Email Addresses")
    detail["emails"] = [
        s for s in email_segs if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", s)
    ]
    detail["aliases"] = [
        s for s in _find_section(sections, "Also Known As") if s
    ]

    prev_segs = _find_section(sections, "Previous Addresses")
    previous: List[Dict[str, Any]] = []
    i = 0
    while i < len(prev_segs):
        addr = _parse_address_block(prev_segs[i:i + 4])
        if addr:
            recorded = None
            for seg in prev_segs[i:i + 5]:
                if seg.lower().startswith("recorded"):
                    recorded = _month_year(seg)
            addr["recorded"] = recorded
            previous.append(addr)
            i += 4
        else:
            i += 1
    detail["previous_addresses"] = previous

    detail["relatives"] = _parse_people(_find_section(sections, "Relatives of"))
    detail["associates"] = _parse_people(_find_section(sections, "Associates of"))

    marital = _find_section(sections, "Is ")
    if marital:
        detail["marital_status"] = " ".join(marital)[:300]

    emp_segs = _find_section(sections, "Current Employment")
    if emp_segs:
        employment: Dict[str, Any] = {"employer": emp_segs[0]}
        for seg in emp_segs[1:]:
            cs = _CITY_STATE_RE.match(seg)
            if cs:
                employment["city"] = cs.group(1).strip()
                employment["state"] = cs.group(2)
            elif seg.lower().startswith("title:"):
                employment["title"] = seg.split(":", 1)[1].strip()
        detail["employment"] = employment
    work_segs = _find_section(sections, "Work Experience")
    if len(work_segs) >= 2:
        detail["work_experience"] = [
            {"employer": work_segs[k], "title": work_segs[k + 1]}
            for k in range(0, len(work_segs) - 1, 2)
        ]

    # Masked values, when a profile masks them, become partials.
    for seg in _find_section(sections, "Phone Numbers"):
        if "*" in seg or "•" in seg:
            parsed = pi.parse_partial_phone(seg)
            if parsed:
                detail["partial_phones"].append(parsed)
    for seg in email_segs:
        if "*" in seg:
            parsed = pi.parse_partial_email(seg)
            if parsed:
                detail["partial_emails"].append(parsed)
    return detail


def _facts_from_args(
    first: str,
    last: str,
    birth_year: Optional[int] = None,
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
    first_n = parts["first"] or first
    last_n = parts["last"] or last
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        fact_parts = pv.normalize_name_parts(facts.first, facts.last)
        facts.first = fact_parts["first"] or facts.first or first_n
        facts.last = fact_parts["last"] or facts.last or last_n
        for variant in parts["variants"] + fact_parts["variants"]:
            if variant not in facts.aliases:
                facts.aliases.append(variant)
        if not facts.middle_names:
            facts.middle_names = [
                m.title() if len(m) > 1 else m.upper()
                for m in parts["middles"] + fact_parts["middles"]
            ]
        return facts
    return pv.SubjectFacts.from_dict({
        "first": first_n,
        "last": last_n,
        "middle_names": [
            m.title() if len(m) > 1 else m.upper() for m in parts["middles"]
        ],
        "aliases": parts["variants"],
        "birth_year": birth_year,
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
    """Adapt an FPS card (plus optional detail) to verifier fields."""
    cities: List[str] = []
    states: List[str] = []
    streets: List[str] = []
    places: List[Dict[str, Any]] = []
    address_dicts: List[Dict[str, Any]] = []
    phones: List[str] = []
    emails: List[str] = []
    relatives: List[str] = list(cand.get("relatives") or [])
    aliases: List[str] = list(cand.get("aliases") or [])
    age = cand.get("age")
    birth_year = None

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

    if cand.get("city"):
        cities.append(str(cand["city"]))
    if cand.get("state"):
        states.append(str(cand["state"]))
    if cand.get("city") or cand.get("state"):
        places.append({
            "city": str(cand["city"]) if cand.get("city") else None,
            "state": str(cand["state"]) if cand.get("state") else None,
        })
    for addr in cand.get("addresses") or []:
        _add_address(addr)

    if detail:
        if detail.get("full_name"):
            aliases.append(str(detail["full_name"]))
        aliases.extend(detail.get("aliases") or [])
        age = detail.get("age") or age
        birth_year = detail.get("birth_year")
        if detail.get("city"):
            cities.append(str(detail["city"]))
        if detail.get("state"):
            states.append(str(detail["state"]))
        if detail.get("city") or detail.get("state"):
            places.append({
                "city": str(detail["city"]) if detail.get("city") else None,
                "state": str(detail["state"]) if detail.get("state") else None,
            })
        _add_address(detail.get("current_address"))
        for addr in detail.get("previous_addresses") or []:
            _add_address(addr)
        phones = [p["number"] for p in detail.get("phones") or []]
        emails = list(detail.get("emails") or [])
        relatives = [
            p["name"] for p in detail.get("relatives") or []
        ] or relatives

    return {
        "name": cand.get("name") or "",
        "aliases": aliases,
        "age": age,
        "birth_year": birth_year,
        "cities": cities,
        "states": states,
        "streets": streets,
        "places": places,
        "addresses": address_dicts,
        "phones": phones,
        "emails": emails,
        "partial_phones": list((detail or {}).get("partial_phones") or []),
        "partial_emails": list((detail or {}).get("partial_emails") or []),
        "relatives": relatives,
        "birth_month": (detail or {}).get("birth_month"),
        "employment": [
            {"employer": str((detail or {}).get("employment", {}).get("employer"))}
        ] if (detail or {}).get("employment", {}).get("employer") else [],
        "searched_surname": str(cand.get("searched_surname") or ""),
    }


def _is_interstitial(html: str) -> bool:
    """True when FPS served its Cloudflare check page."""
    lowered = (html or "").lower()
    return (
        "just a moment" in lowered
        or "loading search results" in lowered
        or "enable javascript and cookies" in lowered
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


def _fetch_cdp(url: str, timeout_ms: int = 90000) -> Optional[str]:
    """Fetch an FPS page via Mat's real Chrome; tab closed after.

    FPS fronts pages with a Cloudflare "Just a moment" check that
    clears in a real browser after a few seconds; poll until the
    interstitial is gone (bounded) instead of returning the
    challenge page as a zero-result search.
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
                if not _is_interstitial(html):
                    break
            page.wait_for_timeout(1500)
            return _page_content(page)
        finally:
            page.close()


def _search_url(first: str, last: str) -> str:
    """Name-only FPS search URL."""
    return f"{BASE}/name/{quote(first.lower())}-{quote(last.lower())}"


def _city_search_url(first: str, last: str, city: str, state: str) -> str:
    """City-scoped FPS search URL (/name/first-last_st-city)."""
    city_slug = quote(city.lower().replace(" ", "-"), safe="-")
    return (
        f"{BASE}/name/{quote(first.lower())}-{quote(last.lower())}"
        f"_{state.lower()}-{city_slug}"
    )


def _plan_surname_key(surname: Any) -> str:
    """Comparison key for plan dedupe (last surname token)."""
    text = str(surname or "").strip().lower()
    if not text:
        return ""
    return text.replace("-", " ").split()[-1]


def _search_plan(
    first: str,
    last: str,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Ordered surname searches to run (Track J variant pooling).

    The caller's primary name first (preserving the historical
    single-surname search exactly), then one entry per distinct
    surname form from ``pv.search_name_forms``. Every entry
    searches with the caller's first name under that surname.
    """
    plan: List[Dict[str, Any]] = [{
        "first": first,
        "last": last,
        "surname": last,
        "full_name": f"{first} {last}".strip(),
        "source": "primary",
        "is_primary": True,
    }]
    seen = {_plan_surname_key(last)}
    for form in pv.search_name_forms(first, last, subject_facts):
        key = _plan_surname_key(form.get("surname"))
        if not key or key in seen:
            continue
        seen.add(key)
        surname = str(form.get("surname") or "")
        plan.append({
            "first": first,
            "last": surname,
            "surname": surname,
            "full_name": f"{first} {surname}".strip(),
            "source": str(form.get("source") or ""),
            "is_primary": False,
        })
    return plan


def _searched_names(
    attempted: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Result-level searched_names entries for attempted forms."""
    return [
        {
            "surname": entry["surname"],
            "full_name": entry["full_name"],
            "source": entry["source"],
        }
        for entry in attempted
    ]


def _annotate_candidate(
    candidate: Dict[str, Any], entry: Optional[Dict[str, Any]]
) -> None:
    """Stamp Track J provenance on one candidate dict."""
    candidate["searched_surname"] = (
        str(entry["surname"]) if entry else ""
    )
    candidate["variant_source"] = (
        str(entry["source"]) if entry else ""
    )
    candidate["also_found_via"] = []


def _direct_fetch_person(
    direct_url: str,
    facts: pv.SubjectFacts,
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """Fetch a stored FPS profile URL directly; verify, never search."""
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
            "FastPeopleSearch Cloudflare check did not clear in the "
            "real browser within the wait window"
        )
        return result
    detail = parse_detail_html(html)
    profile_id = ""
    m = _PROFILE_RE.match(
        direct_url[len(BASE):] if direct_url.startswith(BASE) else direct_url
    )
    if m:
        profile_id = m.group(2)
    addresses: List[Dict[str, Any]] = []
    if detail.get("current_address"):
        addresses.append(detail["current_address"])
    addresses.extend(detail.get("previous_addresses") or [])
    stub: Dict[str, Any] = {
        "name": detail.get("full_name") or "",
        "age": detail.get("age"),
        "city": detail.get("city"),
        "state": detail.get("state"),
        "aliases": list(detail.get("aliases") or []),
        "relatives": [
            r.get("name") if isinstance(r, dict) else str(r)
            for r in detail.get("relatives") or []
        ],
        "addresses": addresses,
        "profile_id": profile_id,
        "detail_url": direct_url,
        "record_url": direct_url,
    }
    _annotate_candidate(stub, None)
    verdict = pv.verify_candidate(facts, _verification_candidate(stub, detail))
    stub["verification"] = verdict
    stub["score"] = verdict["score"]
    stub["partial_corroboration"] = pv.partial_corroboration(
        list(detail.get("partial_phones") or []),
        list(detail.get("partial_emails") or []),
        facts,
    )
    result["candidates"] = [stub]
    searched_names = result.get("searched_names") or []
    if verdict["verified"]:
        stub["detail"] = detail
        stub["detail_verification"] = verdict
        result["chosen"] = stub
        result["record_url"] = direct_url
        result["verification"] = {
            "verified": True, "ambiguous": False,
            "chosen_verdict": verdict,
            "candidate_verdicts": [verdict],
            "searched_names": searched_names,
        }
    else:
        result["verification"] = {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None,
            "candidate_verdicts": [verdict],
            "detail_verdict": verdict,
            "searched_names": searched_names,
        }
    return result


def search_person(
    first: str,
    last: str,
    birth_year: Optional[int] = None,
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
    """Search Fast People Search; return only a verified match.

    Candidates must pass the person-verification gate (name
    agreement + at least one corroborating fact) before any
    detail page is fetched, and the fetched detail is re-verified
    before the candidate is returned as chosen. When a
    city/state is known the city-scoped search runs FIRST (the
    request carries city AND state, and city pages surface
    records the national list truncates); the national search
    merges in only when the city search verifies nobody.

    Track J: the city-first chain runs per surname variant
    (primary + alternates from ``subject_facts``). City
    candidates from every surname pool and verify together;
    national candidates merge into the same pool only when
    the city pool verifies nobody, then the gate runs once
    over the full pool. A failed variant fetch never discards
    candidates pooled from other surnames.

    Returns:
        Dict with candidates (each scored + carrying its verdict
        and record_url), chosen (verified card + detail merged,
        else None), record_url, verification ({verified,
        ambiguous, chosen_verdict, candidate_verdicts}),
        search_url, direct_fetch/direct_url when a stored URL
        was fetched, and error. Never raises.
    """
    parts = pv.normalize_name_parts(first, last)
    first = parts["first"] or (first or "").strip()
    last = parts["last"] or (last or "").strip()
    # City/state from explicit args, else the subject facts'
    # first known place.
    if subject_facts and not (city and state):
        fact_cities = subject_facts.get("cities") or []
        fact_states = subject_facts.get("states") or []
        city = city or (str(fact_cities[0]) if fact_cities else None)
        state = state or (str(fact_states[0]) if fact_states else None)
    url = _search_url(first, last)
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "search_url": url,
        "record_url": None, "direct_fetch": False,
        "direct_url": None, "error": None,
        "name_parts": parts, "searched_names": [],
        "verification": {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None, "candidate_verdicts": [],
            "searched_names": [],
        },
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result
    facts = _facts_from_args(
        first, last, birth_year, age, city, state,
        known_phones, known_emails,
        known_partial_phones, known_partial_emails,
        subject_facts=subject_facts,
    )
    if direct_url:
        return _direct_fetch_person(direct_url, facts, result)

    def _fetch_candidates(fetch_url: str) -> Optional[List[Dict[str, Any]]]:
        """Fetch one FPS search page; None on fetch/interstitial failure."""
        try:
            page_html = _fetch_cdp(fetch_url)
        except Exception as exc:  # noqa: BLE001
            logger.warning("fps fetch failed for %s: %s", fetch_url, exc)
            return None
        if not page_html or _is_interstitial(page_html):
            return None
        return parse_search_html(page_html)

    plan = _search_plan(first, last, subject_facts)
    attempted_idx: set = set()

    def _attempted_names() -> List[Dict[str, Any]]:
        return _searched_names(
            [plan[i] for i in range(len(plan)) if i in attempted_idx]
        )

    candidates: List[Dict[str, Any]] = []
    selection: Optional[Dict[str, Any]] = None
    city_pool: List[Dict[str, Any]] = []
    if city and state:
        for idx, entry in enumerate(plan):
            attempted_idx.add(idx)
            city_candidates = _fetch_candidates(
                _city_search_url(entry["first"], entry["last"], city, state)
            )
            if city_candidates is None:
                continue
            for cand in city_candidates:
                _annotate_candidate(cand, entry)
                city_pool.append(cand)
        if city_pool:
            candidates = pv.dedupe_pooled_candidates(city_pool)
            for cand in candidates:
                cand.setdefault("also_found_via", [])
            result["search_url"] = _city_search_url(first, last, city, state)
            selection = pv.select_verified(
                facts, [_verification_candidate(c) for c in candidates]
            )
    if selection is None or selection["chosen"] is None:
        national_pool: List[Dict[str, Any]] = []
        national_any_success = False
        for idx, entry in enumerate(plan):
            attempted_idx.add(idx)
            national = _fetch_candidates(
                _search_url(entry["first"], entry["last"])
            )
            if national is None:
                continue
            national_any_success = True
            for cand in national:
                _annotate_candidate(cand, entry)
                national_pool.append(cand)
        if not national_any_success and not candidates:
            result["searched_names"] = _attempted_names()
            result["verification"]["searched_names"] = (
                result["searched_names"]
            )
            result["error"] = (
                "FastPeopleSearch Cloudflare check did not clear in the "
                "real browser within the wait window"
            )
            return result
        if national_pool:
            candidates = pv.dedupe_pooled_candidates(
                candidates + national_pool
            )
            for cand in candidates:
                cand.setdefault("also_found_via", [])
            if not city_pool:
                result["search_url"] = url
            selection = pv.select_verified(
                facts, [_verification_candidate(c) for c in candidates]
            )
    searched_names = _attempted_names()
    result["searched_names"] = searched_names
    if selection is None:
        selection = pv.select_verified(facts, [])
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
    result["verification"]["searched_names"] = searched_names
    if chosen_ref is None:
        return result
    chosen = dict(chosen_ref)
    detail_url = chosen.get("detail_url") or ""
    if detail_url:
        try:
            detail_html = _fetch_cdp(detail_url)
            if detail_html and not _is_interstitial(detail_html):
                detail = parse_detail_html(detail_html)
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
                        "fps detail re-verification failed for %s %s: %s",
                        first, last, detail_verdict["reasons"],
                    )
                    return result
                chosen["detail"] = detail
                chosen["verification"] = detail_verdict
                chosen["score"] = detail_verdict["score"]
                chosen["partial_corroboration"] = pv.partial_corroboration(
                    list(detail.get("partial_phones") or []),
                    list(detail.get("partial_emails") or []),
                    facts,
                )
                result["verification"]["chosen_verdict"] = detail_verdict
        except Exception as exc:  # noqa: BLE001
            logger.warning("fps detail fetch failed: %s", exc)
    result["chosen"] = chosen
    result["record_url"] = chosen.get("record_url") or detail_url or None
    return result
