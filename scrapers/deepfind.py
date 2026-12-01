"""DeepFind.Me username search (T86).

Drives deepfind.me's username-search tool from Mat's real Chrome
via CDP: submit the handle, wait for the categorized results grid,
and parse every "Profile Found" row (platform, category, profile
URL). Presence-only source — it confirms a handle exists on a
platform, not that it belongs to the subject — so results are
labeled as candidates downstream. Its API needs an account and is
not used; the free web tool is the qualifying path.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

TOOL_URL = "https://deepfind.me/tools/social-media/username-search"
_CATEGORIES = [
    "Social", "Video", "Professional", "Gaming", "Blogging",
    "Music", "Photography", "Messaging", "Software Development",
]


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def parse_results_html(html: str, username: str = "") -> List[Dict[str, Any]]:
    """Parse DeepFind results into found-profile rows.

    Each found row carries platform, category (nearest preceding
    category heading in document order), and the profile URL from
    the row's outbound link.
    """
    soup = _soup(html)
    found: List[Dict[str, Any]] = []
    # Walk elements in document order, tracking the current category.
    current_category = ""
    seen_urls = set()
    for el in soup.find_all(True):
        if el.name in ("h2", "h3", "h4") or (
            el.name in ("div", "span") and not el.find(True)
        ):
            heading = el.get_text(" ", strip=True)
            if heading in _CATEGORIES:
                current_category = heading
        if el.name != "a":
            continue
        href = el.get("href") or ""
        if not href.startswith("http") or "deepfind.me" in href:
            continue
        if username and username.lower() not in href.lower():
            continue
        # Row context: nearest ancestor mentioning Profile Found.
        row = el
        row_text = ""
        for _ in range(5):
            if row.parent is None:
                break
            row = row.parent
            row_text = row.get_text(" ", strip=True)
            if "Profile Found" in row_text:
                break
        if "Profile Found" not in row_text:
            continue
        if href in seen_urls:
            continue
        seen_urls.add(href)
        segments = [s.strip() for s in row.get_text("|", strip=True).split("|") if s.strip()]
        platform = segments[0] if segments else ""
        if platform in _CATEGORIES and len(segments) > 1:
            platform = segments[1]
        # Category: first segment of the enclosing category card.
        category = current_category
        card = row
        for _ in range(4):
            if card.parent is None:
                break
            card = card.parent
            card_segments = [
                s.strip() for s in card.get_text("|", strip=True).split("|") if s.strip()
            ]
            if card_segments and card_segments[0] in _CATEGORIES:
                category = card_segments[0]
                break
        found.append({
            "platform": platform,
            "category": category,
            "url": href,
        })
    return found


def search_username(username: str, timeout_s: int = 60) -> Dict[str, Any]:
    """Run one DeepFind username search in Mat's real Chrome."""
    username = (username or "").strip()
    result: Dict[str, Any] = {
        "username": username, "found": [], "error": None,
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
                page.goto(TOOL_URL, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                inp = page.query_selector("input[type='text']") or page.query_selector("input")
                if not inp:
                    result["error"] = "search input not found"
                    return result
                inp.fill(username)
                page.wait_for_timeout(400)
                page.evaluate("""() => {
                    const btns = [...document.querySelectorAll('button')];
                    const b = btns.find(x => x.innerText.trim().toLowerCase() === 'search');
                    if (b) b.click();
                }""")
                waited = 0
                while waited < timeout_s * 1000:
                    page.wait_for_timeout(2500)
                    waited += 2500
                    text = page.inner_text("body")
                    if "Profile Found" in text or "Available" in text:
                        # Give slower platforms a moment to settle.
                        page.wait_for_timeout(4000)
                        break
                html = page.content()
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    result["found"] = parse_results_html(html, username)
    return result
