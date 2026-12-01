"""XposedOrNot breach search (T89) — standalone email enricher source.

Free, no-key breach exposure via api.xposedornot.com:

- check-email: breach names for the address
- breach-analytics: per-breach details (date, domain, records)

Reuses the verified zehef._xposedornot implementation when the
zehef module is importable (same runtime directory on Kali), with
an identical local fallback so this module also works standalone.
Rate limits (2/sec, 25/hr, 100/day): a 429 is reported as an
error with its Retry-After, never retried in a loop and never
reported as "no breaches".
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def _get_json(url: str) -> "tuple[Optional[Any], Optional[str]]":
    """GET a URL; returns (json, error). 429 surfaces Retry-After."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=25)
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    if resp.status_code == 429:
        retry = resp.headers.get("Retry-After", "")
        return None, f"rate limited (429) retry-after={retry}"
    if resp.status_code == 404:
        return None, None  # XposedOrNot: not found == no breaches
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}"
    try:
        return resp.json(), None
    except ValueError:
        return None, "unparseable JSON"


def _lookup_local(email: str) -> Dict[str, Any]:
    """Local XposedOrNot lookup (mirrors zehef._xposedornot)."""
    out: Dict[str, Any] = {
        "breach_names": [], "details": [], "count": 0, "error": None,
    }
    check, err = _get_json(f"https://api.xposedornot.com/v1/check-email/{email}")
    if err:
        out["error"] = err
        return out
    if check and check.get("status") == "success":
        names = []
        for group in check.get("breaches") or []:
            if isinstance(group, list):
                names.extend(str(n) for n in group)
            elif group:
                names.append(str(group))
        out["breach_names"] = names
        out["count"] = len(names)
    analytics, err = _get_json(
        f"https://api.xposedornot.com/v1/breach-analytics?email={email}"
    )
    if err and not out["error"]:
        out["error"] = err
    if analytics:
        details = (
            analytics.get("breaches_details")
            or (analytics.get("ExposedBreaches") or {}).get("breaches_details")
            or []
        )
        out["details"] = [
            {
                "breach": d.get("breach"),
                "xposed_records": d.get("xposed_records"),
                "xposed_date": d.get("xposed_date"),
                "domain": d.get("domain"),
            }
            for d in details
            if isinstance(d, dict) and d.get("breach")
        ][:60]
        if analytics.get("breaches_count"):
            out["count"] = analytics["breaches_count"]
    return out


def lookup_email(email: str) -> Dict[str, Any]:
    """Look up breach exposure for one email address.

    Returns:
        Dict with email, breach_names, details, count, error.
        ``count`` is meaningful only when ``error`` is None.
    """
    email = (email or "").strip()
    result: Dict[str, Any] = {
        "email": email, "breach_names": [], "details": [],
        "count": 0, "error": None,
    }
    if not email or "@" not in email:
        result["error"] = "invalid email"
        return result
    try:
        from zehef import _xposedornot

        data = _xposedornot(email)
        result.update({
            "breach_names": data.get("breach_names") or [],
            "details": data.get("details") or [],
            "count": data.get("count") or 0,
        })
        return result
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 - fall back to local impl
        logger.warning("zehef xposedornot failed for %s: %s", email, exc)
    result.update(_lookup_local(email))
    return result
