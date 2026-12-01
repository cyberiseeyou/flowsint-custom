"""Behind the Email reverse-email lookup (T87).

Drives behindtheemail.com from Mat's real Chrome via CDP (the
bot-avoidance pattern shared with TPS/FTN/Beacon): open the page,
submit the email in the search form, wait for the streamed results,
parse the result cards, close only the tab.

Free tier (no registration, 3 searches/day) returns actual data:
display name, account services with join/activity dates and account
types, visible names and locations, and profile-picture counts.
Usernames, phone numbers, and links are masked on the free tier —
the parser records their counts as masked, never invents values.

Public API:
    search_email(email) -> dict with profile fields + services
    parse_result_html(html) -> same dict (pure parser, unit-testable)
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

BASE_URL = "https://behindtheemail.com/"

# Service display name -> canonical homepage (for Website nodes).
SERVICE_URLS: Dict[str, str] = {
    "github": "https://github.com",
    "gitlab": "https://gitlab.com",
    "linkedin": "https://www.linkedin.com",
    "google": "https://www.google.com",
    "microsoft": "https://www.microsoft.com",
    "microsoft teams": "https://teams.microsoft.com",
    "gravatar": "https://gravatar.com",
    "spotify": "https://open.spotify.com",
    "replit": "https://replit.com",
    "codecademy": "https://www.codecademy.com",
    "dropbox": "https://www.dropbox.com",
    "quora": "https://www.quora.com",
    "pinterest": "https://www.pinterest.com",
    "wordpress": "https://wordpress.com",
    "amazon": "https://www.amazon.com",
    "x (twitter)": "https://x.com",
    "walmart": "https://www.walmart.com",
    "doordash": "https://www.doordash.com",
    "adobe": "https://www.adobe.com",
    "tiktok": "https://www.tiktok.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "youtube": "https://www.youtube.com",
    "reddit": "https://www.reddit.com",
    "discord": "https://discord.com",
    "twitch": "https://www.twitch.tv",
}

_FIELD_LABELS = {
    "joined", "last active", "account type", "account status",
    "followers", "following", "public repos", "reviews", "photos",
    "name and username hidden", "username hidden",
}
_AGGREGATE_CARDS = {
    "profile pictures", "has accounts", "names", "dates",
    "usernames", "locations", "phone numbers", "links",
}
_SKIP_SEGMENTS = {"see plans", "hidden on free searches"}
_MASK_RE = re.compile(r"^[•·.]{3,}$")


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _card_segments(card: Any) -> List[str]:
    """Return a card's visible text segments in document order."""
    text = card.get_text("|", strip=True)
    return [seg.strip() for seg in text.split("|") if seg.strip()]


def _parse_service_card(segments: List[str]) -> Dict[str, Any]:
    """Parse one service card's segments into structured fields."""
    service = segments[0] if segments else ""
    category = segments[1] if len(segments) > 1 else ""
    fields: Dict[str, str] = {}
    details: List[str] = []
    i = 2
    while i < len(segments):
        seg = segments[i]
        low = seg.lower()
        if low in _SKIP_SEGMENTS or "more field" in low:
            i += 1
            continue
        if low in _FIELD_LABELS:
            if "hidden" in low:
                fields[low.replace(" ", "_")] = "hidden"
                i += 1
                continue
            if i + 1 < len(segments):
                fields[low.replace(" ", "_")] = segments[i + 1]
                i += 2
                continue
            i += 1
            continue
        # Count-before-label pattern ("0 | Followers", "0 | accounts | Following").
        if re.match(r"^\d[\d,]*$", seg):
            nxt = segments[i + 1].lower() if i + 1 < len(segments) else ""
            if nxt in _FIELD_LABELS:
                fields[nxt.replace(" ", "_")] = seg
                i += 2
                continue
            if nxt == "accounts" and i + 2 < len(segments) and segments[i + 2].lower() in _FIELD_LABELS:
                fields[segments[i + 2].lower().replace(" ", "_")] = f"{seg} accounts"
                i += 3
                continue
        if not _MASK_RE.match(seg):
            details.append(seg)
        i += 1
    return {
        "service": service,
        "category": category,
        "url": SERVICE_URLS.get(service.lower()),
        "fields": fields,
        "details": details,
    }


def parse_result_html(html: str) -> Dict[str, Any]:
    """Parse a Behind the Email results page into structured data.

    Args:
        html: Full page HTML after a completed search.

    Returns:
        Dict with display_name, email, accounts_found, active_since,
        latest_activity, names, locations, dates, services,
        has_accounts, masked counts, and photo_count. Missing pieces
        are empty/None; masked values are counted, never fabricated.
    """
    soup = _soup(html)
    out: Dict[str, Any] = {
        "display_name": None,
        "email": None,
        "accounts_found": None,
        "active_since": None,
        "latest_activity": None,
        "names": [],
        "locations": [],
        "dates": [],
        "services": [],
        "has_accounts": [],
        "masked": {"usernames": 0, "phone_numbers": 0, "links": 0},
        "photo_count": 0,
        "error": None,
    }
    body_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

    m = re.search(r"(\d+)\s+accounts found", body_text)
    if m:
        out["accounts_found"] = int(m.group(1))
    m = re.search(r"([A-Z][a-z]{2}\s+\d{4})\s+active since", body_text)
    if m:
        out["active_since"] = m.group(1)
    m = re.search(r"([A-Z][a-z]{2}\s+\d{4})\s+latest activity", body_text)
    if m:
        out["latest_activity"] = m.group(1)
    m = re.search(r"([\w.+-]+@[\w-]+\.[\w.]+)", body_text)
    if m:
        out["email"] = m.group(1)

    cards = soup.select("div.group\\/card")
    if not cards:
        if "free searches" in body_text.lower() and "accounts found" not in body_text:
            out["error"] = "free search limit reached or no results rendered"
        return out

    for card in cards:
        segments = _card_segments(card)
        if not segments:
            continue
        title = segments[0].lower()
        if title.startswith("get more searches"):
            continue
        if title == "profile pictures":
            imgs = card.find_all("img")
            out["photo_count"] = len(imgs)
            continue
        if title == "has accounts":
            out["has_accounts"] = [
                {"service": s, "url": SERVICE_URLS.get(s.lower())}
                for s in segments[1:]
                if not re.match(r"^\(\d+\)$", s)
            ]
            continue
        if title == "names":
            out["names"] = [
                s for s in segments[1:]
                if not re.match(r"^\(\d+\)$", s)
                and s.lower() not in _SKIP_SEGMENTS
                and not _MASK_RE.match(s)
            ]
            continue
        if title == "locations":
            out["locations"] = [
                s for s in segments[1:] if not re.match(r"^\(\d+\)$", s)
            ]
            continue
        if title == "dates":
            dates: List[Dict[str, str]] = []
            i = 1
            while i < len(segments):
                seg = segments[i]
                if re.match(r"^\(\d+\)$", seg):
                    i += 1
                    continue
                kind = ""
                if i + 1 < len(segments) and segments[i + 1].lower() in (
                    "joined", "last active",
                ):
                    kind = segments[i + 1]
                    i += 1
                dates.append({"date": seg, "kind": kind})
                i += 1
            out["dates"] = dates
            continue
        if title in ("usernames", "phone numbers", "links"):
            key = {
                "usernames": "usernames",
                "phone numbers": "phone_numbers",
                "links": "links",
            }[title]
            count = 0
            for seg in segments[1:]:
                cm = re.match(r"^\((\d+)\)$", seg)
                if cm:
                    count = int(cm.group(1))
            out["masked"][key] = count
            continue
        if title in _AGGREGATE_CARDS:
            continue
        out["services"].append(_parse_service_card(segments))

    if out["names"]:
        out["display_name"] = out["names"][0]
    return out


def search_email(email: str, timeout_s: int = 90) -> Dict[str, Any]:
    """Run one Behind the Email lookup in Mat's real Chrome.

    Args:
        email: Email address to look up.
        timeout_s: Seconds to wait for streamed results.

    Returns:
        parse_result_html output plus ``searched_email``. On failure
        returns the same shape with ``error`` set; never raises.
    """
    email = (email or "").strip()
    if not email or "@" not in email:
        return {"searched_email": email, "error": "invalid email"}
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        return {"searched_email": email, "error": f"chrome_cdp unavailable: {exc}"}

    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                page.fill("input[type='email']", email)
                page.wait_for_timeout(400)
                button = page.query_selector("button[type='submit']") or page.query_selector("button")
                if button:
                    button.click()
                else:
                    page.keyboard.press("Enter")
                # Results stream in; wait for the accounts-found header.
                deadline_ms = timeout_s * 1000
                waited = 0
                found = False
                while waited < deadline_ms:
                    page.wait_for_timeout(2000)
                    waited += 2000
                    text = page.inner_text("body")
                    if "accounts found" in text:
                        found = True
                        break
                    if "no results" in text.lower() or "not found" in text.lower():
                        break
                if found:
                    page.wait_for_timeout(4000)  # let late sources stream in
                html = page.content()
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001 - report, never crash the host
        logger.warning("behindtheemail search failed for %s: %s", email, exc)
        return {"searched_email": email, "error": str(exc)}

    result = parse_result_html(html)
    result["searched_email"] = email
    result["email"] = email
    return result
