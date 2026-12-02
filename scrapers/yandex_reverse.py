"""Yandex reverse image search (T168) — provenance leads only.

Runs Yandex's CBIR search through Mat's real Chrome (CDP, via
chrome_cdp.ChromeSession — only the opened tab is closed) in
one of two modes:

- **URL mode**: ``rpt=imageview&url=<public image URL>`` for
  images Yandex can fetch itself.
- **Upload mode**: the local file is set on Yandex's
  ``CbirCore-FileInput`` — required for case captures that only
  exist on the Kali host (signed localhost media URLs are not
  fetchable by Yandex).

Extracted output: source pages containing the image (title,
domain, URL, displayed size), similar-image leads (thumbnail +
Yandex link), detected sizes of the image, and Yandex's
"appears to contain" tags. Everything is a lead for the
investigator — never an identity claim. CAPTCHA walls are
reported as such so the enricher can close incomplete.

Live-verified 2026-12-02: URL mode resolves to a cbir_id page
with CbirSites/CbirSimilar blocks; upload mode works via
set_input_files; real Chrome passed without a CAPTCHA.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

logger = logging.getLogger(__name__)

SOURCE = "yandex_reverse"
MAX_SITES = 25
MAX_SIMILAR = 25
MAX_SIZES = 30

_CAPTCHA_RE = re.compile(
    r"showcaptcha|are you not a robot|confirm you are not a robot|"
    r"подтвердите, что вы не робот",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"(\d{2,5})\s*[×x]\s*(\d{2,5})")
_NO_RESULTS_TEXT = ("no matching results", "ничего не найдено")


def yandex_url_search(image_url: str) -> str:
    """Yandex CBIR search URL for a public image URL."""
    return (
        "https://yandex.com/images/search?rpt=imageview&url="
        + quote(image_url, safe="")
    )


def resolve_search_mode(
    image_url: Optional[str], local_path: Optional[str]
) -> Dict[str, Any]:
    """Decide how to search one image: upload, URL, or neither.

    A local file that exists on this host wins (Yandex cannot
    fetch localhost/LAN media URLs). A public http(s) URL whose
    host is not loopback/private is searched by URL. Anything
    else is unsearchable with a stated reason.

    Args:
        image_url: The image's recorded URL, if any.
        local_path: Host path of the stored copy, if any.

    Returns:
        Dict with ``mode`` ("upload" | "url" | "none") and the
        chosen ``image_path`` / ``image_url`` or ``reason``.
    """
    if local_path:
        path = Path(str(local_path)).expanduser()
        if path.is_file():
            return {"mode": "upload", "image_path": str(path)}
    url = str(image_url or "").strip()
    if url.startswith(("http://", "https://")):
        host = (urlparse(url).hostname or "").lower()
        private = (
            host in {"localhost", ""}
            or host.startswith(("127.", "10.", "192.168.", "172.16.",
                                "172.17.", "172.18.", "172.19.",
                                "172.2", "172.30.", "172.31.", "100."))
            or host.endswith((".local", ".lan", ".internal"))
        )
        if not private:
            return {"mode": "url", "image_url": url}
        return {
            "mode": "none",
            "reason": (
                "image URL is not publicly fetchable and no local "
                "file is recorded; Yandex cannot retrieve it"
            ),
        }
    return {
        "mode": "none",
        "reason": "image has neither a local file nor a public URL",
    }


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _clean_url(url: str) -> str:
    """Strip Yandex tracking params from a source-page URL."""
    if not url:
        return ""
    url = url.split("#", 1)[0]
    if "?" in url:
        base, query = url.split("?", 1)
        kept = [
            part for part in query.split("&")
            if not part.lower().startswith(("utm_", "yclid", "from="))
        ]
        url = base + ("?" + "&".join(kept) if kept else "")
    return url


def parse_yandex_cbir(html: str) -> Dict[str, Any]:
    """Parse a Yandex CBIR results page.

    Args:
        html: Rendered page HTML from the CDP session.

    Returns:
        Dict with ``sites`` (source pages: url, title, domain,
        size), ``similar`` (thumb_url, yandex_url, size),
        ``sizes`` (detected "W×H" strings), ``tags`` (Yandex
        "appears to contain" labels), ``no_results``, and
        ``captcha`` flags.
    """
    out: Dict[str, Any] = {
        "sites": [], "similar": [], "sizes": [], "tags": [],
        "no_results": False, "captcha": False,
    }
    if _CAPTCHA_RE.search(html or ""):
        out["captcha"] = True
        return out
    soup = _soup(html)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if any(t in text.lower() for t in _NO_RESULTS_TEXT):
        out["no_results"] = True

    # Source pages: CbirSites item domain anchors carry the
    # external URL; the item container carries title + size.
    seen_sites: set = set()
    for anchor in soup.select("a.CbirSites-ItemDomain[href]"):
        href = _clean_url(str(anchor.get("href") or ""))
        if not href.startswith("http") or "yandex." in href:
            continue
        if href in seen_sites:
            continue
        seen_sites.add(href)
        item = anchor
        for _ in range(5):
            if item.parent is None:
                break
            item = item.parent
            classes = " ".join(item.get("class") or [])
            if "CbirSites-Item" in classes or "CbirSitesList" in classes:
                break
        item_text = re.sub(
            r"\s+", " ", item.get_text(" ", strip=True)
        ) if item else ""
        size_match = _SIZE_RE.search(item_text)
        domain = (urlparse(href).hostname or "").lower()
        title = anchor.get_text(" ", strip=True)
        # Item text reads "<size> <title> <domain> <snippet>"
        # (title/domain order varies); take the longer side of
        # the domain split as the title candidate.
        if item_text:
            cleaned = _SIZE_RE.sub("", item_text, count=1).strip()
            if domain and domain in cleaned:
                before, _sep, after = cleaned.partition(domain)
                candidate = before.strip() or after.strip()
            else:
                candidate = cleaned
            if len(candidate) > len(title):
                title = candidate[:200]
        out["sites"].append({
            "url": href,
            "title": title[:200],
            "domain": domain,
            "size": (
                f"{size_match.group(1)}×{size_match.group(2)}"
                if size_match else None
            ),
        })
        if len(out["sites"]) >= MAX_SITES:
            break

    # Similar images: thumbs linking back into Yandex CBIR.
    seen_similar: set = set()
    for anchor in soup.select("a[href]"):
        classes = " ".join(anchor.get("class") or [])
        if "Thumb" not in classes:
            continue
        href = str(anchor.get("href") or "")
        if "yandex." not in href or "images/search" not in href:
            continue
        img = anchor.find("img")
        thumb = ""
        if img is not None:
            thumb = str(img.get("src") or img.get("data-src") or "")
        key = thumb or href
        if key in seen_similar:
            continue
        seen_similar.add(key)
        alt = str(img.get("alt") or "") if img is not None else ""
        size_match = _SIZE_RE.search(alt)
        out["similar"].append({
            "thumb_url": thumb,
            "yandex_url": href,
            "size": (
                f"{size_match.group(1)}×{size_match.group(2)}"
                if size_match else None
            ),
        })
        if len(out["similar"]) >= MAX_SIMILAR:
            break

    # Detected sizes: the "In other sizes" block lists W×H.
    sizes: List[str] = []
    for match in _SIZE_RE.finditer(text):
        size = f"{match.group(1)}×{match.group(2)}"
        if size not in sizes:
            sizes.append(size)
        if len(sizes) >= MAX_SIZES:
            break
    out["sizes"] = sizes

    # "Image appears to contain" tags.
    tags: List[str] = []
    for el in soup.select("[class*=CbirTags], [class*=Tags]"):
        for anchor in el.select("a, span"):
            label = anchor.get_text(" ", strip=True)
            if label and len(label) <= 60 and label not in tags:
                tags.append(label)
    out["tags"] = tags[:15]
    if out["sites"] or out["similar"]:
        out["no_results"] = False
    return out


def search_yandex(
    image_url: Optional[str] = None,
    image_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one Yandex reverse-image search via real Chrome CDP.

    Args:
        image_url: Public image URL (URL mode).
        image_path: Local file to upload (upload mode; wins
            when the file exists).

    Returns:
        Dict with ``status`` ("success" | "no_results" |
        "captcha" | "error"), parsed ``sites``/``similar``/
        ``sizes``/``tags``, the ``search_url`` used, and
        ``error`` detail. Never raises.
    """
    result: Dict[str, Any] = {
        "status": "error", "sites": [], "similar": [],
        "sizes": [], "tags": [], "search_url": "", "error": None,
    }
    mode = resolve_search_mode(image_url, image_path)
    result["mode"] = mode["mode"]
    if mode["mode"] == "none":
        result["error"] = mode.get("reason") or "nothing to search"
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
                page.set_viewport_size({"width": 1280, "height": 960})
                if mode["mode"] == "upload":
                    page.goto(
                        "https://yandex.com/images/search",
                        wait_until="domcontentloaded", timeout=60000,
                    )
                    page.wait_for_timeout(4000)
                    file_input = page.query_selector(
                        "input.CbirCore-FileInput, input[type=file]"
                    )
                    if file_input is None:
                        result["error"] = "yandex upload input not found"
                        return result
                    file_input.set_input_files(mode["image_path"])
                    page.wait_for_timeout(12000)
                else:
                    page.goto(
                        yandex_url_search(mode["image_url"]),
                        wait_until="domcontentloaded", timeout=60000,
                    )
                    page.wait_for_timeout(9000)
                result["search_url"] = page.url
                html = page.content()
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001 - report, never raise
        logger.warning("yandex search session failed: %s", exc)
        result["error"] = f"browser session failed: {exc}"
        return result
    parsed = parse_yandex_cbir(html)
    result.update({
        "sites": parsed["sites"], "similar": parsed["similar"],
        "sizes": parsed["sizes"], "tags": parsed["tags"],
    })
    if parsed["captcha"]:
        result["status"] = "captcha"
        result["error"] = "yandex presented a CAPTCHA wall"
    elif parsed["no_results"] and not parsed["sites"]:
        result["status"] = "no_results"
    else:
        result["status"] = "success"
    logger.info(
        "yandex reverse (%s): %s sites, %s similar, status=%s",
        mode["mode"], len(result["sites"]), len(result["similar"]),
        result["status"],
    )
    return result
