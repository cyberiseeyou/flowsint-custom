"""That's Them people search (T83).

Drives thatsthem.com from Mat's real Chrome via CDP (the shared
bot-avoidance pattern). The /name/{First}-{Last} page renders one
``div.record`` card per candidate person inline — no detail-page
click needed. Candidates are scored against what is already known
(name/alias match, birth year, age, city/state) and only the best
candidate above threshold is returned as chosen (selected-only
rule).

Free-tier reality (verified live 2026-12-01): birth month/year,
age, aliases, city/state, address street names + city/state/ZIP,
family names, phone area/exchange prefixes, and email
first-letter+domain are visible. Full phone numbers, house
numbers, and full emails are masked server-side (the saved page
carries only prefix text and redaction spans — attribute/script/
meta scan on 2026-12-01 found no encoded full digits). The parser
still scans card attributes (tel: hrefs, data-*, title) for full
NANP numbers and records them when actually present; otherwise it
records prefixes and masked emails as partial data and never
fabricates completions.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import partial_identifiers as pi

logger = logging.getLogger(__name__)

BASE = "https://thatsthem.com"
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june",
         "july", "august", "september", "october", "november", "december"]
    )
}
_SECTION_LABELS = [
    "phone numbers", "current address", "previous addresses",
    "email addresses", "family", "associates",
]


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    text = el.get_text("|", strip=True)
    return [s.strip() for s in text.split("|") if s.strip()]


def _parse_addresses(segments: List[str]) -> List[Dict[str, str]]:
    """Parse 'Street | City, ST ZIP' segment pairs into addresses."""
    out: List[Dict[str, str]] = []
    i = 0
    city_re = re.compile(r"^(.+?),\s*([A-Z]{2})\s*(\d{5})?$")
    while i < len(segments):
        seg = segments[i]
        if "uncover" in seg.lower() or "reveal" in seg.lower():
            i += 1
            continue
        m = city_re.match(seg)
        if m:
            street = segments[i - 1] if i > 0 and not city_re.match(segments[i - 1]) else ""
            out.append({
                "street": street,
                "city": m.group(1).strip(),
                "state": m.group(2),
                "zip": m.group(3) or "",
                "partial": True,
            })
            i += 1
            continue
        i += 1
    # Dedupe identical addresses (current often repeats in previous).
    seen = set()
    deduped = []
    for addr in out:
        key = (addr["street"].lower(), addr["city"].lower(), addr["zip"])
        if key not in seen:
            seen.add(key)
            deduped.append(addr)
    return deduped


_FULL_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[-. ]?)?\(?([2-9]\d{2})\)?[-. ]?([2-9]\d{2})[-. ]?(\d{4})\b"
)


def _full_phones_in_card(card: Any) -> List[str]:
    """Return full NANP numbers actually present in card attributes.

    Scans href (tel:), data-*, title, and aria-label attributes for
    complete 10-digit numbers. Masked prefix text never matches, so
    an empty list means the page truly carries no full digits.
    """
    found: List[str] = []
    for el in card.find_all(True):
        for key, value in (el.attrs or {}).items():
            if key in ("class", "style", "id"):
                continue
            text = " ".join(value) if isinstance(value, list) else str(value)
            for m in _FULL_PHONE_RE.finditer(text):
                number = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
                if number not in found:
                    found.append(number)
    return found


def parse_record(card: Any) -> Dict[str, Any]:
    """Parse one That's Them record card into structured fields."""
    segments = _segments(card)
    text = " ".join(segments)
    h2 = card.find("h2")
    name = h2.get_text(" ", strip=True) if h2 else ""

    aliases: List[str] = []
    m = re.search(r"Known as:\s*(.+?)\s+Lives in", text)
    if m:
        aliases = [
            a.strip() for a in m.group(1).split("•") if a.strip()
        ]

    city = state = None
    m = re.search(r"Lives in\s+(.+?),\s*([A-Z]{2})\b", text)
    if m:
        city, state = m.group(1).strip(), m.group(2)

    birth_month = birth_year = age = None
    m = re.search(r"Born\s+([A-Za-z]+)\s+(\d{4})\s*\((\d+)\s+years old\)", text)
    if m:
        birth_month = _MONTHS.get(m.group(1).lower())
        birth_year = int(m.group(2))
        age = int(m.group(3))

    # Split segments into labeled sections.
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for seg in segments:
        low = seg.lower().rstrip(":")
        if low in _SECTION_LABELS:
            current = low
            sections[current] = []
            continue
        if current:
            sections[current].append(seg)

    phone_prefixes = [
        s for s in sections.get("phone numbers", [])
        if re.match(r"^\d{3}-\d{3}-?$", s)
    ]
    # Masked emails render as two segments: "m" + "@yahoo.com".
    masked_emails: List[str] = []
    email_segs = sections.get("email addresses", [])
    for idx, seg in enumerate(email_segs):
        if seg.startswith("@") and idx > 0 and len(email_segs[idx - 1]) <= 2:
            masked_emails.append(f"{email_segs[idx - 1]}{seg}")
        elif "@" in seg and not seg.startswith("@"):
            masked_emails.append(seg)

    def _names_from(section: List[str]) -> List[str]:
        names: List[str] = []
        for seg in section:
            low = seg.lower()
            if low.startswith("view profile") or low in (
                "demographics", "household", "interests",
            ):
                break
            tokens = seg.split()
            if (
                2 <= len(tokens) <= 4
                and all(t[0].isupper() for t in tokens if t[0].isalpha())
                and not any(ch.isdigit() for ch in seg)
                and len(seg) < 40
            ):
                names.append(seg)
        return names

    family = _names_from(sections.get("family", []))
    associates = _names_from(sections.get("associates", []))

    partial_phones = []
    for prefix in dict.fromkeys(phone_prefixes):
        parsed = pi.parse_partial_phone(prefix)
        if parsed:
            partial_phones.append(parsed)
    partial_emails = []
    for masked in dict.fromkeys(masked_emails):
        parsed = pi.parse_partial_email(masked)
        if parsed:
            partial_emails.append(parsed)

    return {
        "name": name,
        "aliases": aliases,
        "city": city,
        "state": state,
        "birth_month": birth_month,
        "birth_year": birth_year,
        "age": age,
        "phone_prefixes": list(dict.fromkeys(phone_prefixes)),
        "partial_phones": partial_phones,
        "partial_emails": partial_emails,
        "phones_full": _full_phones_in_card(card),
        "current_address": (
            (_parse_addresses(sections.get("current address", [])) or [None])[0]
        ),
        "previous_addresses": _parse_addresses(
            sections.get("previous addresses", [])
        ),
        "masked_emails": list(dict.fromkeys(masked_emails)),
        "family": family,
        "associates": associates,
    }


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Parse all candidate records from a That's Them results page."""
    soup = _soup(html)
    cards = soup.select("div.record")
    candidates: List[Dict[str, Any]] = []
    for card in cards:
        try:
            rec = parse_record(card)
        except Exception as exc:  # noqa: BLE001 - drop bad cards, keep run
            logger.warning("thatsthem card parse failed: %s", exc)
            continue
        if rec.get("name"):
            candidates.append(rec)
    return candidates


def score_candidate(
    cand: Dict[str, Any],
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
) -> float:
    """Score a candidate 0..1 against known subject facts.

    Masked identifiers partially verify a candidate: a phone prefix
    or masked email consistent with a known full value (or with a
    previously stored partial) adds corroboration — strong +0.2,
    weak +0.1. Conflicts never subtract: a person holds multiple
    lines, so a non-matching mask is not evidence against identity.
    """
    score = 0.0
    target = f"{first} {last}".strip().lower()
    names = [str(cand.get("name") or "").lower()] + [
        a.lower() for a in cand.get("aliases") or []
    ]
    if target in names:
        score += 0.45
    elif any(last.lower() in n and first.lower()[:3] in n for n in names):
        score += 0.25
    if birth_year and cand.get("birth_year") == birth_year:
        score += 0.3
    elif birth_year and cand.get("birth_year"):
        score -= 0.3
    if age is not None and cand.get("age") is not None:
        if abs(int(cand["age"]) - int(age)) <= 1:
            score += 0.15
        elif abs(int(cand["age"]) - int(age)) > 3:
            score -= 0.15
    places = {(cand.get("city") or "").lower()}
    for addr in cand.get("previous_addresses") or []:
        places.add((addr.get("city") or "").lower())
    if city and city.lower() in places:
        score += 0.1
    if state and (cand.get("state") or "").upper() == state.upper():
        score += 0.05
    corroboration = partial_corroboration(
        cand, known_phones, known_emails,
        known_partial_phones, known_partial_emails,
    )
    cand["partial_corroboration"] = corroboration
    if corroboration["tier"] == "strong":
        score += 0.2
    elif corroboration["tier"] == "weak":
        score += 0.1
    return max(0.0, min(1.0, score))


def partial_corroboration(
    cand: Dict[str, Any],
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Corroboration of a candidate's masks against known identifiers.

    Checks candidate partials against known full values and against
    previously stored partials (mask-vs-mask agreement).
    """
    result = pi.corroborate(
        cand.get("partial_phones") or [],
        cand.get("partial_emails") or [],
        known_phones or [],
        known_emails or [],
    )
    tiers = [result["tier"]]
    for cp in cand.get("partial_phones") or []:
        for kp in known_partial_phones or []:
            check = pi.phone_partials_check(cp, kp)
            if check["verdict"] == "consistent":
                tiers.append(check["strength"])
                result["evidence"].append(
                    f"phone partial {cp.get('raw')} agrees with stored "
                    f"partial {kp.get('raw')} on overlapping digits"
                )
    if "strong" in tiers or tiers.count("weak") >= 2:
        result["tier"] = "strong"
    elif "weak" in tiers:
        result["tier"] = "weak"
    return result


def _page_content(page: Any, attempts: int = 5) -> str:
    """Read page HTML, retrying through navigation races.

    Playwright raises "Unable to retrieve content because the page
    is navigating" when content() lands mid-navigation (redirects,
    late script navigations). Wait for the page to settle and retry
    instead of failing the fetch.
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


def _fetch_cdp(url: str, wait_selector: str = "div.record") -> Optional[str]:
    """Fetch a That's Them page via Mat's real Chrome; tab closed after."""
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
            try:
                page.wait_for_selector(wait_selector, timeout=20000)
            except Exception:  # noqa: BLE001 - zero-result pages have no cards
                page.wait_for_timeout(3000)
            page.wait_for_timeout(1500)
            return _page_content(page)
        finally:
            page.close()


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
) -> Dict[str, Any]:
    """Search That's Them for a person; return scored candidates + best.

    Known full/partial identifiers partially verify candidates:
    masks consistent with them raise the candidate's score and are
    reported per candidate as ``partial_corroboration``.

    Returns:
        Dict with candidates (each with score), chosen (best at or
        above 0.5, else None), search_url, and error. Never raises.
    """
    first, last = (first or "").strip(), (last or "").strip()
    url = f"{BASE}/name/{quote(first)}-{quote(last)}"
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
    candidates = parse_search_html(html)
    for cand in candidates:
        cand["score"] = round(
            score_candidate(
                cand, first, last, birth_year, age, city, state,
                known_phones=known_phones, known_emails=known_emails,
                known_partial_phones=known_partial_phones,
                known_partial_emails=known_partial_emails,
            ), 3
        )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    result["candidates"] = candidates
    if candidates and candidates[0]["score"] >= 0.5:
        result["chosen"] = candidates[0]
    return result


def search_phone(phone: str) -> Dict[str, Any]:
    """Reverse phone lookup on That's Them (records when present)."""
    digits = re.sub(r"\D", "", phone or "")
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "error": None, "search_url": None,
    }
    if len(digits) != 10:
        result["error"] = "10-digit US number required"
        return result
    url = f"{BASE}/phone/{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    result["search_url"] = url
    try:
        html = _fetch_cdp(url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    result["candidates"] = parse_search_html(html)
    if result["candidates"]:
        result["chosen"] = result["candidates"][0]
    return result
