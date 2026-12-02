"""Evidence page capture (T182) — court-defensible page archive.

Captures one web page through Mat's real Chrome (CDP, via
chrome_cdp.ChromeSession — only the opened tab is closed) as
an evidence bundle:

- **HTML snapshot**: the rendered DOM serialized and made
  self-contained by inlining same-origin stylesheets, scripts,
  and images as data URIs (SingleFile-style; size-capped,
  cross-origin assets left as absolute URLs and counted).
- **Full-page screenshot** PNG.
- **SHA-256** of both artifacts, computed over the exact
  bytes stored, plus a metadata record (requested/final URL,
  redirect chain, HTTP status, page title, captured_at,
  inlining statistics) so any later hash mismatch is
  detectable tampering or corruption.

Files land under ``data/evidence/<sketch>/<node_uuid>/`` next
to this module (override with EVIDENCE_CAPTURE_DIR), named by
content hash so a re-capture never silently replaces an older
bundle. This is the investigator's own case record of a page
he lawfully viewed — capture, hash, and preserve.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

logger = logging.getLogger(__name__)

EVIDENCE_ROOT = Path(
    os.environ.get(
        "EVIDENCE_CAPTURE_DIR",
        str(Path(__file__).resolve().parent / "data" / "evidence"),
    )
).expanduser()

MAX_TOTAL_INLINE_BYTES = 20 * 1024 * 1024
MAX_ASSET_BYTES = 4 * 1024 * 1024
MAX_ASSETS = 150
MAX_HTML_BYTES = 30 * 1024 * 1024
VIEWPORT_WIDTH = 1280
VIEWPORT_HEIGHT = 960

FetchFn = Callable[[str], Tuple[Optional[bytes], str]]


def sha256_hex(data: bytes) -> str:
    """SHA-256 hex digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def verify_hash(data: bytes, expected: str) -> bool:
    """Whether stored bytes still match a recorded SHA-256."""
    return bool(expected) and sha256_hex(data) == expected.strip().lower()


def _same_origin(asset_url: str, page_url: str) -> bool:
    """True when both URLs share scheme+host (exact origin)."""
    a, b = urlparse(asset_url), urlparse(page_url)
    return (
        a.scheme in {"http", "https"}
        and a.scheme == b.scheme
        and (a.hostname or "") == (b.hostname or "")
        and (a.port or _default_port(a.scheme))
        == (b.port or _default_port(b.scheme))
    )


def _default_port(scheme: str) -> int:
    """Default port for a URL scheme."""
    return 443 if scheme == "https" else 80


def _data_uri(content: bytes, content_type: str) -> str:
    """Base64 data URI for one inlined asset."""
    mime = (content_type or "application/octet-stream").split(";")[0].strip()
    return f"data:{mime};base64," + base64.b64encode(content).decode()


def inline_html(
    html: str,
    page_url: str,
    fetch: FetchFn,
    max_total_bytes: int = MAX_TOTAL_INLINE_BYTES,
    max_asset_bytes: int = MAX_ASSET_BYTES,
    max_assets: int = MAX_ASSETS,
) -> Tuple[str, Dict[str, Any]]:
    """Inline same-origin assets into an HTML snapshot.

    Stylesheets become ``<style>`` blocks, scripts become
    inline ``<script>`` bodies, and images become data URIs.
    Cross-origin assets, oversized assets, and assets past the
    caps stay as absolute URLs. Relative URLs are absolutized
    either way so the snapshot renders standalone.

    Args:
        html: Serialized DOM HTML.
        page_url: Final page URL (asset resolution base).
        fetch: Asset fetcher returning (bytes|None, content_type).
        max_total_bytes: Cap on total inlined asset bytes.
        max_asset_bytes: Cap per asset.
        max_assets: Cap on inlined asset count.

    Returns:
        (snapshot_html, stats) where stats counts inlined,
        skipped_cross_origin, skipped_oversize, failed, and
        inlined_bytes.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    stats: Dict[str, Any] = {
        "inlined": 0, "skipped_cross_origin": 0,
        "skipped_oversize": 0, "failed": 0, "inlined_bytes": 0,
    }

    def _budget_left() -> bool:
        return (
            stats["inlined"] < max_assets
            and stats["inlined_bytes"] < max_total_bytes
        )

    def _fetch_asset(raw_url: str) -> Tuple[Optional[bytes], str, str]:
        """Resolve + fetch one asset; returns (bytes, type, abs_url)."""
        absolute = urljoin(page_url, raw_url)
        if absolute.startswith(("data:", "blob:", "javascript:")):
            return None, "", absolute
        if not _same_origin(absolute, page_url):
            stats["skipped_cross_origin"] += 1
            return None, "", absolute
        if not _budget_left():
            stats["skipped_oversize"] += 1
            return None, "", absolute
        try:
            content, content_type = fetch(absolute)
        except Exception:  # noqa: BLE001 - asset failure is non-fatal
            content, content_type = None, ""
        if content is None:
            stats["failed"] += 1
            return None, "", absolute
        if len(content) > max_asset_bytes or (
            stats["inlined_bytes"] + len(content) > max_total_bytes
        ):
            stats["skipped_oversize"] += 1
            return None, "", absolute
        stats["inlined"] += 1
        stats["inlined_bytes"] += len(content)
        return content, content_type, absolute

    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel") or []).lower()
        href = str(link.get("href") or "")
        if "stylesheet" not in rel:
            link["href"] = urljoin(page_url, href)
            continue
        content, _ctype, absolute = _fetch_asset(href)
        if content is None:
            link["href"] = absolute
            continue
        style = soup.new_tag("style")
        style.string = content.decode("utf-8", errors="replace")
        style["data-evidence-src"] = absolute
        link.replace_with(style)

    for script in soup.find_all("script", src=True):
        src = str(script.get("src") or "")
        content, _ctype, absolute = _fetch_asset(src)
        if content is None:
            script["src"] = absolute
            continue
        del script["src"]
        script.string = content.decode("utf-8", errors="replace")
        script["data-evidence-src"] = absolute

    for img in soup.find_all("img", src=True):
        src = str(img.get("src") or "")
        if src.startswith("data:"):
            continue
        content, content_type, absolute = _fetch_asset(src)
        if content is None:
            img["src"] = absolute
            continue
        img["src"] = _data_uri(content, content_type or "image/png")
        img["data-evidence-src"] = absolute

    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "")
        if href and not href.startswith(("#", "mailto:", "tel:", "javascript:")):
            anchor["href"] = urljoin(page_url, href)

    if soup.head is not None and soup.head.find("base") is None:
        base = soup.new_tag("base")
        base["href"] = page_url
        soup.head.insert(0, base)
    return str(soup), stats


def _requests_fetch(url: str) -> Tuple[Optional[bytes], str]:
    """Default asset fetcher (requests, investigator UA)."""
    import requests

    resp = requests.get(
        url,
        headers={"User-Agent": "Flowsint-OSINT/1.0 (local investigator tool)"},
        timeout=20,
    )
    if resp.status_code != 200:
        return None, ""
    return resp.content, resp.headers.get("Content-Type", "")


def capture_evidence(
    url: str,
    sketch_id: str = "",
    node_uuid: str = "",
) -> Dict[str, Any]:
    """Capture one page as a hashed evidence bundle.

    Args:
        url: Page URL to capture.
        sketch_id: Owning sketch (storage path segment).
        node_uuid: Source node uuid (storage path segment).

    Returns:
        Dict with ``status`` and, on success, file paths,
        filenames, SHA-256 hashes, byte sizes, final URL,
        redirect chain, HTTP status, page title, captured_at,
        and inlining stats. Never raises.
    """
    url = str(url or "").strip()
    result: Dict[str, Any] = {"status": "error", "url": url, "error": None}
    if not url.startswith(("http://", "https://")):
        result["error"] = "http(s) URL required"
        return result
    folder = (
        EVIDENCE_ROOT
        / (sketch_id or "unknown-sketch")
        / (node_uuid or "unknown-node")
    )
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result["error"] = f"storage: {exc}"
        return result
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        result["error"] = f"chrome_cdp unavailable: {exc}"
        return result

    redirects: List[str] = []
    status_code: Optional[int] = None
    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                page.set_viewport_size({
                    "width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT,
                })

                def _on_response(response: Any) -> None:
                    nonlocal status_code
                    try:
                        request = response.request
                        if request.is_navigation_request() and (
                            request.frame == page.main_frame
                        ):
                            status_code = response.status
                            chain = []
                            req = request
                            while req is not None:
                                chain.append(req.url)
                                req = req.redirected_from
                            redirects.clear()
                            redirects.extend(reversed(chain))
                    except Exception:  # noqa: BLE001 - metadata best-effort
                        pass

                page.on("response", _on_response)
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:  # noqa: BLE001 - busy pages still capture
                    pass
                page.wait_for_timeout(1500)
                final_url = page.url
                try:
                    title = page.title()
                except Exception:  # noqa: BLE001
                    title = ""
                screenshot = page.screenshot(type="png", full_page=True)
                raw_html = page.content()
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001 - report, never raise
        logger.warning("evidence capture session failed: %s", exc)
        result["error"] = f"browser session failed: {exc}"
        return result

    if len(raw_html.encode("utf-8", errors="ignore")) > MAX_HTML_BYTES:
        result["error"] = "page HTML exceeds evidence size cap"
        return result
    snapshot_html, stats = inline_html(raw_html, final_url, _requests_fetch)
    html_bytes = snapshot_html.encode("utf-8")
    html_hash = sha256_hex(html_bytes)
    shot_hash = sha256_hex(screenshot)
    captured_at = datetime.now(timezone.utc).isoformat()
    html_name = f"page-{html_hash[:12]}.html"
    shot_name = f"screenshot-{shot_hash[:12]}.png"
    html_path = folder / html_name
    shot_path = folder / shot_name
    metadata: Dict[str, Any] = {
        "url": url,
        "final_url": final_url,
        "redirect_chain": redirects or [url],
        "http_status": status_code,
        "title": title,
        "captured_at": captured_at,
        "sha256_html": html_hash,
        "sha256_screenshot": shot_hash,
        "html_bytes": len(html_bytes),
        "screenshot_bytes": len(screenshot),
        "html_file": str(html_path),
        "screenshot_file": str(shot_path),
        "inline_stats": stats,
        "capture_method": "chrome_cdp_full_page",
    }
    try:
        html_path.write_bytes(html_bytes)
        shot_path.write_bytes(screenshot)
        (folder / "metadata.json").write_text(
            json.dumps(metadata, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        result["error"] = f"save: {exc}"
        return result
    # Re-read and verify: the recorded hashes must match the
    # bytes on disk, or the bundle is worthless as evidence.
    if not (
        verify_hash(html_path.read_bytes(), html_hash)
        and verify_hash(shot_path.read_bytes(), shot_hash)
    ):
        result["error"] = "post-save hash verification failed"
        return result
    result.update(metadata)
    result["status"] = "success"
    result["html_filename"] = html_name
    result["screenshot_filename"] = shot_name
    logger.info(
        "evidence capture %s -> %s (html %s bytes sha256 %s…)",
        url, html_path, len(html_bytes), html_hash[:12],
    )
    return result
