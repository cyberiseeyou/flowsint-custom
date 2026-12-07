"""Email permutation generator + batch checker (T10).

Generates candidate email addresses from a person's name across
common patterns and domains, then batch-checks each candidate
against free no-registration signals:

- Gravatar profile existence (profile JSON 200 vs 404) — proves
  the address is registered with Gravatar/WordPress, a strong
  existence signal.
- XposedOrNot breach presence (optional, slower) — proves the
  address appears in breach data.

A candidate is reported as a *candidate*: signal hits show the
address exists somewhere, not that it belongs to the subject.
Unvalidated permutations are returned separately so the caller
can keep them as leads without creating Email nodes.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_DOMAINS = [
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com",
    "icloud.com", "aol.com", "proton.me",
]
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def _clean_part(part: str) -> str:
    """Lowercase a name part and strip non-alphanumerics."""
    return re.sub(r"[^a-z0-9]", "", (part or "").lower())


def generate_permutations(
    first: str,
    last: str,
    middle: str = "",
    domains: Optional[List[str]] = None,
    birth_year: Optional[int] = None,
) -> List[str]:
    """Generate candidate email addresses from name parts.

    Patterns cover first.last, firstlast, flast, firstl, last.first,
    first_middle_last variants, initial forms, and birth-year
    suffixes when a year is known. Order is most-common first;
    duplicates are removed.
    """
    f, l, m = _clean_part(first), _clean_part(last), _clean_part(middle)
    if not (f and l):
        return []
    fi, li = f[0], l[0]
    locals_: List[str] = [
        f"{f}.{l}", f"{f}{l}", f"{fi}{l}", f"{f}{li}", f"{l}.{f}",
        f"{l}{f}", f"{f}_{l}", f"{fi}.{l}", f"{f}.{li}",
        f"{l}{fi}", f"{fi}{li}", f"{f}-{l}", f"{l}-{f}",
        f"{l}.{fi}", f"{f}{li}{fi}",
    ]
    if m:
        mi = m[0]
        locals_ += [
            f"{f}.{mi}.{l}", f"{f}{mi}{l}", f"{fi}{mi}{l}",
            f"{f}.{m}.{l}", f"{f}{m}{l}",
        ]
    if birth_year:
        year = str(birth_year)
        locals_ += [
            f"{f}.{l}{year}", f"{f}{l}{year}", f"{fi}{l}{year}",
            f"{f}.{l}{year[-2:]}", f"{f}{l}{year[-2:]}",
        ]
    domains = domains or DEFAULT_DOMAINS
    out: List[str] = []
    seen: set = set()
    for local in locals_:
        for domain in domains:
            email = f"{local}@{domain.strip().lower()}"
            if email not in seen:
                seen.add(email)
                out.append(email)
    return out


def gravatar_exists(email: str) -> bool:
    """True when a Gravatar profile exists for the email (HTTP 200)."""
    import requests

    digest = hashlib.md5(email.strip().lower().encode()).hexdigest()
    try:
        resp = requests.get(
            f"https://www.gravatar.com/{digest}.json",
            headers=_HEADERS, timeout=15,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("gravatar check failed %s: %s", email, exc)
        return False
    return resp.status_code == 200


def xposedornot_breached(email: str) -> Optional[int]:
    """Breach count from XposedOrNot, or None when unknown/clean."""
    import requests

    try:
        resp = requests.get(
            f"https://api.xposedornot.com/v1/check-email/{email}",
            headers=_HEADERS, timeout=20,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("xposedornot check failed %s: %s", email, exc)
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    if data.get("status") != "success":
        return None
    count = 0
    for group in data.get("breaches") or []:
        count += len(group) if isinstance(group, list) else 1
    return count or None


def check_permutations(
    first: str,
    last: str,
    middle: str = "",
    domains: Optional[List[str]] = None,
    birth_year: Optional[int] = None,
    use_breach_check: bool = False,
    max_checks: int = 250,
) -> Dict[str, Any]:
    """Generate permutations and batch-check them for existence signals.

    Returns:
        Dict with generated count, validated candidates (each with
        signals), and the unvalidated remainder count. Never raises.
    """
    candidates = generate_permutations(first, last, middle, domains, birth_year)
    result: Dict[str, Any] = {
        "generated": len(candidates), "checked": 0,
        "validated": [], "unvalidated": [], "error": None,
    }
    if not candidates:
        result["error"] = "first and last name required"
        return result
    for email in candidates[:max_checks]:
        result["checked"] += 1
        signals: List[str] = []
        breach_count: Optional[int] = None
        if gravatar_exists(email):
            signals.append("gravatar_profile")
        if use_breach_check:
            breach_count = xposedornot_breached(email)
            if breach_count:
                signals.append("xposedornot_breach")
        entry = {
            "email": email,
            "signals": signals,
            "breach_count": breach_count,
        }
        if signals:
            result["validated"].append(entry)
        else:
            result["unvalidated"].append(email)
    result["unvalidated"] = result["unvalidated"][:100]
    return result
