"""IDCrawl people/username search (T84).

Drives idcrawl.com from Mat's real Chrome via CDP. The name page
(/{first}-{last}) aggregates: background-check records (name,
age, city, lived-in places, relatives), masked public records,
Instagram/Twitter profile candidates, and image sources.
Background records are scored against known facts and only the
best is chosen; social profiles are name-matched candidates, not
verified identities, and are labeled as such downstream.

Free basic tier only — sponsored "full report" links are ignored.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

BASE = "https://www.idcrawl.com"


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def parse_people_html(html: str) -> Dict[str, Any]:
    """Parse an IDCrawl name page into records + profile candidates."""
    soup = _soup(html)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    out: Dict[str, Any] = {
        "background_records": [],
        "public_records": [],
        "social_profiles": [],
        "linkedin_profiles": [],
        "usernames": [],
        "image_sources": [],
        "people_found": None,
    }
    m = re.search(r"Found (\d+) people named", text)
    if m:
        out["people_found"] = int(m.group(1))

    # Background-check records.
    bg = re.search(r"Background Check \d+ records found(.+?)Public Records", text)
    section = bg.group(1) if bg else text
    for rm in re.finditer(
        r"([A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*){1,3}),\s*age\s+(\d+),\s*([^,]+),\s*([A-Z]{2})\s+"
        r"(?:Lived in|Lives in):\s*(.+?)\s+Relatives:\s*(.+?)\s+View full report",
        section,
    ):
        name = rm.group(1).strip()
        for sponsor_word in ("Paid Service ", "Service ", "Sponsored "):
            if name.startswith(sponsor_word):
                name = name[len(sponsor_word):]
        out["background_records"].append({
            "name": name,
            "age": int(rm.group(2)),
            "city": rm.group(3).strip(),
            "state": rm.group(4),
            "lived_in": [p.strip() for p in rm.group(5).split(",") if p.strip()],
            "relatives": [r.strip() for r in rm.group(6).split(",") if r.strip()],
        })

    # Masked public records.
    pr = re.search(r"Public Records \d+ records found(.+?)(?:Show more|People Search /|$)", text)
    if pr:
        for rm in re.finditer(
            r"([A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*){1,3})\s+(\w\*+@[\w.-]+)\s+—\s+\((\d{3})\)\s*(\d{3})-\*\*\*\*\s+(?:\*+\s+)?([^,]+),\s*([^,]+),\s*([A-Z]{2})",
            pr.group(1),
        ):
            out["public_records"].append({
                "name": rm.group(1).strip(),
                "masked_email": rm.group(2),
                "phone_prefix": f"({rm.group(3)}) {rm.group(4)}-",
                "street": rm.group(5).strip(),
                "city": rm.group(6).strip(),
                "state": rm.group(7),
            })

    # Social profile candidates from outbound profile links.
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a.get("href") or ""
        label = a.get_text(" ", strip=True)
        platform = None
        handle = None
        im = re.match(r"https?://(?:www\.)?instagram\.com/([\w.]+)/?$", href)
        tm = re.match(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/(\w+)/?$", href)
        if im:
            platform, handle = "Instagram", im.group(1)
        elif tm:
            platform, handle = "X (Twitter)", tm.group(1)
        if not platform or handle.lower() in ("idcrawl",):
            continue
        if href in seen:
            continue
        seen.add(href)
        display = ""
        lm = re.match(r"^(.+?)\s+-\s+@[\w.]+$", label)
        if lm:
            display = lm.group(1).strip()
        # Card context (location/bio) for Twitter entries.
        card_text = ""
        parent = a.parent
        for _ in range(3):
            if parent is None:
                break
            card_text = parent.get_text(" ", strip=True)
            if len(card_text) > len(label) + 10:
                break
            parent = parent.parent
        out["social_profiles"].append({
            "platform": platform,
            "handle": handle,
            "display_name": display,
            "url": href,
            "context": re.sub(r"\s+", " ", card_text)[:300],
        })

    # LinkedIn profile candidates (name-matched, not verified).
    seen_li = set()
    for a in soup.find_all("a", href=re.compile(r"linkedin\.com/in/")):
        href = a.get("href") or ""
        if href in seen_li:
            continue
        seen_li.add(href)
        slug = href.rstrip("/").rsplit("/", 1)[-1]
        card_text = ""
        parent = a.parent
        for _ in range(3):
            if parent is None:
                break
            card_text = parent.get_text(" ", strip=True)
            if len(card_text) > 30:
                break
            parent = parent.parent
        out["linkedin_profiles"].append({
            "platform": "LinkedIn",
            "handle": slug,
            "url": href,
            "context": re.sub(r"\s+", " ", card_text)[:300],
        })

    # Usernames aggregate: "Usernames N usernames found h1 h2 ...".
    um = re.search(
        r"Usernames \d+ usernames found\s+(.+?)(?:Show more usernames|LinkedIn \d+ profiles found|$)",
        text,
    )
    if um:
        out["usernames"] = [
            tok for tok in um.group(1).split()
            if re.match(r"^[\w.]{3,40}$", tok)
        ][:60]

    # Image sources (domains listed under Images).
    img_m = re.search(r"Images \d+ images found(.+?)(?:Show more images|Instagram)", text)
    if img_m:
        out["image_sources"] = list(dict.fromkeys(
            re.findall(r"([\w.-]+\.(?:com|net|org|io|co))", img_m.group(1))
        ))[:20]
    return out


def score_record(
    record: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> float:
    """Score an IDCrawl background record 0..1 against known facts."""
    score = 0.0
    name = str(record.get("name") or "").lower()
    target = f"{first} {last}".strip().lower()
    if name == target:
        score += 0.45
    elif last.lower() in name and first.lower() in name:
        score += 0.4
    elif last.lower() in name:
        score += 0.15
    if age is not None and record.get("age") is not None:
        if abs(int(record["age"]) - int(age)) <= 1:
            score += 0.3
        elif abs(int(record["age"]) - int(age)) > 3:
            score -= 0.2
    places = {(record.get("city") or "").lower()}
    for place in record.get("lived_in") or []:
        places.add(re.sub(r"\s+[A-Z]{2}$", "", place).lower())
    if city and city.lower() in places:
        score += 0.15
    if state and (record.get("state") or "").upper() == state.upper():
        score += 0.1
    return max(0.0, min(1.0, score))


def _fetch_cdp(url: str, wait_ms: int = 7000) -> Optional[str]:
    """Fetch an IDCrawl page via Mat's real Chrome; tab closed after."""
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
    """Search IDCrawl for a person; return records + chosen + profiles."""
    first, last = (first or "").strip(), (last or "").strip()
    url = f"{BASE}/{quote(first.lower())}-{quote(last.lower())}"
    result: Dict[str, Any] = {
        "background_records": [], "public_records": [],
        "social_profiles": [], "linkedin_profiles": [], "usernames": [],
        "image_sources": [], "people_found": None,
        "chosen": None, "search_url": url, "error": None,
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
    parsed = parse_people_html(html)
    result.update(parsed)
    for record in result["background_records"]:
        record["score"] = round(score_record(record, first, last, age, city, state), 3)
    result["background_records"].sort(key=lambda r: r["score"], reverse=True)
    if result["background_records"] and result["background_records"][0]["score"] >= 0.5:
        result["chosen"] = result["background_records"][0]
    return result


def search_username(username: str) -> Dict[str, Any]:
    """Search IDCrawl by username via its username-search form."""
    username = (username or "").strip()
    result: Dict[str, Any] = {
        "username": username, "social_profiles": [],
        "background_records": [], "search_url": f"{BASE}/username-search",
        "error": None,
    }
    if not username:
        result["error"] = "username required"
        return result
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        result["error"] = f"chrome_cdp unavailable: {exc}"
        return result
    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                page.goto(f"{BASE}/username-search", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                filled = page.evaluate("""(u) => {
                    const inputs = [...document.querySelectorAll('input')].filter(i => i.offsetParent !== null && (i.type === 'text' || i.type === 'search' || !i.type));
                    const target = inputs.find(i => (i.name || '').includes('username')) || inputs[0];
                    if (!target) return false;
                    target.focus();
                    target.value = u;
                    target.dispatchEvent(new Event('input', {bubbles: true}));
                    const form = target.closest('form');
                    if (form) { form.requestSubmit ? form.requestSubmit() : form.submit(); return true; }
                    return false;
                }""", username)
                if not filled:
                    page.goto(f"{BASE}/{quote(username.lower())}", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(8000)
                result["search_url"] = page.url
                html = page.content()
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    parsed = parse_people_html(html)
    result["social_profiles"] = parsed["social_profiles"]
    result["background_records"] = parsed["background_records"]
    result["image_sources"] = parsed["image_sources"]
    return result
