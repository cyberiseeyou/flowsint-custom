"""AnyWho people search (T82).

Drives anywho.com from Mat's real Chrome via CDP. Search results
live at /people/{first+last}[/{state-slug}/{city-slug}] as report
cards; each card's View Details link opens a profile page with
phone prefixes + carriers, masked emails, address history with
year ranges, relatives with ages, and online-presence data.

Candidates are scored (name/alias, age, city/state) and only the
best card's detail page is parsed (selected-only rule). Free-tier
masking is recorded as partial data: phone prefixes with carrier
and city, emails as first-letter + domain, addresses without
house numbers — completions are never fabricated.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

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
            "name": "", "age": None, "aliases": [], "detail_url": href,
            "lives_in": None, "previous": [], "phone_prefixes": [],
            "related": [], "counts": {},
        }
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

    m = re.search(r"Email Contacts \(\d+\)(.+?)Address History", text)
    if m:
        for em in re.finditer(r"(\w)\s*@([\w.-]+)\s+(\w+)\s*•\s*(\d+)\s+Profiles?", m.group(1)):
            out["masked_emails"].append({
                "masked": f"{em.group(1)}@{em.group(2)}",
                "provider": em.group(3),
                "profiles": int(em.group(4)),
            })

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


def score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> float:
    """Score an AnyWho candidate 0..1 against known facts."""
    score = 0.0
    target = f"{first} {last}".strip().lower()
    names = [str(cand.get("name") or "").lower()] + [
        a.lower() for a in cand.get("aliases") or []
    ]
    if target in names:
        score += 0.45
    elif any(last.lower() in n for n in names):
        score += 0.2
    if age is not None and cand.get("age") is not None:
        if abs(int(cand["age"]) - int(age)) <= 1:
            score += 0.3
        elif abs(int(cand["age"]) - int(age)) > 3:
            score -= 0.2
    places = set()
    if cand.get("lives_in"):
        places.add((cand["lives_in"].get("city") or "").lower())
    for addr in cand.get("previous") or []:
        places.add((addr.get("city") or "").lower())
    if city and city.lower() in places:
        score += 0.15
    if state and cand.get("lives_in") and (cand["lives_in"].get("state") or "").upper() == state.upper():
        score += 0.1
    return max(0.0, min(1.0, score))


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
            html = page.content()
            waited = wait_ms
            while _is_interstitial(html) and waited < timeout_ms:
                page.wait_for_timeout(2000)
                waited += 2000
                html = page.content()
            if not _is_interstitial(html):
                page.wait_for_timeout(1500)
                html = page.content()
            return html
        finally:
            page.close()


def search_person(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> Dict[str, Any]:
    """Search AnyWho for a person; parse the best candidate's detail.

    Returns:
        Dict with candidates (scored), chosen (card + detail merged),
        search_url, error. Never raises.
    """
    first, last = (first or "").strip(), (last or "").strip()
    slug = f"{quote(first.lower())}+{quote(last.lower())}"
    url = f"{BASE}/people/{slug}"
    if state and _STATE_NAMES.get(state.upper()):
        url += f"/{_STATE_NAMES[state.upper()]}"
        if city:
            url += f"/{quote(city.lower().replace(' ', '+'), safe='+')}"
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "search_url": url, "error": None,
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result
    try:
        html = _fetch_cdp(url)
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
    candidates = parse_search_html(html)
    for cand in candidates:
        cand["score"] = round(score_candidate(cand, first, last, age, city, state), 3)
    candidates.sort(key=lambda c: c["score"], reverse=True)
    result["candidates"] = candidates
    if not candidates or candidates[0]["score"] < 0.5:
        return result
    chosen = dict(candidates[0])
    detail_url = chosen.get("detail_url") or ""
    if detail_url.startswith("/"):
        detail_url = BASE + detail_url
    try:
        detail_html = _fetch_cdp(detail_url)
        if detail_html:
            chosen["detail"] = parse_detail_html(detail_html)
    except Exception as exc:  # noqa: BLE001
        logger.warning("anywho detail fetch failed: %s", exc)
    result["chosen"] = chosen
    return result
