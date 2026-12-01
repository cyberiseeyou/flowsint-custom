"""Have I Been Pwned no-key lookup (T06) via unifiedsearch.

HIBP's keyed API is excluded by the free/no-registration rule.
The website's own unifiedsearch endpoint
(https://haveibeenpwned.com/unifiedsearch/{email}) returns breach
and paste data without a key, but sits behind Cloudflare — so the
request runs as an in-page fetch() inside Mat's real Chrome via
CDP (the shared stealth pattern), from the haveibeenpwned.com
origin.

Fail-loud contract: this endpoint is undocumented and can
silently change. Any non-200, challenge page, or unparseable
payload returns an explicit error — the caller must never read
that as "no breaches". XposedOrNot (T89) is the primary breach
source; HIBP is a corroborating second source.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

BASE = "https://haveibeenpwned.com"


def parse_unifiedsearch(payload: Any) -> Dict[str, Any]:
    """Parse a unifiedsearch JSON payload into breaches + pastes.

    Raises:
        ValueError: When the payload does not have the expected
            shape (caller turns this into a loud error).
    """
    if not isinstance(payload, dict):
        raise ValueError("unifiedsearch payload is not an object")
    if "Breaches" not in payload and "Pastes" not in payload:
        raise ValueError("unifiedsearch payload missing Breaches/Pastes keys")
    breaches: List[Dict[str, Any]] = []
    for item in payload.get("Breaches") or []:
        if not isinstance(item, dict):
            continue
        breaches.append({
            "name": item.get("Name"),
            "title": item.get("Title"),
            "domain": item.get("Domain"),
            "breach_date": item.get("BreachDate"),
            "pwn_count": item.get("PwnCount"),
            "data_classes": item.get("DataClasses") or [],
            "is_verified": item.get("IsVerified"),
            "is_sensitive": item.get("IsSensitive"),
        })
    pastes: List[Dict[str, Any]] = []
    for item in payload.get("Pastes") or []:
        if not isinstance(item, dict):
            continue
        pastes.append({
            "source": item.get("Source"),
            "id": item.get("Id"),
            "title": item.get("Title"),
            "date": item.get("Date"),
            "email_count": item.get("EmailCount"),
        })
    return {"breaches": breaches, "pastes": pastes}


def _fetch_via_cdp(email: str) -> Dict[str, Any]:
    """Run the unifiedsearch fetch inside Mat's real Chrome."""
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        return {"error": f"chrome_cdp unavailable: {exc}"}
    url = f"{BASE}/unifiedsearch/{quote(email)}"
    with ChromeSession() as browser:
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            page.goto(BASE, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            outcome = page.evaluate("""async (url) => {
                try {
                    const resp = await fetch(url, {headers: {'Accept': 'application/json'}});
                    const text = await resp.text();
                    return {status: resp.status, text: text.slice(0, 200000)};
                } catch (e) {
                    return {status: 0, text: String(e)};
                }
            }""", url)
        finally:
            page.close()
    status = (outcome or {}).get("status") or 0
    text = (outcome or {}).get("text") or ""
    if status != 200:
        return {"error": f"unifiedsearch HTTP {status} (fail-loud: not a clean result)"}
    if re.search(r"just a moment|verify you are human|attention required", text, re.IGNORECASE):
        return {"error": "Cloudflare challenge intercepted unifiedsearch"}
    try:
        payload = json.loads(text)
    except ValueError:
        return {"error": "unifiedsearch returned non-JSON (endpoint changed?)"}
    try:
        parsed = parse_unifiedsearch(payload)
    except ValueError as exc:
        return {"error": f"unifiedsearch shape changed: {exc}"}
    parsed["error"] = None
    return parsed


def lookup_email(email: str) -> Dict[str, Any]:
    """Look up HIBP breach/paste exposure for one email address.

    Returns:
        Dict with email, breaches, pastes, count, error. ``count``
        is meaningful only when ``error`` is None.
    """
    email = (email or "").strip()
    result: Dict[str, Any] = {
        "email": email, "breaches": [], "pastes": [],
        "count": 0, "error": None,
    }
    if not email or "@" not in email:
        result["error"] = "invalid email"
        return result
    try:
        outcome = _fetch_via_cdp(email)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"CDP fetch failed: {exc}"
        return result
    if outcome.get("error"):
        result["error"] = outcome["error"]
        return result
    result["breaches"] = outcome.get("breaches") or []
    result["pastes"] = outcome.get("pastes") or []
    result["count"] = len(result["breaches"])
    return result
