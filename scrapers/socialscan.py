"""SocialScan availability checks (T02) — native implementation.

The socialscan package is not installed on Kali, so availability
checks are implemented natively: for each platform, fetch the
profile URL and classify the handle as taken / available /
unknown from definitive markers only (profile content present vs
explicit not-found). Ambiguous responses are "unknown" — never
reported as available on a guess.

Email checks cover the free signals that still answer without
keys: Gravatar registration and GitHub account linkage. (The
classic SocialScan email endpoints for Twitter/Instagram/etc.
now require auth and are not used.)
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/json",
}

# platform: (url template, taken markers, not-found markers)
_PLATFORMS: Dict[str, Any] = {
    "GitHub": (
        "https://github.com/{u}",
        ["contributions", "repositories", "followers"],
        ["not found", "page not found"],
    ),
    "GitLab": (
        "https://gitlab.com/{u}",
        ["member since", "projects"],
        ["page not found", "404"],
    ),
    "Reddit": (
        "https://www.reddit.com/user/{u}/",
        ["karma", "cake day"],
        ["page not found", "nobody on reddit goes by that name"],
    ),
    "Instagram": (
        "https://www.instagram.com/{u}/",
        ["followers", "following", "posts"],
        ["profile isn't available", "page not found"],
    ),
    "TikTok": (
        "https://www.tiktok.com/@{u}",
        ["followers", "following", "likes"],
        ["couldn't find this account"],
    ),
    "X (Twitter)": (
        "https://x.com/{u}",
        ["followers", "following"],
        ["this account doesn't exist"],
    ),
    "Twitch": (
        "https://www.twitch.tv/{u}",
        ["followers", "about"],
        ["content is unavailable", "page not found"],
    ),
    "Pinterest": (
        "https://www.pinterest.com/{u}/",
        ["followers", "following", "boards"],
        ["page not found", "couldn't find"],
    ),
    "Steam": (
        "https://steamcommunity.com/id/{u}",
        ["profile", "games"],
        ["the specified profile could not be found"],
    ),
    "Medium": (
        "https://medium.com/@{u}",
        ["followers", "following"],
        ["page not found", "404"],
    ),
    "Tumblr": (
        "https://{u}.tumblr.com/",
        ["posts", "follow"],
        ["there's nothing here", "page not found"],
    ),
    "Flickr": (
        "https://www.flickr.com/people/{u}/",
        ["photostream", "albums"],
        ["page not found", "not found"],
    ),
    "SoundCloud": (
        "https://soundcloud.com/{u}",
        ["followers", "tracks"],
        ["page not found", "we can't find that user"],
    ),
    "Spotify": (
        "https://open.spotify.com/user/{u}",
        ["playlists", "followers"],
        ["page not found"],
    ),
    "Keybase": (
        "https://keybase.io/{u}",
        ["proofs", "followers"],
        ["not found"],
    ),
    "Bluesky": (
        "https://bsky.app/profile/{u}.bsky.social",
        ["followers", "following", "posts"],
        ["profile not found", "could not be found"],
    ),
    "Telegram": (
        "https://t.me/{u}",
        ["subscribers", "members", "send message"],
        ["if you have telegram, you can contact"],
    ),
    "HackerNews": (
        "https://news.ycombinator.com/user?id={u}",
        ["created:", "karma:"],
        ["no such user"],
    ),
    "PyPI": (
        "https://pypi.org/user/{u}/",
        ["projects", "joined"],
        ["not found"],
    ),
    "Chess.com": (
        "https://www.chess.com/member/{u}",
        ["joined", "followers"],
        ["page not found", "member not found"],
    ),
}


def _fetch(url: str) -> "tuple[Optional[int], str]":
    """GET a URL; returns (status, lowercased body text)."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=20)
    except Exception as exc:  # noqa: BLE001
        logger.warning("socialscan fetch failed %s: %s", url, exc)
        return None, ""
    return resp.status_code, (resp.text or "").lower()


def classify(status: Optional[int], body_lower: str, taken: List[str], missing: List[str]) -> str:
    """Classify availability from HTTP status + marker presence."""
    if status is None:
        return "unknown"
    if status == 404:
        return "available"
    if any(marker in body_lower for marker in missing):
        return "available"
    if status == 200 and any(marker in body_lower for marker in taken):
        return "taken"
    return "unknown"


def check_username(username: str, platforms: Optional[List[str]] = None) -> Dict[str, Any]:
    """Check handle availability across platforms.

    Returns:
        Dict with per-platform {status, url} and counts. Never raises.
    """
    username = (username or "").strip().lstrip("@")
    result: Dict[str, Any] = {
        "username": username, "platforms": {},
        "taken": [], "available": [], "unknown": [], "error": None,
    }
    if not username:
        result["error"] = "username required"
        return result
    names = platforms or list(_PLATFORMS)
    for name in names:
        spec = _PLATFORMS.get(name)
        if not spec:
            continue
        template, taken, missing = spec
        url = template.format(u=username)
        status, body = _fetch(url)
        verdict = classify(status, body, taken, missing)
        result["platforms"][name] = {"status": verdict, "url": url, "http": status}
        result[verdict].append(name)
    return result


def check_email(email: str) -> Dict[str, Any]:
    """Check free registration signals for an email address.

    Returns:
        Dict with registered signals (gravatar/github) and error.
    """
    import requests

    email = (email or "").strip()
    result: Dict[str, Any] = {
        "email": email, "registered": [], "details": {}, "error": None,
    }
    if not email or "@" not in email:
        result["error"] = "invalid email"
        return result
    digest = hashlib.md5(email.lower().encode()).hexdigest()
    try:
        resp = requests.get(
            f"https://www.gravatar.com/{digest}.json",
            headers=_HEADERS, timeout=15,
        )
        if resp.status_code == 200:
            entry = (resp.json().get("entry") or [{}])[0]
            result["registered"].append("Gravatar")
            result["details"]["gravatar"] = {
                "display_name": entry.get("displayName"),
                "username": entry.get("preferredUsername"),
                "profile_url": entry.get("profileUrl"),
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning("socialscan gravatar failed %s: %s", email, exc)
    try:
        resp = requests.get(
            f"https://api.github.com/search/users?q={email}+in:email",
            headers=_HEADERS, timeout=20,
        )
        if resp.status_code == 200:
            items = resp.json().get("items") or []
            if items:
                result["registered"].append("GitHub")
                result["details"]["github"] = [
                    {"login": i.get("login"), "url": i.get("html_url")}
                    for i in items[:5]
                ]
        elif resp.status_code == 403:
            result["details"]["github_error"] = "rate limited (403)"
    except Exception as exc:  # noqa: BLE001
        logger.warning("socialscan github failed %s: %s", email, exc)
    return result
