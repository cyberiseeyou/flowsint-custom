"""WhatsMyName username search (T01), dataset-driven.

Uses the public WhatsMyName dataset (WebBreacher/WhatsMyName,
~690 sites) with its existence/missing string checks — the
message-string logic that distinguishes WhatsMyName from
status-code-only checkers. The dataset is fetched once and cached
next to this module for 7 days; no account or API key is needed.

A site counts as FOUND only when the response status equals the
site's e_code, the e_string marker is present, and the m_string
marker is absent. Anything else (timeout, block, ambiguous) is
dropped and counted, never reported as found.
"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

DATASET_URL = (
    "https://raw.githubusercontent.com/WebBreacher/WhatsMyName/main/wmn-data.json"
)
CACHE_PATH = Path(__file__).resolve().parent / "wmn-data.json"
CACHE_TTL_S = 7 * 24 * 3600

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _load_dataset() -> List[Dict[str, Any]]:
    """Load the WMN dataset from cache, refreshing when stale."""
    import requests

    if CACHE_PATH.exists() and time.time() - CACHE_PATH.stat().st_mtime < CACHE_TTL_S:
        try:
            data = json.loads(CACHE_PATH.read_text())
            return data.get("sites") or []
        except (ValueError, OSError):
            pass
    try:
        resp = requests.get(DATASET_URL, headers=_HEADERS, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        try:
            CACHE_PATH.write_text(json.dumps(data))
        except OSError as exc:
            logger.warning("wmn cache write failed: %s", exc)
        return data.get("sites") or []
    except Exception as exc:  # noqa: BLE001 - fall back to stale cache
        logger.warning("wmn dataset fetch failed: %s", exc)
        if CACHE_PATH.exists():
            try:
                return json.loads(CACHE_PATH.read_text()).get("sites") or []
            except (ValueError, OSError):
                return []
        return []


def _check_site(site: Dict[str, Any], username: str, timeout: int = 12) -> Optional[Dict[str, Any]]:
    """Check one site for a username; return a hit dict or None."""
    import requests

    uri = str(site.get("uri_check") or "")
    if "{account}" not in uri:
        return None
    url = uri.replace("{account}", quote(username, safe=""))
    try:
        resp = requests.get(
            url, headers=_HEADERS, timeout=timeout, allow_redirects=True
        )
    except Exception:  # noqa: BLE001 - unreachable site is not a hit
        return None
    body = resp.text or ""
    e_code = site.get("e_code")
    e_string = str(site.get("e_string") or "")
    m_string = str(site.get("m_string") or "")
    m_code = site.get("m_code")
    if e_code is not None and resp.status_code != e_code:
        return None
    if e_string and e_string not in body:
        return None
    if m_string and m_string in body:
        return None
    if m_code is not None and resp.status_code == m_code and not e_string:
        return None
    pretty = str(site.get("uri_pretty") or url).replace(
        "{account}", quote(username, safe="")
    )
    return {
        "site": site.get("name"),
        "url": pretty,
        "category": site.get("cat"),
        "status_code": resp.status_code,
    }


def search_username(
    username: str,
    max_sites: int = 0,
    categories: Optional[List[str]] = None,
    workers: int = 24,
) -> Dict[str, Any]:
    """Search a username across the WhatsMyName site list.

    Args:
        username: Handle to search.
        max_sites: Cap on sites checked (0 = all valid sites).
        categories: Optional WMN category filter (e.g. ["social"]).
        workers: Concurrent check threads.

    Returns:
        Dict with username, found hits, checked count, dataset size.
    """
    username = (username or "").strip()
    result: Dict[str, Any] = {
        "username": username, "found": [], "checked": 0,
        "dataset_sites": 0, "error": None,
    }
    if not username:
        result["error"] = "username required"
        return result
    sites = [s for s in _load_dataset() if s.get("valid", True)]
    result["dataset_sites"] = len(sites)
    if not sites:
        result["error"] = "WhatsMyName dataset unavailable"
        return result
    if categories:
        wanted = {c.lower() for c in categories}
        sites = [s for s in sites if str(s.get("cat") or "").lower() in wanted]
    if max_sites and max_sites > 0:
        sites = sites[:max_sites]

    found: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_check_site, s, username): s for s in sites}
        for future in as_completed(futures):
            result["checked"] += 1
            try:
                hit = future.result()
            except Exception:  # noqa: BLE001 - one site never kills the run
                hit = None
            if hit:
                found.append(hit)
    found.sort(key=lambda h: str(h.get("site") or ""))
    result["found"] = found
    return result
