"""IDCrawl people/username search (T84).

Drives idcrawl.com from Mat's real Chrome via CDP. The name page
(/{first}-{last}) aggregates: background-check records (name,
age, city, lived-in places, relatives), masked public records,
Instagram/Twitter profile candidates, and image sources.
Background records must pass the deterministic identity-
verification gate (person_verification.py): name agreement plus
at least one corroborating fact (age, known city, relative
overlap). Only a verified, unambiguous record is chosen;
unverified or ambiguous records carry their verdicts and are
never chosen. Social profiles are name-matched candidates, not
verified identities, and are labeled as such downstream.

Free basic tier only — sponsored "full report" links are ignored.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import person_verification as pv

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


def _facts_from_args(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> pv.SubjectFacts:
    """Subject facts from an explicit dict or the legacy search args."""
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        facts.first = facts.first or first
        facts.last = facts.last or last
        return facts
    return pv.SubjectFacts.from_dict({
        "first": first,
        "last": last,
        "age": age,
        "cities": [city] if city else [],
        "states": [state] if state else [],
    })


def _verification_candidate(record: Dict[str, Any]) -> Dict[str, Any]:
    """Adapt an IDCrawl background record to verifier fields."""
    cities: List[str] = []
    states: List[str] = []
    if record.get("city"):
        cities.append(str(record["city"]))
    if record.get("state"):
        states.append(str(record["state"]))
    for place in record.get("lived_in") or []:
        text = str(place).strip()
        if not text:
            continue
        if re.fullmatch(r"[A-Z]{2}", text):
            states.append(text)
            continue
        m = re.match(r"^(.+?),\s*([A-Z]{2})$", text)
        if m:
            cities.append(m.group(1).strip())
            states.append(m.group(2))
        else:
            cities.append(re.sub(r"\s+[A-Z]{2}$", "", text))
    return {
        "name": record.get("name") or "",
        "aliases": [],
        "age": record.get("age"),
        "birth_year": None,
        "cities": cities,
        "states": states,
        "streets": [],
        "phones": [],
        "emails": [],
        "partial_phones": [],
        "partial_emails": [],
        "relatives": [str(r) for r in record.get("relatives") or [] if r],
    }


def score_record(
    record: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> float:
    """Verification ranking score 0..1 for an IDCrawl record.

    Delegates to person_verification: the score ranks records,
    but selection is rule-based (name agreement + corroboration),
    not threshold-based. Sets ``record["verification"]``.
    """
    facts = _facts_from_args(first, last, age, city, state)
    verdict = pv.verify_candidate(facts, _verification_candidate(record))
    record["verification"] = verdict
    return verdict["score"]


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
    subject_facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Search IDCrawl for a person; return records + verified chosen.

    Background records must pass the person-verification gate
    (name agreement + at least one corroborating fact) before one
    is returned as chosen. The result carries a ``verification``
    block ({verified, ambiguous, chosen_verdict,
    candidate_verdicts}); social/username candidates stay labeled
    unverified downstream.
    """
    first, last = (first or "").strip(), (last or "").strip()
    url = f"{BASE}/{quote(first.lower())}-{quote(last.lower())}"
    result: Dict[str, Any] = {
        "background_records": [], "public_records": [],
        "social_profiles": [], "linkedin_profiles": [], "usernames": [],
        "image_sources": [], "people_found": None,
        "chosen": None, "search_url": url, "error": None,
        "verification": {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None, "candidate_verdicts": [],
        },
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
    facts = _facts_from_args(
        first, last, age, city, state, subject_facts=subject_facts
    )
    records = result["background_records"]
    adapted = [_verification_candidate(record) for record in records]
    selection = pv.select_verified(facts, adapted)
    for record, verdict in zip(records, selection["verdicts"]):
        record["score"] = verdict["score"]
        record["verification"] = verdict
    chosen = (
        records[selection["chosen_index"]]
        if selection["chosen"] is not None
        else None
    )
    records.sort(key=lambda r: r["score"], reverse=True)
    result["chosen"] = chosen
    result["verification"] = pv.verification_block(selection)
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
