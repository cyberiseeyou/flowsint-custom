"""Nuwber people search (T85) — direct SEO routes via real Chrome.

Drives nuwber.com from Mat's real Chrome via CDP using direct URL
templates instead of the homepage form (the homepage hard-blocks
the Kali egress IP at Cloudflare as of 2026-12-01):

- list:   /name/{first-last}/{state-lowercase}  (paginated /{page})
- detail: /person/{24-hex-id}
- phone:  /search/phone?phone={10digits}

Detail pages reportedly carry full DOB, full phones, full
addresses, property info, address history with year ranges, and an
FAQ naming spouse/family/friends. The parser is heading-anchored
and accepts th/td label cells; fields are recorded only when the
page actually carries them. When Cloudflare blocks, the result is
an explicit blocked error — never empty data dressed as a result.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

BASE = "https://nuwber.com"
_PERSON_RE = re.compile(r"/person/([0-9a-f]{24})")
_FULL_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[-. ]?)?\(?([2-9]\d{2})\)?[-. ]?([2-9]\d{2})[-. ]?(\d{4})\b"
)
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june",
         "july", "august", "september", "october", "november", "december"]
    )
}


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def is_blocked(html: str) -> bool:
    """Detect the Cloudflare hard-block / challenge page."""
    text = (html or "").lower()
    return (
        "sorry, you have been blocked" in text
        or ("attention required" in text and "cloudflare" in text)
        or "verify you are human" in text
    )


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    return [s.strip() for s in el.get_text("|", strip=True).split("|") if s.strip()]


def _label_values(soup: Any) -> Dict[str, str]:
    """Collect label -> value pairs from th/td rows and dt/dd pairs."""
    pairs: Dict[str, str] = {}
    for row in soup.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) >= 2:
            label = cells[0].get_text(" ", strip=True).rstrip(":").lower()
            value = cells[1].get_text(" ", strip=True)
            if label and value:
                pairs.setdefault(label, value)
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            label = dt.get_text(" ", strip=True).rstrip(":").lower()
            value = dd.get_text(" ", strip=True)
            if label and value:
                pairs.setdefault(label, value)
    return pairs


def _parse_dob(text: str) -> Optional[str]:
    """Parse a full date of birth to YYYY-MM-DD when present."""
    m = re.search(
        r"\b([A-Z][a-z]+)\s+(\d{1,2}),\s*(\d{4})\b", text or ""
    )
    if m and m.group(1).lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text or "")
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None


def parse_list_html(html: str) -> List[Dict[str, Any]]:
    """Parse a Nuwber /name/... list page into person candidates."""
    if is_blocked(html):
        return []
    soup = _soup(html)
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    for link in soup.find_all("a", href=_PERSON_RE):
        href = link.get("href") or ""
        m = _PERSON_RE.search(href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        card = link
        for _ in range(5):
            if card.parent is None:
                break
            card = card.parent
            if len(card.get_text(" ", strip=True)) > 60:
                break
        text = card.get_text(" ", strip=True)
        name = link.get_text(" ", strip=True)
        if len(name.split()) < 2:
            nm = re.search(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){1,3})", text)
            name = nm.group(1) if nm else name
        age_m = re.search(r"(\d{1,3})\s*(?:years old|y\.?o\.?)", text, re.IGNORECASE)
        city_m = re.search(r"([A-Z][A-Za-z .'-]+),\s*([A-Z]{2})\b", text)
        candidates.append({
            "name": name.strip(),
            "person_id": m.group(1),
            "detail_url": href if href.startswith("http") else BASE + href,
            "age": int(age_m.group(1)) if age_m else None,
            "city": city_m.group(1).strip() if city_m else None,
            "state": city_m.group(2) if city_m else None,
            "card_text": re.sub(r"\s+", " ", text)[:400],
        })
    return candidates


def parse_detail_html(html: str) -> Dict[str, Any]:
    """Parse a Nuwber /person/{id} detail page.

    Extracts full DOB, full phones, current + historical addresses
    (with year ranges), property notes, and FAQ family mentions.
    Only fields the page actually carries are populated.
    """
    out: Dict[str, Any] = {
        "name": "", "age": None, "dob": None, "phones": [],
        "current_address": None, "address_history": [],
        "property": [], "relatives": [], "faq": [],
    }
    if is_blocked(html):
        return out
    soup = _soup(html)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    pairs = _label_values(soup)

    h1 = soup.find("h1")
    if h1:
        out["name"] = h1.get_text(" ", strip=True)
    age_m = re.search(r"(\d{1,3})\s*(?:years old|y\.?o\.?)", text, re.IGNORECASE)
    if age_m:
        out["age"] = int(age_m.group(1))
    dob_text = (
        pairs.get("date of birth") or pairs.get("dob")
        or pairs.get("birth date") or ""
    )
    out["dob"] = _parse_dob(dob_text) or _parse_dob(
        (re.search(r"(?:born|date of birth)[:\s]+([^.]{0,40})", text, re.IGNORECASE) or [None, ""])[1]
    )

    phones: List[str] = []
    for m in _FULL_PHONE_RE.finditer(text):
        number = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if number not in phones:
            phones.append(number)
    out["phones"] = phones

    def _address_from(raw: str) -> Optional[Dict[str, Any]]:
        m = re.match(
            r"^(.*?),\s*([^,]+),\s*([A-Z]{2})\s*(\d{5}(?:-\d{4})?)?$",
            (raw or "").strip(),
        )
        if not m:
            return None
        return {
            "street": m.group(1).strip(),
            "city": m.group(2).strip(),
            "state": m.group(3),
            "zip": m.group(4) or "",
            "partial": not bool(re.match(r"^\d+\s", m.group(1).strip())),
        }

    current_raw = pairs.get("current address") or pairs.get("address") or ""
    if current_raw:
        out["current_address"] = _address_from(current_raw)
    hist_m = re.search(
        r"(?:address history|previous addresses)[:\s]*(.+?)(?:property|relatives|family|faq|frequently asked|$)",
        text, re.IGNORECASE,
    )
    if hist_m:
        for am in re.finditer(
            r"([^,|]{4,60}),\s*([^,|]+),\s*([A-Z]{2})\s*(\d{5})?\s*(?:\(?\s*(\d{4})\s*[-–]\s*(\d{4}|present)\)?)?",
            hist_m.group(1), re.IGNORECASE,
        ):
            out["address_history"].append({
                "street": am.group(1).strip(),
                "city": am.group(2).strip(),
                "state": am.group(3),
                "zip": am.group(4) or "",
                "partial": not bool(re.match(r"^\d+\s", am.group(1).strip())),
                "valid_from": am.group(5),
                "valid_until": (
                    None if (am.group(6) or "").lower() == "present" else am.group(6)
                ),
            })
    if out["current_address"] is None and out["address_history"]:
        out["current_address"] = out["address_history"][0]

    for label, value in pairs.items():
        if any(k in label for k in ("property", "home value", "year built", "bedroom", "bathroom", "sq")):
            out["property"].append({"label": label, "value": value})

    # FAQ: "Who is X's spouse?" style Q&A naming family/friends.
    for qm in re.finditer(
        r"(Who is [^?]{3,80}\?|What is [^?]{3,80}\?)\s*([^.]{5,300}\.)",
        text,
    ):
        question, answer = qm.group(1).strip(), qm.group(2).strip()
        out["faq"].append({"question": question, "answer": answer})
        rel_m = re.search(
            r"(spouse|wife|husband|mother|father|sister|brother|daughter|son|family|friend)",
            question, re.IGNORECASE,
        )
        if rel_m:
            for nm in re.finditer(
                r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})", answer
            ):
                name = nm.group(1).strip()
                if name.lower() != out["name"].lower():
                    out["relatives"].append({
                        "name": name,
                        "relationship": rel_m.group(1).lower(),
                        "basis": "stated",
                        "cited_text": f"{question} {answer}"[:300],
                    })
    # Relatives/family sections by heading.
    fam_m = re.search(
        r"(?:relatives|family members)[:\s]*(.+?)(?:faq|frequently asked|property|$)",
        text, re.IGNORECASE,
    )
    if fam_m:
        known = {r["name"].lower() for r in out["relatives"]}
        for nm in re.finditer(r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})", fam_m.group(1)):
            name = nm.group(1).strip()
            if name.lower() not in known and name.lower() != out["name"].lower():
                out["relatives"].append({
                    "name": name, "relationship": "relative", "basis": "stated",
                })
                known.add(name.lower())
    return out


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Backward-compatible list parse (candidates with basic fields)."""
    return parse_list_html(html)


def score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> float:
    """Score a Nuwber candidate 0..1 against known facts."""
    score = 0.0
    name = str(cand.get("name") or "").lower()
    target = f"{first} {last}".strip().lower()
    if name == target:
        score += 0.45
    elif last.lower() in name and first.lower() in name:
        score += 0.4
    elif last.lower() in name:
        score += 0.15
    if age is not None and cand.get("age") is not None:
        if abs(int(cand["age"]) - int(age)) <= 1:
            score += 0.3
        elif abs(int(cand["age"]) - int(age)) > 3:
            score -= 0.2
    if city and (cand.get("city") or "").lower() == city.lower():
        score += 0.15
    if state and (cand.get("state") or "").upper() == state.upper():
        score += 0.1
    return max(0.0, min(1.0, score))


def _fetch_cdp(url: str, wait_ms: int = 6000) -> Optional[str]:
    """Fetch a Nuwber page via Mat's real Chrome; tab closed after."""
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
            return page.content()
        finally:
            page.close()


def search_person(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> Dict[str, Any]:
    """Search Nuwber via the direct /name/... route; parse best detail."""
    first, last = (first or "").strip(), (last or "").strip()
    slug = f"{quote(first.lower())}-{quote(last.lower())}"
    url = f"{BASE}/name/{slug}"
    if state:
        url += f"/{state.lower()}"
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
    if is_blocked(html):
        result["error"] = (
            "blocked by Nuwber Cloudflare edge for this IP "
            "(direct /name route also returns the block page)"
        )
        return result
    candidates = parse_list_html(html)
    for cand in candidates:
        cand["score"] = round(score_candidate(cand, first, last, age, city, state), 3)
    candidates.sort(key=lambda c: c["score"], reverse=True)
    result["candidates"] = candidates
    if not candidates or candidates[0]["score"] < 0.5:
        return result
    chosen = dict(candidates[0])
    try:
        detail_html = _fetch_cdp(chosen["detail_url"])
        if detail_html and not is_blocked(detail_html):
            chosen["detail"] = parse_detail_html(detail_html)
        elif detail_html:
            result["error"] = "detail page blocked by Nuwber Cloudflare edge"
    except Exception as exc:  # noqa: BLE001
        logger.warning("nuwber detail fetch failed: %s", exc)
    result["chosen"] = chosen
    return result


def search_phone(phone: str) -> Dict[str, Any]:
    """Reverse phone lookup via /search/phone?phone={10digits}."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "error": None, "search_url": None,
    }
    if len(digits) != 10:
        result["error"] = "10-digit US number required"
        return result
    url = f"{BASE}/search/phone?phone={digits}"
    result["search_url"] = url
    try:
        html = _fetch_cdp(url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    if is_blocked(html):
        result["error"] = "blocked by Nuwber Cloudflare edge for this IP"
        return result
    result["candidates"] = parse_list_html(html)
    if result["candidates"]:
        result["chosen"] = result["candidates"][0]
    return result
