"""FamilyTreeNow scraper for Flowsint / Maltego enrichment.

Searches familytreenow.com by name + city/state, verifies the
matching candidate's identity (person_verification.py: name
agreement + at least one corroborating fact), opens only the
verified person's detail page, re-verifies the profile, and
returns STRUCTURED data (not raw text): name, birth month/year,
age, aliases, current + past addresses, phone numbers (with
type/carrier/last-reported), relatives and associates (with
age/birth). Unverified or ambiguous candidates return status
"no_verified_match" with their verdicts; no profile is fetched.

Browser: Mat's live Chrome via CDP (Chrome DevTools Protocol), launched
if not already running and closed when done if this code launched it
(see chrome_cdp.py). Falls back to Scrapling StealthyFetcher with a
headful real Chrome under Xvfb and a persistent profile. FamilyTreeNow
serves a 403 + Captcha page to plain HTTP clients, so a real browser
is required.

Search URL format (from the site's own search):
    /search/genealogy/results?first=..&last=..&citystatezip=..
The results table (#summaryResults) carries a per-row detail link
(/search/people/results?...&rid=<id>&smck=<token>) — that is the profile
URL. The /record/<id> perma-link is NOT directly fetchable (404).
"""

import os
import re
from urllib.parse import urljoin
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

from lxml import html as lxml_html
from scrapling.fetchers import StealthyFetcher

import person_verification as pv

BASE = "https://www.familytreenow.com"
PROFILE_DIR = Path(os.environ.get(
    "FTN_PROFILE_DIR", str(Path.home() / ".maltego" / "ftn" / "_ftn_profile")
)).expanduser()

_BROWSER_KWARGS = dict(
    headless=False,
    block_webrtc=True,
    hide_canvas=True,
    google_search=True,
    disable_resources=True,
    network_idle=False,
    timeout=60000,
    retries=2,
    retry_delay=5,
    real_chrome=True,
    user_data_dir=str(PROFILE_DIR),
)

# Section headings on the detail page.
_SECTIONS = (
    "Associated Names",
    "Current Address",
    "Phone Numbers",
    "Past Addresses",
    "Possible Relatives",
    "Possible Associates",
)


def _fetch_cdp(browser: Any, url: str) -> Dict[str, Any]:
    """Fetch a URL through an already-connected CDP browser.

    Navigates and waits for network idle so JS-rendered content is
    present, then returns the page HTML. Returns {status, html}.
    """
    ctx = browser.contexts[0]
    page = ctx.new_page()
    try:
        resp = page.goto(url, timeout=60000, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        page.wait_for_timeout(2000)
        return {
            "status": resp.status if resp else 0,
            "html": page.content(),
        }
    finally:
        page.close()


def _fetch_stealth(url: str) -> Dict[str, Any]:
    """Fallback fetch via the headful StealthyFetcher profile."""
    page = StealthyFetcher.fetch(url, follow_redirects=True, **_BROWSER_KWARGS)
    return {"status": page.status, "html": page.html_content or ""}


def _fetch_any(browser: Any, url: str) -> Dict[str, Any]:
    """Fetch a URL through the CDP browser if given, else StealthyFetcher."""
    if browser is not None:
        try:
            return _fetch_cdp(browser, url)
        except Exception:
            pass
    return _fetch_stealth(url)


def _clean(text: Optional[str]) -> str:
    """Collapse whitespace and strip."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()
    """Collapse whitespace and strip."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _parse_name(raw: str) -> Dict[str, str]:
    """Split a full name into first/middle/last (best effort)."""
    parts = _clean(raw).split()
    out: Dict[str, str] = {"first": "", "middle": "", "last": ""}
    if not parts:
        return out
    out["first"] = parts[0]
    out["last"] = parts[-1] if len(parts) > 1 else ""
    if len(parts) > 2:
        out["middle"] = " ".join(parts[1:-1])
    return out


def _parse_born(raw: str) -> Dict[str, Optional[Any]]:
    """Parse 'Jan 1956' / 'Aug 1990' into month + year."""
    out: Dict[str, Optional[Any]] = {"birth_month": None, "birth_year": None}
    m = re.search(r"([A-Za-z]{3,9})\s+(\d{4})", _clean(raw))
    if m:
        out["birth_month"] = m.group(1)[:3].title()
        try:
            out["birth_year"] = int(m.group(2))
        except ValueError:
            pass
    return out


def _parse_age(raw: str) -> Optional[int]:
    m = re.search(r"(\d{1,3})", _clean(raw))
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _section_body(tree: Any, heading: str) -> Optional[Any]:
    """Return the panel-body element for a given <h2> section heading."""
    nodes = tree.xpath(
        f"//div[contains(@class, 'panel-heading')]"
        f"[.//h2[normalize-space()='{heading}']]"
        f"/following-sibling::div[contains(@class, 'panel-body')]"
    )
    return nodes[0] if nodes else None


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Parse a search results page into candidate dicts.

    Each candidate: name, born (month/year), age, city, state, relatives
    (names from the summary), detail_url, perma_link.
    """
    tree = lxml_html.fromstring(html)
    candidates: List[Dict[str, Any]] = []
    rows = tree.xpath("//table[@id='summaryResults']/tbody/tr")
    for row in rows:
        # Detail link (the profile URL) + perma-link.
        detail = row.xpath(".//a[contains(@class, 'detail-link')][1]/@href")
        perma = row.xpath(".//a[contains(@class, 'detail-link')][1]/@data-perma-link")
        detail_url = ""
        if detail:
            detail_url = detail[0]
            if not detail_url.startswith("http"):
                detail_url = BASE + detail_url
        # Field rows in the nested table.
        fields: Dict[str, str] = {}
        for tr in row.xpath(".//table[contains(@class, 'table-nested')]//tr"):
            cells = tr.xpath("./td")
            if len(cells) >= 2:
                label = _clean(cells[0].text_content()).rstrip(":")
                fields[label] = _clean(cells[1].text_content())
        name = fields.get("Name", "")
        born = _parse_born(fields.get("Born", "") or fields.get("Birth", ""))
        cand: Dict[str, Any] = {
            "name": name,
            "first": _parse_name(name)["first"],
            "middle": _parse_name(name)["middle"],
            "last": _parse_name(name)["last"],
            "birth_month": born["birth_month"],
            "birth_year": born["birth_year"],
            "age": _parse_age(fields.get("Age", "")),
            "city": "",
            "state": "",
            "relatives": [],
            "detail_url": detail_url,
            "perma_link": perma[0] if perma else "",
        }
        lives = fields.get("Lives in", "")
        if lives:
            m = re.match(r"(.+?),\s*([A-Z]{2})\b", lives)
            if m:
                cand["city"] = m.group(1).strip()
                cand["state"] = m.group(2)
        rel = fields.get("Related", "")
        if rel:
            cand["relatives"] = [r.strip() for r in rel.split(",") if r.strip()]
        if name and detail_url:
            candidates.append(cand)
    return candidates


def _parse_address_block(link: Any) -> Dict[str, Any]:
    """Parse a linked-record address anchor into structured fields.

    The anchor's HTML is: "1911 Spang Ave<br><strong>Terre Haute</strong>,
    <strong>IN</strong> 47805" — the <br> separates street from city, and
    the <strong> elements hold city and state. Using text_content() alone
    merges "Spang Ave" and "Terre Haute" without a separator, so the
    element structure is used instead.
    """
    addr: Dict[str, Any] = {
        "street": "", "city": "", "state": "", "zip": "",
        "county": "", "property": "", "date_range": "",
    }
    # Walk the anchor's children: text before <br> = street; <strong> = city/state.
    street_parts: List[str] = []
    strongs: List[str] = []
    tail = ""
    for node in link.iter():
        if node is link:
            if node.text:
                street_parts.append(node.text)
            continue
        if node.tag == "br":
            if node.tail:
                tail += node.tail
            continue
        if node.tag == "strong":
            strongs.append(_clean(node.text or ""))
            if node.tail:
                tail += node.tail
            continue
        if node.text:
            street_parts.append(node.text)
        if node.tail:
            tail += node.tail
    addr["street"] = _clean(" ".join(street_parts))
    if len(strongs) >= 1:
        addr["city"] = strongs[0]
    if len(strongs) >= 2:
        addr["state"] = strongs[1]
    if not addr["city"] or not addr["state"]:
        # Plain-text form: "Street<br>City, ST 47845".
        m = re.search(
            r"([A-Za-z][A-Za-z .'-]*?),\s*([A-Z]{2})\b", tail
        )
        if m:
            addr["city"] = addr["city"] or _clean(m.group(1))
            addr["state"] = addr["state"] or m.group(2)
    m = re.search(r"(\d{5}(?:-\d{4})?)", tail)
    if m:
        addr["zip"] = m.group(1)
    # Sibling detail lines (property, county, date range).
    parent = link.getparent()
    if parent is not None:
        for span in parent.xpath(".//span[contains(@class, 'dt-sb')]"):
            txt = _clean(span.text_content())
            if not txt:
                continue
            if re.match(r"\(\w{3} \d{4}.*\)", txt):
                addr["date_range"] = txt.strip("()")
            elif "County" in txt:
                addr["county"] = txt
            elif "$" in txt or "Bed" in txt or "Sq Ft" in txt:
                addr["property"] = txt
    return addr


def _parse_person_line(text: str) -> Dict[str, Any]:
    """Parse 'Michael Lee Conder Age 36, Born Aug 1990' into fields."""
    txt = _clean(text)
    person: Dict[str, Any] = {
        "name": "", "first": "", "middle": "", "last": "",
        "age": None, "birth_month": None, "birth_year": None,
    }
    m = re.match(r"(.+?)\s+Age\s+(\d+),?\s*Born\s+(.+)", txt, re.IGNORECASE)
    if m:
        person["name"] = m.group(1).strip()
        person["age"] = _parse_age(m.group(2))
        born = _parse_born(m.group(3))
        person["birth_month"] = born["birth_month"]
        person["birth_year"] = born["birth_year"]
    else:
        person["name"] = txt
    parts = _parse_name(person["name"])
    person.update(parts)
    return person


_PROPERTY_LABELS = {
    "bed": "bedrooms", "bath": "bathrooms", "sq ft": "sqft",
    "year built": "year_built", "approx. value": "approx_value", "aprox. value": "approx_value",
    "approx. equity": "approx_equity", "aprox. equity": "approx_equity", "last sale $": "last_sale_price",
    "last sale date": "last_sale_date", "type": "property_type",
    "ownership": "ownership", "land use": "land_use",
    "class": "property_class", "subdivision": "subdivision",
    "lot sq ft": "lot_sqft", "apn": "apn", "school": "school",
}


def _parse_property_record(sec: Any) -> Dict[str, Any]:
    """Parse the property-record label/value grid.

    Live FTN cells are single divs: ``Label<br/><b>value</b>``.
    Pair the label text with the bold value per cell; unknown
    labels are kept under a slugged key so no reported fact
    is dropped. The address record link (the property's own
    FTN page) rides along as ``record_url``.
    """
    record: Dict[str, Any] = {}
    for link in sec.xpath(".//a[contains(@href, '/records/people/address/')]"):
        href = (link.get("href") or "").strip()
        if href:
            record["record_url"] = urljoin(
                "https://www.familytreenow.com", href
            )
            break
    for cell in sec.xpath(".//div[.//b]"):
        bolds = cell.xpath("./b")
        if not bolds:
            continue
        label = _clean(cell.xpath("./text()")[0]) if cell.xpath("./text()") else ""
        value = _clean(bolds[0].text_content())
        if not label or not value or value.upper() == "N/A":
            continue
        key = _PROPERTY_LABELS.get(label.strip().lower())
        if key is None:
            key = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
        if key:
            record[key] = value
    return record


def parse_profile_html(html: str) -> Dict[str, Any]:
    """Parse a person detail page into structured data."""
    tree = lxml_html.fromstring(html)
    out: Dict[str, Any] = {
        "name": "", "first": "", "middle": "", "last": "",
        "birth_month": None, "birth_year": None, "age": None,
        "aliases": [], "current_address": None, "past_addresses": [],
        "phones": [], "relatives": [], "associates": [],
        "collected_at": None,
    }
    # Title carries "Name - City, State - (phone)".
    title = tree.xpath("//title/text()")
    if title:
        name_part = _clean(title[0]).split(" - ")[0]
        out["name"] = name_part
        out.update(_parse_name(name_part))
    # Header fields: Born / Age (in the top summary block).
    body_text = _clean(tree.xpath("//body")[0].text_content()) if tree.xpath("//body") else ""
    m = re.search(r"Born\s*([A-Za-z]{3,9}\s+\d{4})", body_text)
    if m:
        born = _parse_born(m.group(1))
        out["birth_month"] = born["birth_month"]
        out["birth_year"] = born["birth_year"]
    m = re.search(r"Age\s*\n?\s*(\d{1,3})", body_text)
    if m:
        out["age"] = _parse_age(m.group(1))
    # Associated Names.
    sec = _section_body(tree, "Associated Names")
    if sec is not None:
        for node in sec.xpath(".//*[self::a or self::span or self::div]"):
            txt = _clean(node.text_content())
            if txt and txt != out["name"] and "TruePeopleSearch" not in txt:
                if txt not in out["aliases"]:
                    out["aliases"].append(txt)
    # Current Address.
    sec = _section_body(tree, "Current Address")
    if sec is not None:
        links = sec.xpath(".//a[contains(@class, 'linked-record')]")
        if links:
            out["current_address"] = _parse_address_block(links[0])
    # Past Addresses.
    sec = _section_body(tree, "Past Addresses")
    if sec is not None:
        for link in sec.xpath(".//a[contains(@class, 'linked-record')]"):
            out["past_addresses"].append(_parse_address_block(link))
    # Phone Numbers.
    sec = _section_body(tree, "Phone Numbers")
    if sec is not None:
        for link in sec.xpath(".//a[contains(@class, 'linked-record')]"):
            number = _clean(link.text_content())
            if not number:
                continue
            phone: Dict[str, Any] = {
                "number": number, "type": "", "carrier": "",
                "last_reported": "", "is_primary": False,
            }
            # Type is the <span class="smaller"> right after the link.
            siblings = link.xpath("./following-sibling::span[contains(@class, 'smaller')]")
            if siblings:
                phone["type"] = _clean(siblings[0].text_content())
            # The phone's own cell is the nearest ancestor div.col-md-6;
            # its <span class="dt-sb"> lines hold last-reported, carrier,
            # and the "Possible Primary Phone" flag for THIS number only.
            cell = link.xpath("./ancestor::div[contains(@class, 'col-md-6')][1]")
            if cell:
                for span in cell[0].xpath(".//span[contains(@class, 'dt-sb')]"):
                    txt = _clean(span.text_content())
                    if not txt:
                        continue
                    if txt.startswith("Last reported"):
                        phone["last_reported"] = txt.replace("Last reported", "").strip()
                    elif "Possible Primary Phone" in txt:
                        phone["is_primary"] = True
                    elif txt and not phone["carrier"]:
                        phone["carrier"] = txt
            out["phones"].append(phone)
    # Possible Relatives / Associates. Each person entry is a
    # linked-record anchor to their own FTN profile; capture
    # the URL so a later run on that person direct-fetches it
    # instead of searching into a namesake.
    for heading, key in (("Possible Relatives", "relatives"), ("Possible Associates", "associates")):
        sec = _section_body(tree, heading)
        if sec is None:
            continue
        people: List[Dict[str, Any]] = []
        for link in sec.xpath(".//a[contains(@class, 'linked-record')]"):
            name = _clean(link.text_content())
            if not name or name in _SECTIONS or "Background Report" in name:
                continue
            cell = link.xpath(
                "./ancestor::div[contains(@class, 'col-md-6')][1]"
            )
            cell_text = _clean(cell[0].text_content()) if cell else name
            m = re.search(
                r"Age\s+(\d+),?\s*Born\s+([A-Za-z]{3,9}\s+\d{4})",
                cell_text,
            )
            line = (
                f"{name} Age {m.group(1)}, Born {m.group(2)}" if m else name
            )
            person = _parse_person_line(line)
            href = (link.get("href") or "").strip()
            if href:
                person["url"] = urljoin(
                    "https://www.familytreenow.com", href
                )
            people.append(person)
        if not people:
            # Fallback: text-only layout (no anchors rendered).
            text = _clean(sec.text_content())
            for m in re.finditer(
                r"([A-Z][A-Za-z .'-]+?)\s+Age\s+(\d+),?\s*Born\s+([A-Za-z]{3,9}\s+\d{4})",
                text,
            ):
                name = m.group(1).strip()
                if name in _SECTIONS or "Background Report" in name:
                    continue
                people.append(_parse_person_line(
                    f"{name} Age {m.group(2)}, Born {m.group(3)}"
                ))
        out[key] = people
    # Current Address Property Record: structured property
    # facts (beds/baths/value/APN/ownership...) for the
    # current address, attached to current_address.
    sec = _section_body(tree, "Current Address Property Record")
    if sec is not None and out.get("current_address"):
        record = _parse_property_record(sec)
        if record:
            out["current_address"]["property_record"] = record
    from name_variants import now_iso

    out["collected_at"] = now_iso()
    return out


def _facts_from_args(
    first: str,
    last: str,
    citystatezip: str = "",
    age: Optional[int] = None,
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
    city = ""
    state = ""
    if citystatezip:
        bits = [b.strip() for b in citystatezip.split(",")]
        city = bits[0] if bits else ""
        if len(bits) > 1:
            m = re.match(r"([A-Za-z]{2})\b", bits[1])
            state = m.group(1).upper() if m else ""
    return pv.SubjectFacts.from_dict({
        "first": parts["first"] or first,
        "last": parts["last"] or last,
        "middle_names": [
            m.title() if len(m) > 1 else m.upper() for m in parts["middles"]
        ],
        "age": age,
        "cities": [city] if city else [],
        "states": [state] if state else [],
    })


def _verification_candidate(cand: Dict[str, Any]) -> Dict[str, Any]:
    """Adapt an FTN search candidate to verifier fields."""
    return {
        "name": cand.get("name") or "",
        "aliases": [],
        "age": cand.get("age"),
        "birth_year": cand.get("birth_year"),
        "cities": [cand["city"]] if cand.get("city") else [],
        "states": [cand["state"]] if cand.get("state") else [],
        "places": [{
            "city": cand.get("city"), "state": cand.get("state"),
        }] if (cand.get("city") or cand.get("state")) else [],
        "addresses": [],
        "streets": [],
        "phones": [],
        "emails": [],
        "partial_phones": [],
        "partial_emails": [],
        "relatives": [str(r) for r in cand.get("relatives") or [] if r],
        "searched_surname": str(cand.get("searched_surname") or ""),
    }


def _verification_profile(
    profile: Dict[str, Any], searched_surname: str = ""
) -> Dict[str, Any]:
    """Adapt an FTN detail profile to verifier fields."""
    cities: List[str] = []
    states: List[str] = []
    streets: List[str] = []
    places: List[Dict[str, Any]] = []
    address_dicts: List[Dict[str, Any]] = []
    addresses = []
    if profile.get("current_address"):
        addresses.append(profile["current_address"])
    addresses.extend(profile.get("past_addresses") or [])
    for addr in addresses:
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
    relatives = [
        str(p.get("name")) for p in profile.get("relatives") or [] if p.get("name")
    ]
    relatives += [
        str(p.get("name")) for p in profile.get("associates") or [] if p.get("name")
    ]
    return {
        "name": profile.get("name") or "",
        "aliases": list(profile.get("aliases") or []),
        "age": profile.get("age"),
        "birth_year": profile.get("birth_year"),
        "cities": cities,
        "states": states,
        "places": places,
        "addresses": address_dicts,
        "streets": streets,
        "phones": [
            str(p.get("number")) for p in profile.get("phones") or [] if p.get("number")
        ],
        "emails": [],
        "partial_phones": [],
        "partial_emails": [],
        "relatives": relatives,
        "searched_surname": str(searched_surname or ""),
    }


def _score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int],
    city: str,
) -> int:
    """Verification ranking score 0..100 for a search candidate.

    Kept for compatibility; selection is rule-based via
    person_verification, not score-threshold-based.
    """
    facts = _facts_from_args(first, last, city, age)
    verdict = pv.verify_candidate(facts, _verification_candidate(cand))
    return int(round(verdict["score"] * 100))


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
    single-surname search exactly, including the nickname
    retry's formal first name), then one entry per distinct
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


def _direct_fetch_with(browser: Any, direct_url: str, first: str,
                       last: str, citystatezip: str = "",
                       age: Optional[int] = None,
                       subject_facts: Optional[Dict[str, Any]] = None
                       ) -> Dict[str, Any]:
    """Fetch a stored FTN profile URL directly; verify, never search.

    The profile faces the full person-verification gate. A
    contradicting profile returns ``no_verified_match`` with a
    ``detail_verdict`` so the caller flags the URL suspect.
    """
    prof = _fetch_any(browser, direct_url)
    if prof["status"] != 200:
        return {
            "status": "profile_error",
            "error": f"profile HTTP {prof['status']}",
            "search_url": direct_url,
            "direct_fetch": True, "direct_url": direct_url,
            "candidates": [], "searched_names": [],
        }
    profile = parse_profile_html(prof["html"] or "")
    profile["detail_url"] = direct_url
    profile["record_url"] = direct_url
    facts = _facts_from_args(
        first, last, citystatezip, age, subject_facts=subject_facts
    )
    detail_verdict = pv.verify_candidate(
        facts, _verification_profile(profile, "")
    )
    selected = {
        "name": profile.get("name") or "",
        "detail_url": direct_url,
        "record_url": direct_url,
        "score": detail_verdict["score"],
        "verification": detail_verdict,
    }
    _annotate_candidate(selected, None)
    if not detail_verdict["verified"]:
        return {
            "status": "no_verified_match",
            "search_url": direct_url,
            "direct_fetch": True, "direct_url": direct_url,
            "candidates": [selected], "searched_names": [],
            "verification": {
                "verified": False, "ambiguous": False,
                "chosen_verdict": None,
                "candidate_verdicts": [detail_verdict],
                "detail_verdict": detail_verdict,
                "searched_names": [],
            },
        }
    profile["verification"] = detail_verdict
    return {
        "status": "success",
        "search_url": direct_url,
        "direct_fetch": True, "direct_url": direct_url,
        "record_url": direct_url,
        "candidates": [selected],
        "selected": selected,
        "person": profile, "searched_names": [],
        "verification": {
            "verified": True, "ambiguous": False,
            "chosen_verdict": detail_verdict,
            "candidate_verdicts": [detail_verdict],
            "searched_names": [],
        },
    }


def _search_person_with(browser: Any, first: str, middle: str = "", last: str = "",
                        citystatezip: str = "", age: Optional[int] = None,
                        subject_facts: Optional[Dict[str, Any]] = None,
                        direct_url: Optional[str] = None) -> Dict[str, Any]:
    """Search FamilyTreeNow using an existing browser session.

    Only a candidate that passes the person-verification gate has
    its profile fetched, and the profile is re-verified before it
    is returned. Statuses: "success" (verified profile),
    "no_verified_match" (candidates existed but none verified, or
    the profile contradicted the card), "no_results", "error",
    "profile_error".

    Track J: every known surname variant is searched with the
    same city/state, candidates are annotated with the surname
    that produced them, pooled and deduped, and the gate runs
    once over the pool. A failed variant search never discards
    candidates pooled from other surnames; only failure on
    every form errors (a lone form's fetch exception still
    propagates, as before).
    """
    if direct_url:
        return _direct_fetch_with(
            browser, direct_url, first, last, citystatezip, age,
            subject_facts=subject_facts,
        )

    def _form_url(entry: Dict[str, Any]) -> str:
        return (
            f"{BASE}/search/genealogy/results"
            f"?first={quote_plus(entry['first'])}"
            f"&last={quote_plus(entry['last'])}"
            f"&citystatezip={quote_plus(citystatezip)}"
        )

    plan = _search_plan(first, last, subject_facts)
    search_url = _form_url(plan[0])
    # Warm up on the homepage (establishes session/cookies like a human).
    _fetch_any(browser, f"{BASE}/")
    time.sleep(2)
    attempted: List[Dict[str, Any]] = []
    pooled: List[Dict[str, Any]] = []
    failures: List[Any] = []
    any_success = False
    for entry in plan:
        attempted.append(entry)
        try:
            page = _fetch_any(browser, _form_url(entry))
            if page["status"] != 200:
                failures.append(("http", page["status"]))
                continue
            any_success = True
            html = page["html"] or ""
            low = html.lower()
            if "no results" in low or "did not find" in low:
                continue
            form_candidates = parse_search_html(html)
        except Exception as exc:  # noqa: BLE001 - isolate per-form failure
            failures.append(("exc", exc))
            continue
        for cand in form_candidates:
            cand["record_url"] = cand.get("detail_url") or None
            _annotate_candidate(cand, entry)
            pooled.append(cand)
    searched_names = _searched_names(attempted)
    if not any_success:
        if len(plan) == 1 and failures and failures[0][0] == "exc":
            raise failures[0][1]
        if failures and failures[0][0] == "http":
            return {
                "status": "error",
                "error": f"search HTTP {failures[0][1]}",
                "search_url": search_url,
                "searched_names": searched_names,
            }
        return {
            "status": "error",
            "error": str(failures[0][1]) if failures else "search failed",
            "search_url": search_url,
            "searched_names": searched_names,
        }
    if not pooled:
        return {
            "status": "no_results", "search_url": search_url,
            "candidates": [], "searched_names": searched_names,
        }
    candidates = pv.dedupe_pooled_candidates(pooled)
    for cand in candidates:
        cand.setdefault("also_found_via", [])
    facts = _facts_from_args(
        first, last, citystatezip, age, subject_facts=subject_facts
    )
    adapted = [_verification_candidate(cand) for cand in candidates]
    selection = pv.select_verified(facts, adapted)
    for cand, verdict in zip(candidates, selection["verdicts"]):
        cand["score"] = verdict["score"]
        cand["verification"] = verdict
    verification = pv.verification_block(selection)
    verification["searched_names"] = searched_names
    if selection["chosen"] is None:
        return {
            "status": "no_verified_match",
            "search_url": search_url,
            "candidates": candidates,
            "verification": verification,
            "searched_names": searched_names,
        }
    best = candidates[selection["chosen_index"]]
    # Pause before opening the profile (DataDome watches click timing).
    time.sleep(3)
    prof = _fetch_any(browser, best["detail_url"])
    if prof["status"] != 200:
        return {
            "status": "profile_error",
            "error": f"profile HTTP {prof['status']}",
            "candidates": candidates,
            "selected": best,
            "verification": verification,
            "searched_names": searched_names,
        }
    profile = parse_profile_html(prof["html"] or "")
    profile["detail_url"] = best["detail_url"]
    profile["perma_link"] = best.get("perma_link", "")
    # The profile can contradict the card (different age, unrelated
    # relatives/addresses). Re-verify before trusting it.
    detail_verdict = pv.verify_candidate(
        facts,
        _verification_profile(
            profile, str(best.get("searched_surname") or "")
        ),
    )
    if not detail_verdict["verified"]:
        verification = {
            "verified": False,
            "ambiguous": False,
            "chosen_verdict": None,
            "candidate_verdicts": selection["verdicts"],
            "detail_verdict": detail_verdict,
            "searched_names": searched_names,
        }
        return {
            "status": "no_verified_match",
            "search_url": search_url,
            "candidates": candidates,
            "verification": verification,
            "searched_names": searched_names,
        }
    verification["chosen_verdict"] = detail_verdict
    profile["verification"] = detail_verdict
    profile["record_url"] = best["detail_url"]
    return {
        "status": "success",
        "search_url": search_url,
        "record_url": best["detail_url"],
        "direct_fetch": False, "direct_url": None,
        "candidates": candidates,
        "selected": best,
        "person": profile,
        "verification": verification,
        "searched_names": searched_names,
    }


def search_person(
    first: str,
    middle: str = "",
    last: str = "",
    citystatezip: str = "",
    age: Optional[int] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
    direct_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Search FamilyTreeNow and return the verified person's profile.

    Returns a dict with status + candidates + the verified
    person's structured profile (or an error). Rate-limit
    friendly: one search per surname variant + one profile
    fetch per call, with pauses between them. Surname-variant
    searches pool into one verification pass (Track J).

    Opens a Chrome session (connects to Mat's running Chrome, or launches
    one and closes it when done) and runs the lookup inside it.

    Nickname fallback: if no candidates (or no verified match)
    and the first name is a known nickname (e.g. Jim), retry with
    the formal name (James); the retry is returned only when it
    verifies.
    """
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            result = _search_person_with(
                browser, first, middle, last, citystatezip, age,
                subject_facts=subject_facts, direct_url=direct_url,
            )
    except Exception:
        result = _search_person_with(
            None, first, middle, last, citystatezip, age,
            subject_facts=subject_facts, direct_url=direct_url,
        )
    if direct_url:
        # Direct fetch is authoritative: no nickname re-search
        # behind a rejected stored record.
        return result
    no_match = (
        result.get("status") == "no_verified_match"
        or (
            result.get("status") in ("no_results", "error")
            and not result.get("candidates")
        )
    )
    if no_match:
        try:
            from name_variants import formal_first_name

            formal = formal_first_name(first)
            if formal and formal.lower() != (first or "").strip().lower():
                try:
                    from chrome_cdp import ChromeSession

                    with ChromeSession() as browser:
                        retry = _search_person_with(
                            browser, formal, middle, last, citystatezip, age,
                            subject_facts=subject_facts,
                        )
                except Exception:
                    retry = _search_person_with(
                        None, formal, middle, last, citystatezip, age,
                        subject_facts=subject_facts,
                    )
                if retry.get("status") == "success":
                    retry["name_variant_used"] = True
                    retry["requested_name"] = f"{first} {last}".strip()
                    retry["searched_name"] = f"{formal} {last}".strip()
                    return retry
        except Exception:
            pass
    return result
