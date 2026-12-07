"""Zehef-style email profile aggregation (T88), native implementation.

Aggregates the free, no-registration public sources Zehef-style
tools use, returning actual profile data (not links to data):

- Gravatar profile JSON (display name, username, photos, linked
  accounts with usernames, personal URLs, location, bio)
- GitHub user search by email (login, avatar, profile details)
- XposedOrNot breach exposure (breach names + analytics)
- psbdmp paste search (paste IDs/dates when reachable)

Every source is validated independently: a failing or empty source
is dropped and logged in ``errors``; the run never fails on one bad
source. Public APIs are queried over plain HTTP with a browser
user-agent; no account or API key is used anywhere.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def _get_json(url: str, timeout: int = 25) -> Optional[Any]:
    """GET a URL and return parsed JSON, or None on any failure."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - per-source isolation
        logger.warning("zehef fetch failed %s: %s", url, exc)
        return None
    if resp.status_code != 200:
        logger.warning("zehef fetch %s -> HTTP %s", url, resp.status_code)
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def _gravatar(email: str) -> Optional[Dict[str, Any]]:
    """Fetch the Gravatar profile for an email, if one exists."""
    digest = hashlib.md5(email.strip().lower().encode()).hexdigest()
    data = _get_json(f"https://www.gravatar.com/{digest}.json")
    if not data or not data.get("entry"):
        return None
    entry = data["entry"][0]
    photos = [p.get("value") for p in entry.get("photos") or [] if p.get("value")]
    if entry.get("thumbnailUrl"):
        photos.append(entry["thumbnailUrl"])
    accounts = [
        {
            "domain": a.get("domain"),
            "url": a.get("url"),
            "username": a.get("username"),
            "verified": a.get("verified"),
        }
        for a in entry.get("accounts") or []
        if a.get("url") or a.get("username")
    ]
    return {
        "hash": digest,
        "profile_url": entry.get("profileUrl"),
        "display_name": entry.get("displayName"),
        "preferred_username": entry.get("preferredUsername"),
        "name": (entry.get("name") or {}).get("formatted"),
        "about": entry.get("aboutMe"),
        "location": entry.get("currentLocation"),
        "photos": list(dict.fromkeys(photos)),
        "accounts": accounts,
        "urls": [
            {"title": u.get("title"), "value": u.get("value")}
            for u in entry.get("urls") or []
            if u.get("value")
        ],
    }


def _github(email: str) -> List[Dict[str, Any]]:
    """Search GitHub users by email; return profile details per match."""
    data = _get_json(
        f"https://api.github.com/search/users?q={email}+in:email"
    )
    if not data:
        return []
    out: List[Dict[str, Any]] = []
    for item in (data.get("items") or [])[:5]:
        login = item.get("login")
        if not login:
            continue
        profile: Dict[str, Any] = {
            "login": login,
            "url": item.get("html_url"),
            "avatar_url": item.get("avatar_url"),
            "type": item.get("type"),
        }
        detail = _get_json(f"https://api.github.com/users/{login}")
        if detail:
            for key in (
                "name", "company", "blog", "location", "email", "bio",
                "public_repos", "followers", "following", "created_at",
            ):
                if detail.get(key) is not None:
                    profile[key] = detail[key]
        out.append(profile)
    return out


def _xposedornot(email: str) -> Dict[str, Any]:
    """Fetch XposedOrNot breach exposure for an email."""
    out: Dict[str, Any] = {"breach_names": [], "details": [], "count": 0}
    check = _get_json(f"https://api.xposedornot.com/v1/check-email/{email}")
    if check and check.get("status") == "success":
        names: List[str] = []
        for group in check.get("breaches") or []:
            if isinstance(group, list):
                names.extend(str(n) for n in group)
            elif group:
                names.append(str(group))
        out["breach_names"] = names
        out["count"] = len(names)
    analytics = _get_json(
        f"https://api.xposedornot.com/v1/breach-analytics?email={email}"
    )
    if analytics:
        details = analytics.get("breaches_details") or (analytics.get("ExposedBreaches") or {}).get("breaches_details") or []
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


def _pastes(email: str) -> List[Dict[str, Any]]:
    """Search psbdmp for pastes containing the email (best effort)."""
    data = _get_json(f"https://psbdmp.ws/api/search/{email}", timeout=20)
    if not data:
        return []
    rows = data.get("data") or data.get("results") or []
    return [
        {
            "id": r.get("id"),
            "date": r.get("time") or r.get("date"),
            "url": f"https://pastebin.com/{r.get('id')}" if r.get("id") else None,
        }
        for r in rows[:20]
        if isinstance(r, dict) and r.get("id")
    ]


def lookup_email(email: str) -> Dict[str, Any]:
    """Aggregate all Zehef sources for one email address.

    Args:
        email: Email address to profile.

    Returns:
        Dict with email, gravatar, github, breaches, pastes, and
        per-source errors. Never raises.
    """
    email = (email or "").strip()
    result: Dict[str, Any] = {
        "email": email,
        "gravatar": None,
        "github": [],
        "breaches": {"breach_names": [], "details": [], "count": 0},
        "pastes": [],
        "errors": {},
    }
    if not email or "@" not in email:
        result["errors"]["input"] = "invalid email"
        return result
    for name, fn in (
        ("gravatar", _gravatar),
        ("github", _github),
        ("breaches", _xposedornot),
        ("pastes", _pastes),
    ):
        try:
            result[name] = fn(email)
        except Exception as exc:  # noqa: BLE001 - per-source isolation
            logger.warning("zehef %s failed for %s: %s", name, email, exc)
            result["errors"][name] = str(exc)
    return result
