"""GitHub email finder (T93) — unauthenticated public API.

Given a GitHub username, harvests email addresses the account has
published publicly:

- profile email + blog/website fields
- commit author/committer emails from public PushEvents
- commit author emails from the user's own public repos (fallback
  when events carry no commits)

``@users.noreply.github.com`` addresses are recorded separately:
they identify the account but are not deliverable mailboxes.
Unauthenticated rate limits apply (60 req/hr); a 403 rate-limit
response stops further calls and is reported, never retried in a
loop.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_API = "https://api.github.com"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "application/vnd.github+json",
}
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")


def _get_json(url: str) -> "tuple[Optional[Any], Optional[str]]":
    """GET a GitHub API URL; returns (json, error)."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=25)
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    if resp.status_code == 403:
        return None, "github rate limit (403)"
    if resp.status_code == 404:
        return None, "not found (404)"
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}"
    try:
        return resp.json(), None
    except ValueError:
        return None, "unparseable JSON"


def _is_noreply(email: str) -> bool:
    """True for GitHub noreply commit addresses."""
    return email.lower().endswith("@users.noreply.github.com")


def _valid_email(email: Any) -> Optional[str]:
    """Return the cleaned email when syntactically valid, else None."""
    if not isinstance(email, str):
        return None
    email = email.strip()
    return email if _EMAIL_RE.match(email) else None


def emails_from_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Extract commit author emails from public-events payloads."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for event in events or []:
        if not isinstance(event, dict) or event.get("type") != "PushEvent":
            continue
        repo = (event.get("repo") or {}).get("name") or ""
        for commit in (event.get("payload") or {}).get("commits") or []:
            if not isinstance(commit, dict):
                continue
            for role in ("author", "committer"):
                person = commit.get(role) or {}
                email = _valid_email(person.get("email"))
                if not email or email.lower() in seen:
                    continue
                seen.add(email.lower())
                out.append({
                    "email": email,
                    "name": person.get("name"),
                    "source": f"commit {role} in {repo}" if repo else f"commit {role}",
                    "repo": repo,
                    "noreply": _is_noreply(email),
                })
    return out


def emails_from_commits(commits: List[Dict[str, Any]], repo: str) -> List[Dict[str, Any]]:
    """Extract author/committer emails from a commits-list payload."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for commit in commits or []:
        if not isinstance(commit, dict):
            continue
        inner = commit.get("commit") or {}
        for role in ("author", "committer"):
            person = inner.get(role) or {}
            email = _valid_email(person.get("email"))
            if not email or email.lower() in seen:
                continue
            seen.add(email.lower())
            out.append({
                "email": email,
                "name": person.get("name"),
                "source": f"commit {role} in {repo}",
                "repo": repo,
                "noreply": _is_noreply(email),
                "date": person.get("date"),
            })
    return out


def find_emails(username: str, max_repos: int = 5) -> Dict[str, Any]:
    """Find publicly published emails for a GitHub username.

    Returns:
        Dict with profile summary, emails (each with source +
        noreply flag), noreply_emails, errors. Never raises.
    """
    username = (username or "").strip()
    result: Dict[str, Any] = {
        "username": username, "profile": None, "emails": [],
        "noreply_emails": [], "errors": {},
    }
    if not username:
        result["errors"]["input"] = "username required"
        return result

    profile, err = _get_json(f"{_API}/users/{username}")
    if err:
        result["errors"]["profile"] = err
        return result
    result["profile"] = {
        "login": profile.get("login"),
        "name": profile.get("name"),
        "url": profile.get("html_url"),
        "avatar_url": profile.get("avatar_url"),
        "blog": profile.get("blog"),
        "company": profile.get("company"),
        "location": profile.get("location"),
        "bio": profile.get("bio"),
        "public_repos": profile.get("public_repos"),
        "followers": profile.get("followers"),
        "created_at": profile.get("created_at"),
    }
    found: Dict[str, Dict[str, Any]] = {}

    def _add(entry: Dict[str, Any]) -> None:
        key = entry["email"].lower()
        if key not in found:
            found[key] = entry

    profile_email = _valid_email(profile.get("email"))
    if profile_email:
        _add({
            "email": profile_email, "name": profile.get("name"),
            "source": "profile email", "repo": "",
            "noreply": _is_noreply(profile_email),
        })

    events, err = _get_json(f"{_API}/users/{username}/events/public?per_page=100")
    if err:
        result["errors"]["events"] = err
    elif isinstance(events, list):
        for entry in emails_from_events(events):
            _add(entry)

    if not any(not e["noreply"] for e in found.values()):
        repos, err = _get_json(
            f"{_API}/users/{username}/repos?per_page=100&sort=pushed"
        )
        if err:
            result["errors"]["repos"] = err
        elif isinstance(repos, list):
            checked = 0
            for repo in repos:
                if checked >= max_repos:
                    break
                if not isinstance(repo, dict) or repo.get("fork"):
                    continue
                full = repo.get("full_name") or ""
                if not full:
                    continue
                checked += 1
                commits, err = _get_json(
                    f"{_API}/repos/{full}/commits?author={username}&per_page=30"
                )
                if err:
                    result["errors"][f"commits:{full}"] = err
                    if "rate limit" in err:
                        break
                    continue
                if isinstance(commits, list):
                    for entry in emails_from_commits(commits, full):
                        _add(entry)

    for entry in found.values():
        if entry["noreply"]:
            result["noreply_emails"].append(entry)
        else:
            result["emails"].append(entry)
    return result
