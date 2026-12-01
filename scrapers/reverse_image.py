"""Reverse image search launcher (T40) — Lens / Yandex / TinEye only.

Builds reverse-image search URLs for a public image URL and,
best-effort, parses the result pages from Mat's real Chrome via
CDP (match counts, pages containing the image). FaceCheck and
other face-recognition services are excluded by policy — this
tool does image provenance, not facial identification.

Launcher URLs are always returned even when result parsing
fails, so the investigator can open them manually.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def launcher_urls(image_url: str) -> Dict[str, str]:
    """Build Lens/Yandex/TinEye search URLs for an image URL."""
    encoded = quote(image_url, safe="")
    return {
        "google_lens": f"https://lens.google.com/uploadbyurl?url={encoded}",
        "yandex": (
            "https://yandex.com/images/search?rpt=imageview"
            f"&format=json&request=%7B%22blocks%22%3A%5B%7B%22block%22%3A%22b-page_type_search-by-image__link%22%7D%5D%7D&url={encoded}"
        ),
        "tineye": f"https://tineye.com/search?url={encoded}",
    }


def parse_tineye_results(html: str) -> Dict[str, Any]:
    """Parse a TinEye results page (match count + result links)."""
    soup = _soup(html)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    out: Dict[str, Any] = {"matches": None, "results": []}
    m = re.search(r"(\d+)\s+results?", text, re.IGNORECASE)
    if m:
        out["matches"] = int(m.group(1))
    if re.search(r"no matches|0 results", text, re.IGNORECASE):
        out["matches"] = 0
    seen: set = set()
    for link in soup.select(".match a[href], .result a[href]"):
        href = link.get("href") or ""
        if href.startswith("http") and "tineye.com" not in href and href not in seen:
            seen.add(href)
            out["results"].append({
                "url": href,
                "title": link.get_text(" ", strip=True)[:200],
            })
    return out


def parse_yandex_results(html: str) -> Dict[str, Any]:
    """Parse Yandex image-search results (sites containing the image)."""
    soup = _soup(html)
    out: Dict[str, Any] = {"matches": None, "results": []}
    seen: set = set()
    for link in soup.find_all("a", href=True):
        href = link.get("href") or ""
        if not href.startswith("http") or "yandex." in href:
            continue
        card = link.parent
        context = card.get_text(" ", strip=True) if card else ""
        if href in seen:
            continue
        seen.add(href)
        out["results"].append({
            "url": href,
            "title": link.get_text(" ", strip=True)[:200],
            "context": re.sub(r"\s+", " ", context)[:300],
        })
        if len(out["results"]) >= 20:
            break
    if out["results"]:
        out["matches"] = len(out["results"])
    return out


def parse_lens_results(html: str) -> Dict[str, Any]:
    """Parse Google Lens results (visual-match page links)."""
    soup = _soup(html)
    out: Dict[str, Any] = {"matches": None, "results": []}
    seen: set = set()
    for link in soup.find_all("a", href=True):
        href = link.get("href") or ""
        if not href.startswith("http") or "google." in href:
            continue
        if href in seen:
            continue
        seen.add(href)
        out["results"].append({
            "url": href,
            "title": link.get_text(" ", strip=True)[:200],
        })
        if len(out["results"]) >= 20:
            break
    if out["results"]:
        out["matches"] = len(out["results"])
    return out


_PARSERS = {
    "google_lens": parse_lens_results,
    "yandex": parse_yandex_results,
    "tineye": parse_tineye_results,
}


def _fetch_cdp(url: str, wait_ms: int = 7000) -> Optional[str]:
    """Fetch a results page via Mat's real Chrome; tab closed after."""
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


def search_image(image_url: str, parse_results: bool = True) -> Dict[str, Any]:
    """Launch reverse-image searches for one public image URL.

    Returns:
        Dict with launcher URLs and per-engine parsed results (or
        per-engine errors). Never raises.
    """
    image_url = (image_url or "").strip()
    result: Dict[str, Any] = {
        "image_url": image_url, "launchers": {}, "engines": {},
        "error": None,
    }
    if not image_url.startswith("http"):
        result["error"] = "public http(s) image URL required"
        return result
    result["launchers"] = launcher_urls(image_url)
    if not parse_results:
        return result
    for engine, url in result["launchers"].items():
        try:
            html = _fetch_cdp(url)
            if not html:
                result["engines"][engine] = {"error": "fetch failed", "results": []}
                continue
            if re.search(r"unusual traffic|are you a robot|showcaptcha", html, re.IGNORECASE):
                result["engines"][engine] = {"error": "captcha wall", "results": []}
                continue
            parsed = _PARSERS[engine](html)
            parsed["error"] = None
            result["engines"][engine] = parsed
        except Exception as exc:  # noqa: BLE001 - per-engine isolation
            logger.warning("reverse image %s failed: %s", engine, exc)
            result["engines"][engine] = {"error": str(exc), "results": []}
    return result
