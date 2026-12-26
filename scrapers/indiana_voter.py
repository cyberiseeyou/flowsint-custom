#!/usr/bin/env python3
"""Indiana voter-registration lookup (IndianaVoters portal).

Free official self-service at https://indianavoters.in.gov/ —
"Check Your Registration Record". Access model (verified live
2026-12-15 by loading the portal form in Mat's Chrome; no record
was submitted during that check):

* The lookup is an exact-match identity gate, not a name search.
  All four fields are required: first name, last name (no suffix
  such as Sr/Jr), full date of birth (``mm/dd/yyyy``), and county
  of current registration (one of Indiana's 92 counties). The
  portal warns: "Please enter your information exactly as it
  appears on your voter registration record."
* There is no surname browsing and no partial-identifier mode.
  A full DOB already known to the investigator is therefore a
  hard prerequisite: this module never guesses, derives, or
  brute-forces a birth date or a county, and it submits exactly
  one county per lookup.
* No account, registration, API key, or fee is involved. If the
  portal presents a CAPTCHA/challenge, the lookup ends
  ``blocked`` — challenges are never solved or bypassed here;
  only Mat's own browser session is used (real Chrome via CDP,
  ``chrome_cdp.ChromeSession``, tab closed, Chrome left open).

The date of birth is used only as the portal form value. It is
never logged, never returned, and is redacted from any captured
page text before hashing, so evidence hashes cannot leak it.

Parsing is deterministic: label/value pairs are read from table
rows (``<th>`` or ``<td>`` label cells) and from ``Label: value``
lines in the result text, then mapped through a fixed label
table. Unknown labels are kept verbatim under ``extra_fields``
so a portal redesign degrades to partial data, not invention.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PORTAL_URL = "https://indianavoters.in.gov/"
SOURCE = "indiana_voter_registration"

# Indiana's 92 counties, as listed in the portal's county select
# (verified live 2026-12-15: 93 options including "-- SELECT --").
INDIANA_COUNTIES: Tuple[str, ...] = (
    "Adams", "Allen", "Bartholomew", "Benton", "Blackford",
    "Boone", "Brown", "Carroll", "Cass", "Clark", "Clay",
    "Clinton", "Crawford", "Daviess", "Dearborn", "Decatur",
    "DeKalb", "Delaware", "Dubois", "Elkhart", "Fayette",
    "Floyd", "Fountain", "Franklin", "Fulton", "Gibson",
    "Grant", "Greene", "Hamilton", "Hancock", "Harrison",
    "Hendricks", "Henry", "Howard", "Huntington", "Jackson",
    "Jasper", "Jay", "Jefferson", "Jennings", "Johnson",
    "Knox", "Kosciusko", "LaGrange", "Lake", "LaPorte",
    "Lawrence", "Madison", "Marion", "Marshall", "Martin",
    "Miami", "Monroe", "Montgomery", "Morgan", "Newton",
    "Noble", "Ohio", "Orange", "Owen", "Parke", "Perry",
    "Pike", "Porter", "Posey", "Pulaski", "Putnam",
    "Randolph", "Ripley", "Rush", "Scott", "Shelby",
    "Spencer", "St. Joseph", "Starke", "Steuben", "Sullivan",
    "Switzerland", "Tippecanoe", "Tipton", "Union",
    "Vanderburgh", "Vermillion", "Vigo", "Wabash", "Warren",
    "Warrick", "Washington", "Wayne", "Wells", "White",
    "Whitley",
)

_COUNTY_BY_KEY: Dict[str, str] = {
    re.sub(r"[^a-z]", "", c.lower()): c for c in INDIANA_COUNTIES
}
# Portal select labels are upper-case ("ST. JOSEPH", "LAPORTE");
# common written variants fold onto the same keys.
_COUNTY_BY_KEY["saintjoseph"] = "St. Joseph"
_COUNTY_BY_KEY["stjoseph"] = "St. Joseph"

# Deterministic portal-label -> record-field mapping. Keys are
# normalized labels (lowercase, punctuation stripped).
_LABEL_FIELDS: Dict[str, str] = {
    "voter name": "voter_name",
    "name": "voter_name",
    "registrant name": "voter_name",
    "registration status": "registration_status",
    "status": "registration_status",
    "voter status": "registration_status",
    "voting status": "registration_status",
    "congressional": "congressional_district",
    "state senate": "state_senate_district",
    "state house": "state_house_district",
    "registration date": "registration_date",
    "date registered": "registration_date",
    "registered date": "registration_date",
    "county": "county",
    "county of registration": "county",
    "county of current registration": "county",
    "precinct": "precinct",
    "precinct name": "precinct",
    "township": "township",
    "ward": "ward",
    "congressional district": "congressional_district",
    "us congressional district": "congressional_district",
    "state senate district": "state_senate_district",
    "state house district": "state_house_district",
    "state representative district": "state_house_district",
    "residence address": "residence_address",
    "residential address": "residence_address",
    "registration address": "residence_address",
    "address": "residence_address",
    "mailing address": "mailing_address",
    "polling place": "polling_place",
    "polling location": "polling_place",
    "voting location": "polling_place",
}

_NOT_FOUND_MARKERS: Tuple[str, ...] = (
    "no record found",
    "no voter record",
    "record not found",
    "not found",
    "unable to locate",
    "could not be found",
    "could not find voter registration",
    "does not match",
    "no matching",
    "not registered",
)
_BLOCKED_MARKERS: Tuple[str, ...] = (
    "captcha",
    "are you a robot",
    "verify you are human",
    "access denied",
    "too many requests",
    "temporarily unavailable",
)

_DOB_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")


class IndianaVoterError(Exception):
    """The voter lookup could not be completed (named cause)."""

    def __init__(self, cause: str, detail: str = "") -> None:
        """Store a machine-readable cause plus a safe detail.

        Args:
            cause: Short cause slug, e.g. ``"blocked"``.
            detail: Human detail; must never contain the DOB.
        """
        super().__init__(detail or cause)
        self.cause = cause
        self.detail = detail or cause


def normalize_county(value: Any) -> Optional[str]:
    """Normalize a county name to Indiana's canonical spelling.

    Args:
        value: County text, e.g. ``"VIGO"``, ``"Vigo County"``,
            ``"St Joseph"``.

    Returns:
        Canonical county name, or ``None`` when the value is not
        one of Indiana's 92 counties (never guessed).
    """
    text = str(value or "").strip().lower()
    text = re.sub(r"\bcounty\b", "", text)
    key = re.sub(r"[^a-z]", "", text)
    return _COUNTY_BY_KEY.get(key)


def parse_dob(value: Any) -> Optional[date]:
    """Parse a full date of birth; partial dates return ``None``.

    Accepts ``YYYY-MM-DD`` and ``MM/DD/YYYY`` only. A birth year
    or month/year is deliberately insufficient for the portal
    gate and is rejected rather than completed by guessing.

    Args:
        value: Raw birth-date value from the graph/seed.

    Returns:
        The parsed date, or ``None`` when not a full, plausible
        date of birth (future dates and ages over 130 rejected).
    """
    text = str(value or "").strip()
    parsed: Optional[date] = None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            parsed = datetime.strptime(text, fmt).date()
            break
        except ValueError:
            continue
    if parsed is None:
        return None
    today = datetime.now(timezone.utc).date()
    if parsed > today or (today - parsed).days > 130 * 366:
        return None
    return parsed


def redact_dob(text: str, dob: Optional[date] = None) -> str:
    """Remove birth-date strings from captured portal text.

    Args:
        text: Page text that may echo the submitted DOB.
        dob: The submitted date, redacted in every common format;
            any other ``MM/DD/YYYY`` string is redacted too,
            except values the caller has already extracted as
            registration dates (those never pass through here).

    Returns:
        Text with date-of-birth-shaped strings replaced.
    """
    out = text or ""
    if dob is not None:
        for fmt in ("%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d"):
            out = out.replace(dob.strftime(fmt), "[redacted-dob]")
            out = out.replace(
                dob.strftime(fmt).lstrip("0"), "[redacted-dob]"
            )
    return _DOB_RE.sub("[redacted-date]", out)


def _normalize_label(label: str) -> str:
    """Normalize a portal label for the fixed label table."""
    text = re.sub(r"[^a-z0-9 ]+", " ", (label or "").lower())
    return " ".join(text.split())


def _clean_value(value: str) -> str:
    """Collapse whitespace in an extracted field value."""
    return " ".join(str(value or "").split()).strip(" :")


def parse_result_text(text: str) -> Dict[str, Any]:
    """Parse an IndianaVoters result page into a record dict.

    Deterministic label/value extraction: ``Label: value`` lines
    (and tab-separated label/value lines, as table rows render
    in ``innerText``) mapped through :data:`_LABEL_FIELDS`.
    Unmapped labels are preserved under ``extra_fields``.
    Date-of-birth labels are dropped, never stored.

    Args:
        text: Result-page ``innerText`` (DOB already redacted
            by the caller when a DOB was submitted).

    Returns:
        ``{"found": bool, "blocked": bool, "record": {...},
        "extra_fields": {...}}``. ``found`` requires at least a
        registration status or a residence address and no
        not-found marker.
    """
    body = text or ""
    lowered = body.lower()
    blocked = any(marker in lowered for marker in _BLOCKED_MARKERS)
    record: Dict[str, Any] = {}
    extra: Dict[str, str] = {}
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        label = ""
        value = ""
        if "\t" in line:
            parts = [p.strip() for p in line.split("\t") if p.strip()]
            if len(parts) >= 2:
                label, value = parts[0], " ".join(parts[1:])
        if not label and ":" in line:
            label, _, value = line.partition(":")
            label, value = label.strip(), value.strip()
        if not label or not value or len(label) > 60:
            continue
        key = _normalize_label(label)
        if "birth" in key or key in ("dob", "date of birth"):
            continue  # DOB is an input, never stored output.
        field_name = _LABEL_FIELDS.get(key)
        cleaned = _clean_value(value)
        if not cleaned:
            continue
        if field_name:
            record.setdefault(field_name, cleaned)
        elif key and len(cleaned) <= 300:
            extra.setdefault(key, cleaned)
    # MyHome record page header lines (live-verified 2026-12-26):
    #   "Welcome SCOTT C CLAMPITT!"
    #   "You are registered to vote in VIGO County at <address>."
    welcome = re.search(r"(?im)^\s*Welcome\s+(.+?)!\s*$", body)
    if welcome:
        record.setdefault(
            "voter_name", _clean_value(welcome.group(1))
        )
    registered = re.search(
        r"(?im)registered to vote in\s+([A-Za-z. ]+?)\s+County\s+at\s+(.+?)\.?\s*$",
        body,
    )
    if registered:
        record.setdefault("county", _clean_value(registered.group(1)))
        record.setdefault(
            "residence_address", _clean_value(registered.group(2))
        )
    not_found = any(marker in lowered for marker in _NOT_FOUND_MARKERS)
    found = bool(
        not blocked
        and not not_found
        and (
            record.get("registration_status")
            or record.get("residence_address")
        )
    )
    if record.get("registration_date"):
        record["registration_date"] = _normalize_date(
            record["registration_date"]
        ) or record["registration_date"]
    if record.get("county"):
        record["county"] = (
            normalize_county(record["county"]) or record["county"]
        )
    return {
        "found": found,
        "blocked": blocked,
        "not_found": not_found and not found,
        "record": record,
        "extra_fields": extra,
    }


def _normalize_date(value: str) -> Optional[str]:
    """Normalize a portal date to ISO ``YYYY-MM-DD`` when parsed."""
    text = str(value or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    match = re.search(r"\d{1,2}/\d{1,2}/\d{4}", text)
    if match:
        try:
            return datetime.strptime(
                match.group(0), "%m/%d/%Y"
            ).date().isoformat()
        except ValueError:
            return None
    return None


def split_address(address: str) -> Dict[str, str]:
    """Split a one-line US address into street/city/state/ZIP.

    Args:
        address: e.g. ``"123 Main St, Terre Haute, IN 47801"``
            (ZIP+4 accepted, reduced to ZIP5).

    Returns:
        Dict with ``street``, ``city``, ``state``, ``zip`` keys;
        unparseable parts are empty strings, never invented.
    """
    text = " ".join(str(address or "").split()).strip(" ,")
    out = {"street": "", "city": "", "state": "", "zip": ""}
    if not text:
        return out
    zip_match = re.search(r"\b(\d{5})(?:-\d{4})?\b\s*$", text)
    if zip_match:
        out["zip"] = zip_match.group(1)
        text = text[: zip_match.start()].strip(" ,")
    state_match = re.search(r"\b([A-Z]{2})\b\s*$", text)
    if state_match:
        out["state"] = state_match.group(1)
        text = text[: state_match.start()].strip(" ,")
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) >= 2:
        out["city"] = parts[-1]
        out["street"] = ", ".join(parts[:-1])
    elif parts:
        out["street"] = parts[0]
    return out


def evidence_sha256(record: Dict[str, Any]) -> str:
    """SHA-256 of the canonical extracted record (evidence id).

    Args:
        record: Extracted voter record dict (no DOB, by
            construction of the parser).

    Returns:
        Hex digest of the sorted-key JSON encoding.
    """
    canonical = json.dumps(
        record, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_record(
    record: Dict[str, Any],
    first_name: str,
    last_name: str,
    county: str,
) -> Dict[str, Any]:
    """Fail-closed identity check on a returned voter record.

    The portal already authenticated exact first name + last
    name + full DOB + county before showing anything; this is
    the second, independent guard: a record that names a
    different person or a different county than submitted is
    rejected, and a record with no name is accepted only on
    the strength of the DOB gate, stated explicitly.

    Args:
        record: Parsed record from :func:`parse_result_text`.
        first_name: Submitted first name.
        last_name: Submitted last name.
        county: Submitted canonical county.

    Returns:
        ``{"verified": bool, "reasons": [...], "rejects": [...]}``.
    """
    reasons: List[str] = [
        "portal exact-match gate passed (first name + last name "
        "+ full DOB + county of registration)"
    ]
    rejects: List[str] = []
    voter_name = str(record.get("voter_name") or "").strip()
    if voter_name:
        tokens = [
            t for t in re.split(r"[^A-Za-z]+", voter_name) if t
        ]
        lowered = [t.lower() for t in tokens]
        if first_name.lower() not in lowered:
            rejects.append(
                "record name does not contain submitted first name"
            )
        if last_name.lower() not in lowered:
            rejects.append(
                "record name does not contain submitted last name"
            )
        if not rejects:
            reasons.append("record name agrees with submitted name")
    else:
        reasons.append(
            "record carries no name field; identity rests on the "
            "portal DOB gate alone"
        )
    record_county = normalize_county(record.get("county"))
    if record_county and record_county != county:
        rejects.append(
            f"record county {record_county} != submitted {county}"
        )
    elif record_county:
        reasons.append("record county agrees with submitted county")
    return {
        "verified": not rejects,
        "reasons": reasons,
        "rejects": rejects,
    }


def _lookup_in_page(
    page: Any, first_name: str, last_name: str, dob: date, county: str
) -> str:
    """Drive the portal form in an open tab; return result text.

    Form contract verified live 2026-12-15: the homepage
    "Check Your Registration Record" button opens a modal with
    ``#txtfirstName``, ``#txtlastName``, ``#txtDateOfBirth``
    (``mm/dd/yyyy``), ``#ddlCounty`` (county-name option labels)
    and ``#btnSubmitInfor``.

    Args:
        page: Playwright page in Mat's Chrome (CDP session).
        first_name: Exact registered first name.
        last_name: Exact registered last name, no suffix.
        dob: Full date of birth (form value only).
        county: Canonical Indiana county name.

    Returns:
        Result-page ``innerText`` with the DOB redacted.

    Raises:
        IndianaVoterError: ``portal_form_changed`` when the
            expected form controls are absent.
    """
    page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    try:
        page.get_by_role(
            "button", name="Check Your Registration Record"
        ).first.click(timeout=10000)
    except Exception as exc:  # noqa: BLE001 - named cause below
        raise IndianaVoterError(
            "portal_form_changed",
            f"registration-record button not found: {exc}",
        ) from exc
    page.wait_for_timeout(1500)
    try:
        page.fill("#txtfirstName", first_name, timeout=10000)
        page.fill("#txtlastName", last_name, timeout=10000)
        page.fill(
            "#txtDateOfBirth", dob.strftime("%m/%d/%Y"), timeout=10000
        )
        page.select_option(
            "#ddlCounty", label=county.upper(), timeout=10000
        )
    except Exception as exc:  # noqa: BLE001 - named cause below
        raise IndianaVoterError(
            "portal_form_changed",
            f"registration form controls not fillable: {exc}",
        ) from exc
    page.click("#btnSubmitInfor", timeout=10000)
    # Live flow (verified 2026-12-26): submit opens a Search
    # Results grid modal (#modal_SearchResultGrid). A matched
    # record shows one grid row + Continue; no match shows
    # "We could not find voter registration...". Homepage text
    # already contains "registration status", so waiting on
    # page-text markers returns instantly with homepage text
    # and a false not_found -- wait on the modal instead.
    try:
        page.wait_for_function(
            """() => {
              const m = document.querySelector(
                '#modal_SearchResultGrid');
              if (!m || getComputedStyle(m).display === 'none') {
                return false;
              }
              const t = (m.innerText || '').toLowerCase();
              return t.includes('could not find voter registration')
                || !!m.querySelector('table tbody tr')
                || t.includes('captcha');
            }""",
            timeout=30000,
        )
    except Exception:  # noqa: BLE001 - parse whatever rendered
        page.wait_for_timeout(3000)
    modal_text = ""
    try:
        modal_text = page.evaluate(
            "() => { const m = document.querySelector("
            "'#modal_SearchResultGrid');"
            " return m ? (m.innerText || '') : ''; }"
        )
    except Exception:  # noqa: BLE001
        modal_text = ""
    if "could not find voter registration" in modal_text.lower():
        text = page.evaluate(
            "() => (document.body && document.body.innerText) || ''"
        )
        return redact_dob(str(text or ""), dob)
    # Matched: Continue -> optional-2FA welcome -> Proceed ->
    # /MyHome/Index record page.
    try:
        page.click("#btnVoterInformationContinue", timeout=10000)
        page.wait_for_timeout(3000)
        try:
            page.get_by_text(
                "Click Here To Proceed To Your Portal"
            ).first.click(timeout=10000)
        except Exception:  # noqa: BLE001 - maybe already on record
            pass
        page.wait_for_function(
            """() => {
              const t = (document.body && document.body.innerText)
                || '';
              return t.includes('You are registered to vote in')
                || t.toLowerCase().includes('voting status');
            }""",
            timeout=30000,
        )
    except Exception:  # noqa: BLE001 - parse whatever rendered
        page.wait_for_timeout(3000)
    text = page.evaluate(
        "() => (document.body && document.body.innerText) || ''"
    )
    result = redact_dob(str(text or ""), dob)
    # End the portal session so the shared Chrome profile does
    # not stay logged in as this voter for the next lookup.
    try:
        page.get_by_text("End Session").first.click(timeout=5000)
        page.wait_for_timeout(2000)
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass
    return result


def lookup_voter(
    first_name: str,
    last_name: str,
    dob_value: Any,
    county_value: Any,
) -> Dict[str, Any]:
    """Look up one Indiana voter registration record.

    Seed-gated by design: every identifier must already be
    known. Missing/partial DOB or a non-Indiana/unknown county
    ends the lookup before any portal submission.

    Args:
        first_name: Exact registered first name.
        last_name: Exact registered last name (no suffix).
        dob_value: Full date of birth (``YYYY-MM-DD`` or
            ``MM/DD/YYYY``); never logged or returned.
        county_value: County of current registration.

    Returns:
        ``{"status": "found"|"not_found"|"blocked",
        "record": {...}, "extra_fields": {...},
        "verification": {...}, "evidence_sha256": str,
        "source": SOURCE, "source_url": PORTAL_URL,
        "collected_at": ISO timestamp}``.

    Raises:
        IndianaVoterError: Named cause — ``missing_name``,
            ``missing_full_dob``, ``missing_county``,
            ``portal_form_changed``, or ``host_failure``.
    """
    first = " ".join(str(first_name or "").split()).strip()
    last = " ".join(str(last_name or "").split()).strip()
    # Portal instruction: no suffix (Sr/Jr/...) in last name.
    last = re.sub(
        r"[\s,]+(jr|sr|ii|iii|iv|v)\.?$", "", last, flags=re.I
    ).strip()
    if not first or not last:
        raise IndianaVoterError(
            "missing_name", "first and last name are required"
        )
    dob = parse_dob(dob_value)
    if dob is None:
        raise IndianaVoterError(
            "missing_full_dob",
            "a full date of birth already in the graph is "
            "required; the portal has no partial-DOB mode and "
            "birth dates are never guessed",
        )
    county = normalize_county(county_value)
    if county is None:
        raise IndianaVoterError(
            "missing_county",
            "county of current registration (one of Indiana's "
            "92 counties) is required and is never guessed or "
            "searched across counties",
        )
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        raise IndianaVoterError(
            "host_failure", f"chrome_cdp unavailable: {exc}"
        ) from exc
    collected_at = datetime.now(timezone.utc).isoformat()
    try:
        with ChromeSession() as browser:
            page = browser.contexts[0].new_page()
            try:
                text = _lookup_in_page(page, first, last, dob, county)
            finally:
                page.close()  # tab only; never close Chrome
    except IndianaVoterError:
        raise
    except Exception as exc:  # noqa: BLE001 - structured failure
        raise IndianaVoterError(
            "host_failure", f"{type(exc).__name__}: {exc}"
        ) from exc
    parsed = parse_result_text(text)
    record = dict(parsed["record"])
    record.setdefault("county", county)
    if parsed["blocked"]:
        status = "blocked"
    elif parsed["found"]:
        status = "found"
    else:
        status = "not_found"
    verification = (
        verify_record(record, first, last, county)
        if status == "found"
        else {"verified": False, "reasons": [], "rejects": []}
    )
    if status == "found" and not verification["verified"]:
        status = "rejected"
    logger.info(
        "indiana voter lookup %s %s (%s county): %s",
        first, last, county, status,
    )
    return {
        "status": status,
        "record": record if status == "found" else {},
        "extra_fields": parsed["extra_fields"]
        if status == "found"
        else {},
        "verification": verification,
        "evidence_sha256": evidence_sha256(record)
        if status == "found"
        else "",
        "searched": {
            "first_name": first,
            "last_name": last,
            "county": county,
        },
        "source": SOURCE,
        "source_url": PORTAL_URL,
        "collected_at": collected_at,
    }
