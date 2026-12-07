"""CNAM (caller-ID name) lookup for US numbers (T159).

Two free, no-registration sources, verified live 2026-12-02:

- **FreeCNAM.org** — community CNAM dip: ``GET https://freecnam.org/dip?q=<10 digits>``
  returns the raw 15-character CNAM string (a person/business name,
  a ``CITY ST`` generic for wireless numbers, or ``UNKNOWN``).
  Plain HTTP, no bot wall; "common sense" rate limits apply, so
  calls are spaced.
- **VeriRoute Intel free web tool** — authoritative LRN-dip CNAM
  plus carrier and line type, behind a Turnstile-guarded form
  (one free lookup per day). Reached through Mat's real Chrome
  via CDP (``chrome_cdp.ChromeSession``); only the opened tab is
  closed. Used as the second opinion when FreeCNAM returns a
  generic city/state or UNKNOWN.

CNAM is the name registered for caller-ID display — ownership
evidence, not proof of who uses the number today. The enricher
treats a matching name as corroboration and a different name as
a lead only.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

import phone_tools

FREECNAM_DIP_URL = "https://freecnam.org/dip"
VERIROUTE_TOOL_URL = "https://verirouteintel.com/tools/cnam-lookup"
USER_AGENT = "flowsint-osint/1.0 (+local investigator tooling)"

KIND_NAME = "name"
KIND_CITY_STATE = "city_state"
KIND_UNKNOWN = "unknown"
KIND_EMPTY = "empty"

STATE_CODES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
}

_UNKNOWN_VALUES = {
    "UNKNOWN", "UNAVAILABLE", "NO NAME", "PRIVATE", "ANONYMOUS",
    "OUT OF AREA", "NOT AVAILABLE", "WIRELESS CALLER", "CELL PHONE",
    "UNKNOWN NAME", "NO CALLER ID", "RESTRICTED",
}

# FreeCNAM asks for "common sense" rate limits; keep dips spaced.
_MIN_DIP_INTERVAL_SECONDS = 2.0
_last_dip_at = 0.0


def digits10(raw: str) -> str:
    """Last 10 digits of a phone number (NANP national form)."""
    return re.sub(r"\D", "", raw or "")[-10:]


def classify_cnam(raw: Optional[str], region_hint: Optional[str] = None) -> Dict[str, Any]:
    """Classify a raw CNAM string.

    CNAM databases return three shapes: a registered name
    (``ROBERTA LABAUME``, ``MAPLE ST BAKERY``), a generic
    ``CITY ST`` for numbers without a registered name (typical
    for wireless), or an unknown marker. A trailing two-letter
    state code marks the generic form — registered names do not
    end in a bare state code.

    Args:
        raw: Raw CNAM text from a source (may be None).
        region_hint: Rate-center region like ``"Terre Haute, IN"``
            from libphonenumber; an exact ``CITY ST`` match with
            the hint confirms the generic form.

    Returns:
        Dict with ``kind`` (name / city_state / unknown / empty),
        ``name`` (title-cased when kind is name), ``city`` and
        ``state`` (when kind is city_state), and ``raw``.
    """
    text = re.sub(r"\s+", " ", (raw or "").strip()).upper()
    result: Dict[str, Any] = {
        "kind": KIND_EMPTY, "name": None, "city": None,
        "state": None, "raw": text or None,
    }
    if not text:
        return result
    if text in _UNKNOWN_VALUES:
        result["kind"] = KIND_UNKNOWN
        return result
    tokens = text.split(" ")
    if len(tokens) >= 2 and tokens[-1] in STATE_CODES:
        city = " ".join(tokens[:-1]).title()
        result.update(kind=KIND_CITY_STATE, city=city, state=tokens[-1])
        return result
    if region_hint:
        hint = re.sub(r"\s+", " ", region_hint.replace(",", " ")).strip().upper()
        if text == hint:
            parts = hint.split(" ")
            if parts and parts[-1] in STATE_CODES:
                result.update(
                    kind=KIND_CITY_STATE,
                    city=" ".join(parts[:-1]).title(),
                    state=parts[-1],
                )
                return result
    result.update(kind=KIND_NAME, name=text.title())
    return result


def name_tokens(name: str) -> List[str]:
    """Lowercased alpha tokens of a person name, suffixes dropped."""
    tokens = re.findall(r"[a-z]+", (name or "").lower())
    return [t for t in tokens if t not in {"jr", "sr", "ii", "iii", "iv", "md", "esq"}]


def cnam_name_matches(cnam_name: str, person_name: str) -> bool:
    """Whether a CNAM name plausibly names a known person.

    CNAM strings are 15 characters max, often ``LAST FIRST`` and
    truncated, so matching is token-based: surname must match
    exactly and the first-name token must match exactly, by
    initial, or as a truncation prefix. Surname-only never
    matches (households share surnames).

    Args:
        cnam_name: CNAM display name (any case/order).
        person_name: Candidate person's full name.

    Returns:
        True when surname + first name (or initial/prefix) agree.
    """
    c_tokens = name_tokens(cnam_name)
    p_tokens = name_tokens(person_name)
    if len(c_tokens) < 2 or len(p_tokens) < 2:
        return False
    p_first, p_last = p_tokens[0], p_tokens[-1]
    if p_last not in c_tokens:
        return False
    others = [t for t in c_tokens if t != p_last]
    for token in others:
        if token == p_first:
            return True
        if len(token) == 1 and p_first.startswith(token):
            return True
        if len(token) >= 3 and p_first.startswith(token):
            return True
        if len(p_first) >= 3 and token.startswith(p_first):
            return True
    return False


def freecnam_dip(number10: str, timeout: int = 20) -> Optional[str]:
    """One FreeCNAM dip; returns the raw CNAM text or None."""
    global _last_dip_at
    import requests

    wait = _MIN_DIP_INTERVAL_SECONDS - (time.monotonic() - _last_dip_at)
    if wait > 0:
        time.sleep(wait)
    _last_dip_at = time.monotonic()
    try:
        response = requests.get(
            FREECNAM_DIP_URL,
            params={"q": number10},
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
        )
    except Exception:
        return None
    if response.status_code != 200:
        return None
    text = (response.text or "").strip()
    return text or None


def parse_veriroute_result(page_text: str) -> Dict[str, Any]:
    """Extract CNAM/carrier/line-type from VeriRoute result text.

    The tool renders labelled rows (``Caller Name``, ``Carrier``,
    ``Line Type``). Parsing is label-anchored and tolerant of
    layout changes; returns empty values when labels are absent.
    """
    text = page_text or ""
    result: Dict[str, Any] = {"cnam": None, "carrier": None, "line_type": None}
    patterns = {
        "cnam": r"Caller Name(?:\s*\(CNAM\))?\s*[:\n]\s*([^\n]{1,60})",
        "carrier": r"Carrier\s*[:\n]\s*([^\n]{1,80})",
        "line_type": r"Line Type\s*[:\n]\s*([^\n]{1,40})",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            value = match.group(1).strip().strip(":")
            if value and value.lower() not in {"looking up…", "looking up..."}:
                result[key] = value
    return result


def veriroute_cnam(number10: str, timeout_seconds: int = 60) -> Dict[str, Any]:
    """CNAM lookup through the VeriRoute free web tool via CDP.

    Submits the number in Mat's real Chrome and waits for the
    Turnstile-guarded result to render. The tool allows one free
    lookup per day; a limit message is reported as an error so
    the caller can close incomplete with the reason.

    Returns:
        Dict with ``cnam``, ``carrier``, ``line_type``, ``error``.
    """
    from chrome_cdp import ChromeSession

    result: Dict[str, Any] = {
        "cnam": None, "carrier": None, "line_type": None, "error": None,
    }
    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                page.goto(
                    VERIROUTE_TOOL_URL,
                    wait_until="domcontentloaded",
                    timeout=45000,
                )
                page.wait_for_timeout(1500)
                page.fill("#toolPhoneInput", number10)
                page.click(
                    "form button[type=submit], form input[type=submit]",
                    timeout=8000,
                )
                deadline = time.monotonic() + timeout_seconds
                text = ""
                while time.monotonic() < deadline:
                    page.wait_for_timeout(2500)
                    text = page.evaluate(
                        "() => document.body ? document.body.innerText : ''"
                    ) or ""
                    lowered = text.lower()
                    if "free lookup" in lowered and (
                        "limit" in lowered or "already used" in lowered
                        or "come back" in lowered
                    ):
                        result["error"] = "veriroute daily free lookup limit reached"
                        return result
                    parsed = parse_veriroute_result(text)
                    if parsed["cnam"]:
                        result.update(parsed)
                        return result
                result["error"] = "veriroute result did not render (Turnstile or timeout)"
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001 - report, never raise into host API
        result["error"] = f"veriroute lookup failed: {exc}"
    return result


def lookup_cnam(raw_phone: str, use_veriroute: bool = True) -> Dict[str, Any]:
    """Full CNAM lookup: FreeCNAM first, VeriRoute second opinion.

    Args:
        raw_phone: Phone number in any format.
        use_veriroute: When True and FreeCNAM returns no name,
            consult the VeriRoute tool (browser-backed; the host
            handler serializes it under the browser lock).

    Returns:
        Dict: ``phone``, ``e164``, ``cnam_name``, ``cnam_kind``,
        ``cnam_source``, ``cnam_city``, ``cnam_state``,
        ``carrier``, ``line_type``, ``sources_checked``,
        ``source_results`` (per-source raw outcomes), ``errors``.
    """
    normalized = phone_tools.normalize_phone(raw_phone)
    number10 = digits10(raw_phone)
    region_hint = normalized.get("region")
    outcome: Dict[str, Any] = {
        "phone": raw_phone,
        "e164": normalized.get("e164"),
        "cnam_name": None,
        "cnam_kind": KIND_EMPTY,
        "cnam_source": None,
        "cnam_city": None,
        "cnam_state": None,
        "carrier": normalized.get("carrier"),
        "line_type": normalized.get("line_type"),
        "sources_checked": [],
        "source_results": {},
        "errors": [],
    }
    if len(number10) != 10:
        outcome["errors"].append("not a 10-digit NANP number; CNAM not applicable")
        return outcome

    raw = freecnam_dip(number10)
    outcome["sources_checked"].append("freecnam")
    classified = classify_cnam(raw, region_hint=region_hint)
    outcome["source_results"]["freecnam"] = classified
    if classified["kind"] == KIND_NAME:
        outcome.update(
            cnam_name=classified["name"],
            cnam_kind=KIND_NAME,
            cnam_source="freecnam",
        )
        return outcome
    outcome.update(
        cnam_kind=classified["kind"],
        cnam_city=classified["city"],
        cnam_state=classified["state"],
        cnam_source="freecnam" if raw else None,
    )
    if raw is None:
        outcome["errors"].append("freecnam dip failed (no response)")

    if use_veriroute:
        outcome["sources_checked"].append("veriroute")
        vr = veriroute_cnam(number10)
        outcome["source_results"]["veriroute"] = vr
        if vr.get("carrier"):
            outcome["carrier"] = vr["carrier"]
        if vr.get("line_type"):
            outcome["line_type"] = vr["line_type"]
        if vr.get("error"):
            outcome["errors"].append(vr["error"])
        vr_classified = classify_cnam(vr.get("cnam"), region_hint=region_hint)
        if vr_classified["kind"] == KIND_NAME:
            outcome.update(
                cnam_name=vr_classified["name"],
                cnam_kind=KIND_NAME,
                cnam_source="veriroute",
            )
        elif vr_classified["kind"] == KIND_CITY_STATE and not outcome["cnam_city"]:
            outcome.update(
                cnam_kind=KIND_CITY_STATE,
                cnam_city=vr_classified["city"],
                cnam_state=vr_classified["state"],
                cnam_source="veriroute",
            )
    return outcome
