#!/usr/bin/env python
# %%
"""
TPS Scrapling Tool
==================

A reusable TruePeopleSearch lookup utility built around Scrapling's
StealthyFetcher.

Default browser behavior:
    * visible/headful browser
    * installed Google Chrome
    * persistent browser profile
    * semantic page-readiness checks rather than waiting for network-idle

The tool supports:
    * interactive person searches with no command-line arguments
    * interactive candidate selection
    * explicit --pick selection
    * automatic best-candidate scoring with --auto-best
    * hidden/duplicate result-card filtering
    * structured JSON extraction from final HTML + JSON-LD
    * phone/address/relative/associate metadata enrichment
    * extraction completeness validation
    * address lookups (residents + property + tax + neighbors + FAQ, via /resultaddress? or /find/address/)
    * reverse phone lookups (owner + associated people, via /resultphone?phoneno=)
    * reverse email lookups (people associated with an email, via /resultemail?email=)
    * reusable Python APIs for larger applications

CAPTCHA / challenge behavior:
The tool does not solve CAPTCHAs or automate challenge bypass. In the default
visible-browser mode it can keep Chrome open while the user completes a
challenge manually, then continue when the real page becomes ready.

Use this software only where you are authorized to do so and in compliance with
applicable law and the source site's terms and permissible-use restrictions.
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote_plus, urljoin

import person_verification as pv


class PageFetchError(RuntimeError):
    """A page fetch failed on every available transport.

    Raised when the CDP fetch (if attempted) and the standalone
    StealthyFetcher fallback both fail, preserving both causes so
    callers can record a clean incomplete/search_error result
    instead of crashing or mistaking the failure for a no-match.
    """

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


@dataclass
class Candidate:
    """A person summary card extracted from TPS search results or resident lists.

    Attributes:
        name: Full display name of the candidate.
        age: Reported age of the candidate, or None if omitted.
        current_city: Reported current city of residence.
        current_state: Reported current two-letter state abbreviation.
        prior_locations: List of prior cities and states where the candidate lived.
        relatives_preview: Names of possible relatives previewed on the search card.
        detail_url: Absolute URL to the candidate's detailed profile page.
        searched_surname: Surname whose search produced this card
            (Track J variant pooling; the primary surname unless
            an alternate-surname search found the record).
        variant_source: Provenance of that surname ("primary" or
            the variant's source, e.g. "investigator_seed").
        also_found_via: Other surnames whose searches also
            surfaced this record (pooled duplicates).
    """

    name: str
    age: int | None
    current_city: str | None
    current_state: str | None
    prior_locations: list[str] = field(default_factory=list)
    relatives_preview: list[str] = field(default_factory=list)
    detail_url: str = ""
    searched_surname: str = ""
    variant_source: str = ""
    also_found_via: list[str] = field(default_factory=list)


@dataclass
class RawResult:
    """Low-level result contract for page fetch operations.

    Attributes:
        tool_name: Identifier of the tool performing the fetch.
        subject_name: The subject name, address, phone, or email searched.
        text: Extracted raw text content of the page.
        url: Final URL fetched after any redirects.
        http_status: HTTP status code of the response.
        ok: True if the fetch and basic validation succeeded, False otherwise.
        error: Error description if the fetch failed.
        structured: Parsed structured document from the page, if available.
    """

    tool_name: str
    subject_name: str
    text: str
    url: str | None = None
    http_status: int | None = None
    ok: bool = True
    error: str | None = None
    structured: dict | None = None


@dataclass
class SearchOutcome:
    """Result contract for initial candidate search queries.

    Attributes:
        tool_name: Identifier of the tool.
        query_name: The person name query string.
        query_location: Location filter provided with the query.
        search_url: Full URL navigated to for the search.
        http_status: HTTP response status code.
        candidates: List of parsed candidate records.
    """

    tool_name: str
    query_name: str
    query_location: str | None
    search_url: str | None = None
    http_status: int | None = None
    candidates: list[Candidate] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Convert the search outcome into a JSON-serializable dictionary.

        Returns:
            Dictionary representation of the search outcome and candidates.
        """
        return asdict(self)


@dataclass
class CandidateScore:
    """Auditable score record assigning a relevance score to a candidate.

    Attributes:
        index: 1-based display index of the candidate.
        score: Calculated relevance score based on name, location, and age matching heuristics.
        reasons: Audit explanations for the score adjustments.
        candidate: The scored candidate instance.
    """

    index: int
    score: int
    reasons: list[str]
    candidate: Candidate

    def to_dict(self) -> dict:
        """Convert the candidate score into a JSON-serializable dictionary.

        Returns:
            Dictionary representation of the score and associated candidate.
        """
        return asdict(self)


@dataclass
class LookupOutcome:
    """Comprehensive result contract for person search and detail resolution.

    Attributes:
        tool_name: Identifier of the tool.
        query_name: The person name searched.
        query_location: The location filter searched.
        search_url: The results page URL.
        search_http_status: HTTP status code for the search results page.
        candidates: List of candidate records found.
        candidate_scores: Computed scores for candidates.
        match_status: Status code (e.g., 'selected', 'selection_required',
            'no_candidates', 'no_match', 'cancelled', 'list_only', 'detail_error', 'search_error').
        match_found: True if a candidate was successfully matched and detail was fetched.
        selection_method: Method used to select the candidate ('auto_best',
            'explicit_pick', 'interactive', 'none').
        selected_index: 1-based index of the chosen candidate.
        selected_candidate: The chosen candidate instance.
        person: Structured person profile dictionary.
        structured_document: Full structured document including source metadata,
            person data, and validation.
        validation: Completeness validation audit with field counts and warnings.
        detail_http_status: HTTP status code for the detail page.
        detail_url: URL of the fetched detail page.
        error: Error message if the lookup failed.
        verification: Person-verification audit block ({verified,
            ambiguous, chosen_verdict, candidate_verdicts}) from
            person_verification, or None when not computed.
    """

    tool_name: str
    query_name: str
    query_location: str | None
    search_url: str | None = None
    search_http_status: int | None = None
    candidates: list[Candidate] = field(default_factory=list)
    candidate_scores: list[CandidateScore] = field(default_factory=list)

    match_status: str = "selection_required"
    match_found: bool = False

    selection_method: str | None = None
    selected_index: int | None = None
    selected_candidate: Candidate | None = None

    person: dict | None = None
    structured_document: dict | None = None
    validation: dict | None = None

    detail_http_status: int | None = None
    detail_url: str | None = None
    error: str | None = None
    verification: dict | None = None
    direct_fetch: bool = False
    direct_url: str | None = None
    searched_names: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Convert the lookup outcome into a JSON-serializable dictionary.

        Returns:
            Dictionary representation of the lookup outcome and nested documents.
        """
        return asdict(self)


@dataclass
class AddressOutcome:
    """Stable result contract for address lookups.

    Attributes:
        tool_name: Identifier of the tool.
        query_address: Original address query string or slug.
        address_slug: Normalized TPS address slug.
        address_url: Full TPS URL for the address page.
        http_status: HTTP status code of the address page response.
        ok: True if the address page was fetched and parsed successfully.
        error: Error message if the lookup failed.
        structured_document: Complete parsed address document with metadata and sections.
        residents: List of current and prior residents parsed from the address page.
        property: Property characteristics including metrics, details, and features.
        validation: Completeness validation report and warnings.
    """

    tool_name: str
    query_address: str
    address_slug: str | None = None
    address_url: str | None = None
    http_status: int | None = None
    ok: bool = True
    error: str | None = None

    structured_document: dict | None = None
    residents: list[dict] = field(default_factory=list)
    property: dict = field(default_factory=dict)
    validation: dict | None = None

    def to_dict(self) -> dict:
        """Convert the address outcome into a JSON-serializable dictionary.

        Returns:
            Dictionary representation of the address outcome and nested sections.
        """
        return asdict(self)


@dataclass
class PhoneOutcome:
    """Stable result contract for reverse-phone lookups.

    Mirrors :class:`LookupOutcome`: ``candidates`` holds every person
    TPS associates with the number (owner first), and when a candidate
    is selected ``person``/``structured_document`` hold its detail.

    Attributes:
        tool_name: Identifier of the tool.
        query_phone: Normalized phone number queried.
        search_url: URL of the phone results page.
        search_http_status: HTTP status code of the search page.
        candidates: People associated with the phone number.
        match_status: Resolution status of the lookup.
        match_found: True if a candidate detail record was retrieved.
        selection_method: Selection method ('auto_best_first', etc.).
        selected_index: Index of the selected candidate.
        selected_candidate: The selected candidate instance.
        person: Extracted person profile dictionary.
        structured_document: Complete structured document.
        validation: Completeness audit report.
        detail_http_status: HTTP status code of the detail page.
        detail_url: Detail page URL.
        error: Error message if the lookup failed.
    """

    tool_name: str
    query_phone: str
    search_url: str | None = None
    search_http_status: int | None = None
    candidates: list[Candidate] = field(default_factory=list)

    match_status: str = "selection_required"
    match_found: bool = False

    selection_method: str | None = None
    selected_index: int | None = None
    selected_candidate: Candidate | None = None

    person: dict | None = None
    structured_document: dict | None = None
    validation: dict | None = None

    detail_http_status: int | None = None
    detail_url: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        """Convert the phone outcome into a JSON-serializable dictionary.

        Returns:
            Dictionary representation of the phone outcome and nested records.
        """
        return asdict(self)


@dataclass
class EmailOutcome:
    """Stable result contract for reverse-email lookups.

    Mirrors :class:`LookupOutcome`: ``candidates`` holds every person
    TPS associates with the email address, and when a candidate is
    selected ``person``/``structured_document`` hold its detail.

    Attributes:
        tool_name: Identifier of the tool.
        query_email: The email address queried.
        search_url: URL of the email results page.
        search_http_status: HTTP status code of the search page.
        candidates: People associated with the email address.
        match_status: Resolution status of the lookup.
        match_found: True if a candidate detail record was retrieved.
        selection_method: Selection method ('auto_best_first', etc.).
        selected_index: Index of the selected candidate.
        selected_candidate: The selected candidate instance.
        person: Extracted person profile dictionary.
        structured_document: Complete structured document.
        validation: Completeness audit report.
        detail_http_status: HTTP status code of the detail page.
        detail_url: Detail page URL.
        error: Error message if the lookup failed.
    """

    tool_name: str
    query_email: str
    search_url: str | None = None
    search_http_status: int | None = None
    candidates: list[Candidate] = field(default_factory=list)

    match_status: str = "selection_required"
    match_found: bool = False

    selection_method: str | None = None
    selected_index: int | None = None
    selected_candidate: Candidate | None = None

    person: dict | None = None
    structured_document: dict | None = None
    validation: dict | None = None

    detail_http_status: int | None = None
    detail_url: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        """Convert the email outcome into a JSON-serializable dictionary.

        Returns:
            Dictionary representation of the email outcome and nested records.
        """
        return asdict(self)


# ---------------------------------------------------------------------------
# Constants / regex
# ---------------------------------------------------------------------------

BASE_URL = "https://www.truepeoplesearch.com"

_DETAIL_RE = re.compile(r"/find/person/[A-Za-z0-9]+")
_ADDRESS_DETAIL_RE = re.compile(r"/find/address/[A-Za-z0-9_\-]+")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_CITY_STATE_RE = re.compile(r"^(.+),\s*([A-Z]{2})$")
_CITY_STATE_ZIP_RE = re.compile(r"^(.+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)$")
_AGE_RE = re.compile(r"^Age\s+(\d{1,3})(?:,\s*Born\s+(.+))?$", re.IGNORECASE)
_PERIOD_RE = re.compile(r"^\(([^)]+)\)$")

# Address page slug: 1911-spang-ave_terre-haute-in-47805
# Format is: <street-slug>_<city-slug>-<state>-<zip>
# We parse from the right so multi-token streets/cities work.
_ADDRESS_ZIP_RE = re.compile(r"^\d{5}(?:-\d{4})?$")

_CHALLENGE_MARKERS = (
    "captcha-delivery",
    "geo.captcha-delivery",
    "internalcaptcha",
    "you have been blocked",
    "enable javascript and cookies to continue",
    "please enable js and disable any ad blocker",
    "verify you are human",
    "unusual traffic from your",
    # TPS's own rate-limit interstitial (/more/check, "One moment"):
    # an interactive "tap the shapes" check shown when the browser or
    # network sends more requests than usual. Its DOM carries none of
    # the generic markers above, so match its own text.
    "/more/check",
    "one quick check",
    "tap the four shapes",
)

_AD_HOSTS = (
    "doubleclick.net",
    "googlesyndication.com",
    "google-analytics.com",
    "googletagmanager.com",
    "adservice.google",
    "amazon-adsystem.com",
    "criteo.",
    "taboola.",
    "outbrain.",
    "pubmatic.",
    "rubiconproject.",
    "adsafeprotected.",
    "scorecardresearch.",
    "googletagservices.com",
    "googleadservices.com",
    "adsystem.com",
    "adnxs.com",
    "bidswitch.net",
    "casalemedia.com",
    "contextweb.com",
    "demdex.net",
    "everesttech.net",
    "krxd.net",
    "mathtag.com",
    "moatads.com",
    "openx.net",
    "quantserve.com",
    "sharethrough.com",
    "smartadserver.com",
    "sovrn.com",
    "spotxchange.com",
    "teads.tv",
    "tremorhub.com",
    "yieldmo.com",
    "zemanta.com",
    "ezojs.com",
    "ezoic",
    "clym-widget",
)

_CARD_LABELS = {
    "age",
    "lives in",
    "used to live in",
    "related to",
    "view details",
    "view all details",
    "view all details free",
}

_DETAIL_SECTION_HEADINGS = {
    "Also Seen As",
    "Current Address",
    "Phone Numbers",
    "Email Addresses",
    "Previous Addresses",
    "Possible Relatives",
    "Possible Associates",
    "Background Profile",
    "Frequently Asked Questions",
}


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def clean_lines(text: str) -> list[str]:
    r"""Normalize browser text into non-empty, whitespace-collapsed lines.

    Replaces escaped ``\@`` with ``@`` and collapses consecutive whitespace
    within each line. Empty or whitespace-only lines are discarded.

    Args:
        text: Raw multi-line string extracted from the browser DOM or page.

    Returns:
        List of stripped, non-empty text lines.
    """
    lines: list[str] = []

    for raw in text.replace(r"\@", "@").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        lines.append(line)

    return lines


def unique_keep_order(values: list[str]) -> list[str]:
    """Return unique values preserving first-seen order (case-insensitive).

    Deduplicates strings using casefolded keys while preserving the original
    casing and position of the first occurrence.

    Args:
        values: Sequence of string values to deduplicate.

    Returns:
        Deduplicated list of strings in original order.
    """
    seen: set[str] = set()
    out: list[str] = []

    for value in values:
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)

    return out


def safe_name(value: str) -> str:
    """Convert an arbitrary string into a filesystem-safe identifier.

    Replaces non-alphanumeric characters with underscores and strips leading
    and trailing underscores.

    Args:
        value: Input string (e.g., person name, address, or phone number).

    Returns:
        Filesystem-safe identifier suitable for file and directory names.
    """
    return "".join(c if c.isalnum() else "_" for c in value).strip("_")


def find_exact(lines: list[str], value: str, start: int = 0) -> int | None:
    """Return index of the first case-insensitive exact line match, or None.

    Scans lines starting from the given index and matches against value
    using casefolded comparison.

    Args:
        lines: List of text lines to search within.
        value: Exact line text to search for (case-insensitive).
        start: Zero-based index from which to begin searching. Defaults to 0.

    Returns:
        Index of the first matching line, or None if no match is found.
    """
    wanted = value.casefold()
    for i in range(start, len(lines)):
        if lines[i].casefold() == wanted:
            return i
    return None


def section_between(
    lines: list[str], start_heading: str, end_heading: str, *, search_start: int = 0
) -> list[str]:
    """Return lines between two exact-match headings (exclusive).

    Locates start_heading and end_heading using find_exact and extracts the
    subsequence of lines between them. If end_heading is not found, lines up
    to the end of the list are returned.

    Args:
        lines: List of text lines to extract from.
        start_heading: Starting heading string (case-insensitive exact match).
        end_heading: Ending heading string (case-insensitive exact match).
        search_start: Line index from which to begin looking for start_heading.
            Defaults to 0.

    Returns:
        Subsequence of lines between start_heading and end_heading, or an
        empty list if start_heading is not found.
    """
    start = find_exact(lines, start_heading, search_start)
    if start is None:
        return []

    end = find_exact(lines, end_heading, start + 1)
    if end is None:
        end = len(lines)

    return lines[start + 1 : end]


def remove_leading_description(
    lines: list[str], prefixes: tuple[str, ...]
) -> list[str]:
    """Strip introductory boilerplate description lines matching given prefixes.

    Args:
        lines: Input list of text lines.
        prefixes: Tuple of case-insensitive string prefixes to discard from
            the head of the list.

    Returns:
        New list with matching leading description lines removed.
    """
    out = list(lines)
    while out and any(out[0].casefold().startswith(p.casefold()) for p in prefixes):
        out.pop(0)
    return out


# ---------------------------------------------------------------------------
# Visible results-card parser (also used for address-page residents)
# ---------------------------------------------------------------------------


def _candidate_name_from_card(
    lines: list[str],
    anchor_text: str,
    age_index: int | None,
) -> str:
    """Extract candidate name from card lines, anchor text, and age position.

    Prioritizes anchor text if meaningful, then falls back to searching lines
    immediately preceding the detected age token, avoiding card action labels.

    Args:
        lines: Cleaned lines extracted from the candidate card element.
        anchor_text: Text from the candidate link anchor tag.
        age_index: Line index where candidate's age was detected, or None.

    Returns:
        Resolved candidate name string, or '(unknown)' if unresolvable.
    """
    anchor = re.sub(r"\s+", " ", anchor_text).strip()
    if anchor and anchor.casefold() not in _CARD_LABELS and len(anchor) < 120:
        if not anchor.lower().startswith("view "):
            return anchor

    if age_index is not None and age_index > 0:
        for i in range(age_index - 1, -1, -1):
            value = lines[i].strip()
            if not value or value.casefold() in _CARD_LABELS:
                continue
            if value.isdigit():
                continue
            return value

    return anchor or "(unknown)"


def _collect_after_label(
    lines: list[str],
    label: str,
    stop_labels: set[str],
) -> list[str]:
    """Collect lines following a specific card section label up to a stop label.

    Args:
        lines: List of text lines from the candidate card.
        label: Section label string to locate (e.g., 'Lives in', 'Related to').
        stop_labels: Set of lowercase label strings indicating section boundary.

    Returns:
        List of text lines belonging to the requested section.
    """
    label_cf = label.casefold()

    for i, value in enumerate(lines):
        if value.casefold() != label_cf:
            continue

        out: list[str] = []
        for item in lines[i + 1 :]:
            if item.casefold() in stop_labels:
                break
            out.append(item)
        return out

    return []


def parse_visible_candidate_card(
    card_text: str,
    *,
    detail_url: str,
    anchor_text: str = "",
) -> Candidate:
    """Parse text from a visible candidate card element into a Candidate instance.

    Extracts name, age, current city and state, prior locations list, and
    relatives preview list from the card layout text.

    Args:
        card_text: Raw inner text of the candidate card DOM element.
        detail_url: Absolute URL pointing to the candidate's detailed profile.
        anchor_text: Text from the primary candidate anchor tag. Defaults to "".

    Returns:
        Populated Candidate data structure.
    """
    lines = clean_lines(card_text)

    age: int | None = None
    age_index: int | None = None

    for i, value in enumerate(lines):
        if value.casefold() == "age" and i + 1 < len(lines) and lines[i + 1].isdigit():
            age = int(lines[i + 1])
            age_index = i
            break

        match = _AGE_RE.match(value)
        if match:
            age = int(match.group(1))
            age_index = i
            break

    name = _candidate_name_from_card(lines, anchor_text, age_index)

    current_city = None
    current_state = None

    lives = _collect_after_label(
        lines,
        "Lives in",
        {"used to live in", "related to", "view details", "view all details free"},
    )
    for value in lives:
        match = _CITY_STATE_RE.match(value)
        if match:
            current_city = match.group(1)
            current_state = match.group(2)
            break

    prior_raw = _collect_after_label(
        lines,
        "Used to live in",
        {"related to", "view details", "view all details free"},
    )
    prior_locations: list[str] = []
    for item in prior_raw:
        prior_locations.extend(p.strip() for p in item.split(",") if p.strip())

    relatives_raw = _collect_after_label(
        lines,
        "Related to",
        {"view details", "view all details", "view all details free"},
    )
    relatives: list[str] = []
    for item in relatives_raw:
        relatives.extend(p.strip() for p in item.split(",") if p.strip())

    return Candidate(
        name=name,
        age=age,
        current_city=current_city,
        current_state=current_state,
        prior_locations=unique_keep_order(prior_locations),
        relatives_preview=unique_keep_order(relatives),
        detail_url=detail_url,
    )


# ---------------------------------------------------------------------------
# Person detail page -> structured JSON (text-based fallback)
# ---------------------------------------------------------------------------


def parse_address_from_lines(lines: list[str]) -> dict | None:
    """Parse a single 'City, ST ZIP' block from a person's detail page lines.

    Extracts street line, city, state, zip code, county, and reported period
    from consecutive lines matching the standard address pattern.

    Args:
        lines: Sequence of text lines from the current address section.

    Returns:
        Dictionary containing 'street', 'city', 'state', 'zip', 'county',
        and 'reported_period', or None if no valid address pattern matches.
    """
    for i, value in enumerate(lines):
        match = _CITY_STATE_ZIP_RE.match(value)
        if not match:
            continue

        street = lines[i - 1] if i > 0 else None
        if street and (
            street.casefold().startswith("this is ")
            or street.casefold().startswith("all previously ")
        ):
            street = None

        county = None
        period = None

        if i + 1 < len(lines) and lines[i + 1].lower().endswith(" county"):
            county = lines[i + 1]

        for candidate in lines[i + 1 : i + 4]:
            m_period = _PERIOD_RE.match(candidate)
            if m_period:
                period = m_period.group(1)
                break

        start_date = None
        end_date = None
        if period:
            if " - " in period:
                start_date, end_date = [p.strip() for p in period.split(" - ", 1)]
            else:
                start_date = period

        return {
            "street": street,
            "city": match.group(1),
            "state": match.group(2),
            "zip": match.group(3),
            "county": county,
            "reported_period": {
                "start": start_date,
                "end": end_date,
                "raw": period,
            },
        }

    return None


def parse_previous_addresses(lines: list[str]) -> list[dict]:
    """Parse previous address records from person detail text lines.

    Iterates through lines locating 'City, ST ZIP' patterns, preceding street
    names, optional county labels, and parenthesized date periods. Deduplicates
    entries by street and location.

    Args:
        lines: Sequence of text lines from the previous addresses section.

    Returns:
        List of structured address dictionaries with street, city, state, zip,
        county, and reported_period fields.
    """
    addresses: list[dict] = []
    seen: set[tuple] = set()

    for i, value in enumerate(lines):
        match = _CITY_STATE_ZIP_RE.match(value)
        if not match:
            continue

        street = lines[i - 1] if i > 0 else None
        if not street:
            continue

        if street.casefold().startswith(("all previously", "this is ")):
            continue

        county = None
        period = None

        if i + 1 < len(lines) and lines[i + 1].lower().endswith(" county"):
            county = lines[i + 1]

        for candidate in lines[i + 1 : i + 4]:
            m_period = _PERIOD_RE.match(candidate)
            if m_period:
                period = m_period.group(1)
                break

        start_date = None
        end_date = None
        if period:
            if " - " in period:
                start_date, end_date = [p.strip() for p in period.split(" - ", 1)]
            else:
                start_date = period

        key = (street.casefold(), value.casefold())
        if key in seen:
            continue
        seen.add(key)

        addresses.append(
            {
                "street": street,
                "city": match.group(1),
                "state": match.group(2),
                "zip": match.group(3),
                "county": county,
                "reported_period": {
                    "start": start_date,
                    "end": end_date,
                    "raw": period,
                },
            }
        )

    return addresses


def parse_phones(lines: list[str]) -> list[dict]:
    """Parse TPS phone rows into structured records.

    Extracts phone number, phone type (wireless, landline, voip), primary
    phone flag, last reported date, and telecom carrier name.

    Args:
        lines: Sequence of text lines from the phone numbers section.

    Returns:
        List of dictionaries with 'number', 'type', 'possible_primary',
        'last_reported', and 'carrier'.
    """
    phones: list[dict] = []
    seen: set[str] = set()

    i = 0
    while i < len(lines):
        phone_match = _PHONE_RE.search(lines[i])
        if not phone_match:
            i += 1
            continue

        number = phone_match.group(0)

        remainder = lines[i][phone_match.end() :].strip()
        remainder = re.sub(r"^[\s\-–—]+", "", remainder).strip()
        phone_type = remainder or None

        if number in seen:
            i += 1
            continue
        seen.add(number)

        primary = False
        last_reported = None
        carrier = None

        j = i + 1
        extras: list[str] = []

        while j < len(lines):
            value = lines[j]

            if _PHONE_RE.search(value):
                break

            lower = value.casefold()
            if lower.startswith("full background report") or lower in {
                "email addresses",
                "previous addresses",
                "possible relatives",
                "possible associates",
            }:
                break

            extras.append(value)
            j += 1

        for value in extras:
            lower = value.casefold()

            if (
                lower in {"wireless", "landline", "voip", "fixed voip", "mobile"}
                and phone_type is None
            ):
                phone_type = value

            elif "possible primary phone" in lower:
                primary = True

            elif lower.startswith("last reported "):
                last_reported = value[len("Last reported ") :].strip()

            elif (
                carrier is None
                and lower not in {"possible primary phone"}
                and not lower.startswith("last reported ")
                and len(value) <= 80
            ):
                carrier = value

        phones.append(
            {
                "number": number,
                "type": phone_type,
                "possible_primary": primary,
                "last_reported": last_reported,
                "carrier": carrier,
            }
        )

        i = max(i + 1, j)

    return phones


def parse_name_age_pairs(lines: list[str]) -> list[dict]:
    """Parse consecutive (name, age) pairs from profile text lines.

    Used for relatives and associates sections where names are followed by
    'Age XX' markers.

    Args:
        lines: Sequence of text lines from relatives or associates sections.

    Returns:
        List of dictionaries containing 'name' and 'age' (int).
    """
    people: list[dict] = []
    seen: set[tuple] = set()

    i = 0
    while i < len(lines):
        value = lines[i]

        if (
            len(value) > 100
            or value.casefold().startswith(("may include ", "view all "))
            or value.casefold() in _DETAIL_SECTION_HEADINGS
        ):
            i += 1
            continue

        age = None
        if i + 1 < len(lines):
            match = re.fullmatch(r"Age\s+(\d{1,3})", lines[i + 1], re.IGNORECASE)
            if match:
                age = int(match.group(1))

        if age is not None:
            key = (value.casefold(), age)
            if key not in seen:
                seen.add(key)
                people.append({"name": value, "age": age})
            i += 2
        else:
            i += 1

    return people


def parse_aliases(lines: list[str]) -> list[str]:
    """Parse TPS aliases (rendered comma-separated on one line).

    Filters out descriptive prefix text and splits comma-delimited alternate
    names, ensuring alphabetical validity.

    Args:
        lines: Sequence of text lines from the 'Also Seen As' section.

    Returns:
        Deduplicated list of alias name strings.
    """
    aliases: list[str] = []

    for value in lines:
        lower = value.casefold()

        if lower.startswith("includes all names") or len(value) > 200:
            continue

        for part in value.split(","):
            alias = part.strip()
            if not alias:
                continue

            if re.fullmatch(r"[A-Za-z][A-Za-z .'\-]+", alias):
                aliases.append(alias)

    return unique_keep_order(aliases)


def parse_detail_text(
    text: str,
    *,
    source_url: str,
    searched_name: str,
    searched_location: str | None,
    http_status: int | None,
) -> dict:
    """Text-line fallback parser for a person detail page.

    Constructs a structured person document by scanning normalized text lines
    for standard section headings: 'Also Seen As', 'Current Address',
    'Phone Numbers', 'Email Addresses', 'Previous Addresses', 'Possible Relatives',
    'Possible Associates', and 'Background Profile'.

    Args:
        text: Raw text content extracted from the detail page body.
        source_url: Final URL of the fetched profile.
        searched_name: Person name originally queried.
        searched_location: Location query filter, if provided.
        http_status: HTTP status code of the response.

    Returns:
        Dictionary containing 'source' metadata and 'person' details.
    """
    lines = clean_lines(text)

    also_seen_idx = find_exact(lines, "Also Seen As") or 0

    age = None
    born = None
    display_name = searched_name

    for i in range(also_seen_idx):
        match = _AGE_RE.match(lines[i])
        if not match:
            continue

        age = int(match.group(1))
        born = match.group(2)

        if i > 0 and len(lines[i - 1]) <= 100:
            display_name = lines[i - 1]
        break

    if age is None:
        title_re = re.compile(r"^(.+?),\s*Age\s+(\d{1,3})\s+in\s+.+$", re.IGNORECASE)
        for value in lines[:40]:
            match = title_re.match(value)
            if match:
                display_name = match.group(1).strip()
                age = int(match.group(2))
                break

    alias_lines = section_between(
        lines,
        "Also Seen As",
        "Current Address",
        search_start=also_seen_idx,
    )
    aliases = parse_aliases(alias_lines)

    current_lines = section_between(
        lines,
        "Current Address",
        "Phone Numbers",
        search_start=also_seen_idx,
    )
    current_address = parse_address_from_lines(current_lines)

    phone_lines = section_between(
        lines,
        "Phone Numbers",
        "Email Addresses",
        search_start=also_seen_idx,
    )
    phones = parse_phones(phone_lines)

    email_start = find_exact(lines, "Email Addresses", also_seen_idx)
    previous_start = find_exact(
        lines,
        "Previous Addresses",
        email_start + 1 if email_start is not None else also_seen_idx,
    )

    emails: list[str] = []
    if email_start is not None and previous_start is not None:
        for value in lines[email_start + 1 : previous_start]:
            emails.extend(_EMAIL_RE.findall(value))
    emails = unique_keep_order(emails)

    previous_lines: list[str] = []
    if previous_start is not None:
        relatives_start = find_exact(lines, "Possible Relatives", previous_start + 1)
        if relatives_start is not None:
            previous_lines = lines[previous_start + 1 : relatives_start]
        else:
            previous_lines = lines[previous_start + 1 :]
    previous_addresses = parse_previous_addresses(previous_lines)

    relatives: list[dict] = []
    relatives_start = find_exact(
        lines,
        "Possible Relatives",
        previous_start + 1 if previous_start is not None else also_seen_idx,
    )
    associates_start = find_exact(
        lines,
        "Possible Associates",
        relatives_start + 1 if relatives_start is not None else also_seen_idx,
    )

    if relatives_start is not None and associates_start is not None:
        relatives = parse_name_age_pairs(lines[relatives_start + 1 : associates_start])

    associates: list[dict] = []
    if associates_start is not None:
        associates_end = find_exact(lines, "Background Report", associates_start + 1)
        if associates_end is None:
            associates_end = find_exact(
                lines, "Background Profile on " + display_name, associates_start + 1
            )
        if associates_end is None:
            associates_end = len(lines)
        associates = parse_name_age_pairs(lines[associates_start + 1 : associates_end])

    profile_summary = None
    profile_heading_index = None
    for i in range(
        associates_start + 1 if associates_start is not None else 0, len(lines)
    ):
        if lines[i].casefold().startswith("background profile on "):
            profile_heading_index = i
            break

    if profile_heading_index is not None:
        faq_index = find_exact(
            lines, "Frequently Asked Questions", profile_heading_index + 1
        )
        if faq_index is None:
            faq_index = len(lines)

        summary_parts = [
            value
            for value in lines[profile_heading_index + 1 : faq_index]
            if value.casefold() not in {"partner site", "view full background report"}
        ]
        if summary_parts:
            profile_summary = " ".join(summary_parts)

    return {
        "source": {
            "site": "TruePeopleSearch",
            "url": source_url,
            "http_status": http_status,
            "searched_name": searched_name,
            "searched_location": searched_location,
            "retrieved_at": datetime.now(UTC).isoformat(),
        },
        "person": {
            "name": display_name,
            "age": age,
            "born": born,
            "aliases": aliases,
            "current_address": current_address,
            "phones": phones,
            "emails": emails,
            "previous_addresses": previous_addresses,
            "possible_relatives": relatives,
            "possible_associates": associates,
            "background_profile": profile_summary,
        },
    }


# ---------------------------------------------------------------------------
# Address slug handling
# ---------------------------------------------------------------------------


def _parse_address_slug(slug_or_url: str) -> dict | None:
    """Normalize an address slug, full URL, or comma-separated address into a dict.

    Accepts:
        - Slug: "1911-spang-ave_terre-haute-in-47805"
        - Full URL: "https://www.truepeoplesearch.com/find/address/1911-spang-ave_terre-haute-in-47805"
        - Comma form: "1911 Spang Ave, Terre Haute, IN 47805"

    Args:
        slug_or_url: Input address representation in slug, URL, or human-readable format.

    Returns:
        Dictionary with 'street', 'city', 'state', 'zip', and 'slug', or None
        if the input cannot be parsed.
    """
    raw = (slug_or_url or "").strip()
    if not raw:
        return None

    # Full URL -> extract just the slug segment.
    if raw.startswith("http"):
        match = _ADDRESS_DETAIL_RE.search(raw)
        if not match:
            return None
        raw = match.group(0).rsplit("/", 1)[-1]

    # Comma form.
    if "," in raw:
        match = re.match(
            r"^\s*(?P<street>[^,]+),\s*(?P<city>[^,]+),\s*(?P<state>[A-Za-z]{2})\s+(?P<zip>\d{5}(?:-\d{4})?)\s*$",
            raw,
        )
        if not match:
            return None
        return {
            "street": match.group("street").strip(),
            "city": match.group("city").strip(),
            "state": match.group("state").upper(),
            "zip": match.group("zip"),
            "slug": None,
        }

    # Slug form. Layout is <street-slug>_<city-slug>-<state>-<zip>.
    if "_" not in raw:
        return None

    street_part, rest = raw.split("_", 1)
    if "-" not in rest:
        return None

    try:
        rest_minus_zip, zip_part = rest.rsplit("-", 1)
        city_part, state_part = rest_minus_zip.rsplit("-", 1)
    except ValueError:
        return None

    if len(state_part) != 2 or not state_part.isalpha():
        return None
    if not _ADDRESS_ZIP_RE.match(zip_part):
        return None

    def prettify(part: str) -> str:
        """Convert hyphenated slug segments into title-cased words.

        Args:
            part: Hyphen-separated token (e.g., 'terre-haute').

        Returns:
            Capitalized words separated by spaces (e.g., 'Terre Haute').
        """
        return " ".join(word.capitalize() for word in part.split("-") if word)

    return {
        "street": prettify(street_part),
        "city": prettify(city_part),
        "state": state_part.upper(),
        "zip": zip_part,
        "slug": raw,
    }


def build_address_slug(address: str) -> str | None:
    """Build a TPS address slug from a human-readable address string.

    Example:
        "1911 Spang Ave, Terre Haute, IN 47805"
        -> "1911-spang-ave_terre-haute-in-47805"

    Args:
        address: Human-readable address string, full URL, or slug.

    Returns:
        Canonical slug string '<street-slug>_<city-slug>-<state>-<zip>', or None
        if parsing fails.
    """
    parsed = _parse_address_slug(address)
    if not parsed:
        return None
    if parsed.get("slug"):
        return parsed["slug"]

    def slugify(value: str) -> str:
        """Convert an arbitrary string into a lowercased, hyphen-separated slug token.

        Args:
            value: Text string to convert.

        Returns:
            Sanitized, lowercased slug token.
        """
        return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")

    return (
        f"{slugify(parsed['street'])}_"
        f"{slugify(parsed['city'])}-"
        f"{parsed['state'].lower()}-"
        f"{parsed['zip']}"
    )


def normalize_phone_for_tps(phone: str) -> str | None:
    """Normalize a phone number to the ``(AAA)BBB-CCCC`` form TPS expects.

    Accepts E.164 (``+18122516879``), dashed, dotted, spaced, or
    parenthesized input. TPS is a US-only people search, so the value
    must reduce to a 10-digit NANP number (a leading ``1`` country
    code is dropped); anything else returns None.

    Args:
        phone: Raw phone number in any common format.

    Returns:
        The normalized ``(AAA)BBB-CCCC`` string, or None when the
        value is not a 10-digit US number.
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return None
    return f"({digits[:3]}){digits[3:6]}-{digits[6:]}"


# ---------------------------------------------------------------------------
# Address page -> structured JSON
# ---------------------------------------------------------------------------


def _int_or_none(value: str | None) -> int | None:
    """Extract the first integer digits from a string, or None if missing/invalid.

    Args:
        value: String containing digit sequences, or None.

    Returns:
        Parsed integer, or None if no digits are found.
    """
    if value is None:
        return None
    match = re.search(r"\d+", value)
    if not match:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def _float_or_none(value: str | None) -> float | None:
    """Extract a floating-point number from a string, or None if missing/invalid.

    Strips commas and matches integer or decimal patterns.

    Args:
        value: String containing numeric characters, or None.

    Returns:
        Parsed float, or None if no numeric sequence is found.
    """
    if value is None:
        return None
    match = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _text_of(node) -> str:
    """Safely extract collapsed, whitespace-normalized text from an lxml element.

    Args:
        node: lxml element node.

    Returns:
        Normalized text content of the element, or empty string on error.
    """
    try:
        return re.sub(r"\s+", " ", node.text_content()).strip()
    except Exception:
        return ""


def _parse_jsonld_blocks(root) -> list[dict]:
    """Return every JSON object found inside application/ld+json script tags.

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        List of parsed JSON-LD dictionaries found on the page.
    """
    objects: list[dict] = []

    try:
        scripts = root.xpath('//script[@type="application/ld+json"]/text()')
    except Exception:
        return objects

    for raw in scripts:
        try:
            payload = json.loads(raw)
        except Exception:
            continue

        if isinstance(payload, dict):
            objects.append(payload)
        elif isinstance(payload, list):
            objects.extend(item for item in payload if isinstance(item, dict))

    return objects


def _parse_property_section(root) -> dict:
    """Parse #toc-property-details for metrics, table rows, and features.

    Layout (from the real page):
        .pd-metrics  -> compact metrics (bed/bath/sqft/built/story)
        .pd-section  -> section headings
        .pd-table    -> rows of (label, value)
        .pd-features -> bullet features

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        Dictionary with 'metrics', 'details', and 'features' parsed from property details.
    """
    result: dict = {
        "metrics": {},
        "details": {},
        "features": [],
    }

    section = root.xpath('//*[@id="toc-property-details"]')
    if not section:
        return result
    section = section[0]

    # Compact metrics
    for metric in section.xpath('.//div[contains(@class,"pd-metric")]'):
        value_nodes = metric.xpath('.//span[contains(@class,"pd-metric-val")]')
        label_nodes = metric.xpath('.//span[contains(@class,"pd-metric-lbl")]')
        if not value_nodes or not label_nodes:
            continue
        value = _text_of(value_nodes[0])
        label = _text_of(label_nodes[0]).lower().strip()
        if label:
            result["metrics"][label] = value

    # Key/value tables
    for row in section.xpath('.//table[contains(@class,"pd-table")]//tr'):
        label_nodes = row.xpath('.//td[contains(@class,"pd-lbl")]')
        value_nodes = row.xpath('.//td[contains(@class,"pd-val")]')
        if not label_nodes or not value_nodes:
            continue
        label = _text_of(label_nodes[0]).rstrip(":").strip()
        value = _text_of(value_nodes[0])
        if label:
            result["details"][label] = value

    # Features
    for feat in section.xpath('.//span[contains(@class,"pd-feat")]'):
        text = _text_of(feat)
        if text:
            result["features"].append(text)

    return result


def _parse_tax_history_section(root) -> dict:
    """Parse #toc-tax-history for estimated value history and tax assessments.

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        Dictionary with 'value_history' and 'tax_assessments' lists.
    """
    result: dict = {
        "value_history": [],
        "tax_assessments": [],
    }

    section = root.xpath('//*[@id="toc-tax-history"]')
    if not section:
        return result
    section = section[0]

    for row in section.xpath('.//div[contains(@class,"bar-row")]'):
        label_nodes = row.xpath('.//span[contains(@class,"bar-label")]')
        value_nodes = row.xpath('.//span[contains(@class,"bar-value")]')
        if not label_nodes or not value_nodes:
            continue
        year = _text_of(label_nodes[0])
        value = _text_of(value_nodes[0])
        result["value_history"].append(
            {
                "year": _int_or_none(year),
                "estimated_value": _int_or_none(value),
                "estimated_value_raw": value,
            }
        )

    for row in section.xpath(
        './/table[contains(@class,"tax-history-table")]//tbody/tr'
    ):
        cells = [_text_of(td) for td in row.xpath("./td")]
        if len(cells) < 4:
            continue
        result["tax_assessments"].append(
            {
                "year": _int_or_none(cells[0]),
                "assessed_value": _int_or_none(cells[1]),
                "land_value": _int_or_none(cells[2]),
                "tax_amount": _int_or_none(cells[3]),
            }
        )

    return result


def _parse_neighbors_section(root) -> list[dict]:
    """Parse #toc-neighbors cards into structured neighbor property entries.

    Extracts neighboring addresses, detail URLs, property size (beds/baths/sqft),
    estimated values, and last sold information.

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        List of neighbor property dictionaries.
    """
    neighbors: list[dict] = []
    seen: set[str] = set()

    section = root.xpath('//*[@id="toc-neighbors"]')
    if not section:
        return neighbors
    section = section[0]

    for card in section.xpath('.//div[contains(@class,"neighbor-card")]'):
        link_nodes = card.xpath(".//a[contains(@href,'/find/address/')]")
        if not link_nodes:
            continue
        link = link_nodes[0]

        href = link.get("href") or ""
        address = _text_of(link)
        if not address or address in seen:
            continue
        seen.add(address)

        full_text = _text_of(card)
        city_state_zip = None
        beds_baths_sqft = None
        est_value = None
        last_sold = None

        # Extract location line (City, ST ZIP)
        loc_match = re.search(
            r"([A-Za-z .'-]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?)", full_text
        )
        if loc_match:
            city_state_zip = loc_match.group(1).strip()

        beds_match = re.search(
            r"(\d+(?:\.\d+)?)\s*bd\s*/\s*(\d+(?:\.\d+)?)\s*ba\s*•\s*([\d,]+)\s*sqft",
            full_text,
            re.IGNORECASE,
        )
        if beds_match:
            beds_baths_sqft = {
                "bedrooms": _float_or_none(beds_match.group(1)),
                "bathrooms": _float_or_none(beds_match.group(2)),
                "square_feet": _int_or_none(beds_match.group(3)),
            }

        value_match = re.search(r"Est\.\s*Value:\s*([\d,]+)", full_text)
        if value_match:
            est_value = _int_or_none(value_match.group(1))

        sold_match = re.search(
            r"Last sold:\s*([\d,]+)\s*\(([^)]+)\)", full_text, re.IGNORECASE
        )
        if sold_match:
            last_sold = {
                "price": _int_or_none(sold_match.group(1)),
                "date": sold_match.group(2).strip(),
            }

        neighbors.append(
            {
                "address": address,
                "url": urljoin(BASE_URL, href),
                "location": city_state_zip,
                "size": beds_baths_sqft,
                "estimated_value": est_value,
                "last_sold": last_sold,
            }
        )

    return neighbors


def _parse_faq_section(root) -> list[dict]:
    """Parse FAQ items from JSON-LD schema or fallback to FAQ DOM elements.

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        List of unique FAQ dictionaries with 'question' and 'answer'.
    """
    faqs: list[dict] = []

    for obj in _parse_jsonld_blocks(root):
        if obj.get("@type") != "FAQPage":
            continue
        for item in obj.get("mainEntity") or []:
            if not isinstance(item, dict):
                continue
            question = item.get("name")
            answer_obj = item.get("acceptedAnswer") or {}
            answer = answer_obj.get("text") if isinstance(answer_obj, dict) else None
            if question and answer:
                faqs.append({"question": question, "answer": answer})

    if faqs:
        # De-dupe while preserving order.
        seen: set[str] = set()
        unique: list[dict] = []
        for item in faqs:
            key = item["question"].casefold()
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique

    # DOM fallback
    for item in root.xpath('.//div[contains(@class,"faq-item")]'):
        q_nodes = item.xpath('.//div[contains(@class,"faq-question")]')
        a_nodes = item.xpath('.//div[contains(@class,"faq-answer")]')
        if not q_nodes or not a_nodes:
            continue
        question = _text_of(q_nodes[0])
        answer = _text_of(a_nodes[0])
        if question and answer:
            faqs.append({"question": question, "answer": answer})

    return faqs


def _parse_about_section(root) -> str | None:
    """Return the narrative text under #toc-about-address.

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        Narrative text describing the address, or None if missing.
    """
    section = root.xpath('//*[@id="toc-about-address"]')
    if not section:
        return None
    text = _text_of(section[0])
    return text or None


def _parse_residence_jsonld(root) -> dict | None:
    """Return the SingleFamilyResidence (or similar) JSON-LD object as a dict.

    Args:
        root: Parsed lxml HTML root element.

    Returns:
        JSON-LD residence dictionary or None if not found.
    """
    for obj in _parse_jsonld_blocks(root):
        obj_type = obj.get("@type")
        if obj_type in {
            "SingleFamilyResidence",
            "House",
            "Residence",
            "Place",
            "Apartment",
            "PostalAddress",
        }:
            return obj
    return None


def parse_address_detail_html(
    raw_html: str,
    *,
    fallback_text: str,
    source_url: str,
    searched_address: str,
    http_status: int | None,
) -> dict:
    """Parse a TPS address page into a comprehensive structured document.

    Combines:
      1. JSON-LD metadata (SingleFamilyResidence + FAQPage)
      2. Structured #toc-* DOM sections (property, tax history, neighbors, about)
      3. Resident candidate cards
      4. Completeness validation and warnings

    Args:
        raw_html: Complete raw HTML string of the address page.
        fallback_text: Fallback plain text extracted from the page.
        source_url: Source URL of the address page.
        searched_address: Original address query or slug.
        http_status: HTTP status code of the response.

    Returns:
        Structured document containing 'source', 'address', 'residents', 'property',
        'tax_history', 'neighbors', 'about', 'faqs', and 'validation'.
    """
    warnings: list[str] = []

    try:
        from lxml import html as lxml_html

        root = lxml_html.fromstring(raw_html)
    except Exception as exc:
        warnings.append(f"HTML parse failed: {type(exc).__name__}: {exc}")
        return {
            "source": {
                "site": "TruePeopleSearch",
                "url": source_url,
                "http_status": http_status,
                "searched_address": searched_address,
                "retrieved_at": datetime.now(UTC).isoformat(),
                "parser": "text-fallback",
            },
            "address": _parse_address_slug(searched_address) or {},
            "residents": [],
            "property": {},
            "tax_history": {},
            "neighbors": [],
            "about": fallback_text or None,
            "faqs": [],
            "validation": {"complete": False, "warnings": warnings},
        }

    # ---- header / address ----
    canonical_links = root.xpath('//link[@rel="canonical"]/@href')
    canonical_url = urljoin(BASE_URL, canonical_links[0]) if canonical_links else source_url

    heading = None
    h1_nodes = root.xpath('//h1[contains(@class,"oh1")]')
    if h1_nodes:
        heading = _text_of(h1_nodes[0])

    jsonld_residence = _parse_residence_jsonld(root) or {}
    jsonld_address = jsonld_residence.get("address") or {}
    jsonld_geo = jsonld_residence.get("geo") or {}

    # Parse address from canonical URL, source URL, or searched address
    parsed_address = (
        _parse_address_slug(canonical_url)
        or _parse_address_slug(source_url)
        or _parse_address_slug(searched_address)
        or {}
    )

    if not parsed_address.get("street"):
        addr_input = root.xpath('//input[@name="StreetAddress"]/@value')
        loc_input = root.xpath('//input[@name="CityStateZip"]/@value')
        if addr_input and loc_input:
            full_input = f"{addr_input[0].strip()}, {loc_input[0].strip()}"
            parsed_address = _parse_address_slug(full_input) or parsed_address
            if not parsed_address.get("street"):
                parsed_address["street"] = addr_input[0].strip()
                parsed_address["full"] = full_input

    if heading:
        parsed_address["full"] = heading
    elif not parsed_address.get("full"):
        title_nodes = root.xpath('//title/text()')
        if title_nodes:
            t = title_nodes[0].strip()
            if " - Records Found" in t:
                parsed_address["full"] = t.split(" - Records Found")[0].strip()
            else:
                parsed_address["full"] = t

    # Fill from JSON-LD address block where possible.
    for key, src_key in (
        ("street", "streetAddress"),
        ("city", "addressLocality"),
        ("state", "addressRegion"),
        ("zip", "postalCode"),
    ):
        if not parsed_address.get(key) and isinstance(jsonld_address, dict):
            value = jsonld_address.get(src_key)
            if value:
                parsed_address[key] = value

    if isinstance(jsonld_geo, dict) and (
        jsonld_geo.get("latitude") or jsonld_geo.get("longitude")
    ):
        parsed_address["geo"] = {
            "latitude": jsonld_geo.get("latitude"),
            "longitude": jsonld_geo.get("longitude"),
        }

    parsed_address["name"] = jsonld_residence.get("name")
    parsed_address["description"] = jsonld_residence.get("description")

    # ---- residents (reuse card parser from search results) ----
    residents = parse_results_html(raw_html)
    residents_as_dicts = [asdict(r) for r in residents]

    # ---- property / tax / neighbors / about / faq ----
    property_section = _parse_property_section(root)
    tax_history = _parse_tax_history_section(root)
    neighbors = _parse_neighbors_section(root)
    about = _parse_about_section(root)
    faqs = _parse_faq_section(root)

    # JSON-LD enrichment for property basics.
    property_doc = {
        "bedrooms": jsonld_residence.get("numberOfBedrooms"),
        "bathrooms": jsonld_residence.get("numberOfBathroomsTotal"),
        "year_built": jsonld_residence.get("yearBuilt"),
        "square_feet": None,
        "metrics": property_section.get("metrics", {}),
        "details": property_section.get("details", {}),
        "features": property_section.get("features", []),
    }

    floor_size = jsonld_residence.get("floorSize") or {}
    if isinstance(floor_size, dict):
        property_doc["square_feet"] = floor_size.get("value")

    # ---- validation ----
    if not residents_as_dicts:
        warnings.append(
            "No resident cards detected. Card selectors may have drifted, "
            "or the page has no resident records."
        )
    if not property_doc["metrics"] and not property_doc["details"]:
        warnings.append(
            "No property metrics/details parsed from #toc-property-details."
        )
    if not tax_history["value_history"] and not tax_history["tax_assessments"]:
        warnings.append("No tax-history rows parsed from #toc-tax-history.")

    return {
        "source": {
            "site": "TruePeopleSearch",
            "url": source_url,
            "http_status": http_status,
            "searched_address": searched_address,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "parser": "jsonld+html",
        },
        "address": parsed_address,
        "residents": residents_as_dicts,
        "property": property_doc,
        "tax_history": tax_history,
        "neighbors": neighbors,
        "about": about,
        "faqs": faqs,
        "validation": {
            "complete": not warnings,
            "warnings": warnings,
            "counts": {
                "residents": len(residents_as_dicts),
                "neighbors": len(neighbors),
                "faqs": len(faqs),
                "tax_years": len(tax_history["tax_assessments"]),
                "value_history_years": len(tax_history["value_history"]),
            },
        },
    }


# ---------------------------------------------------------------------------
# Optional Xvfb support
# ---------------------------------------------------------------------------

_display = None


def ensure_display(size: tuple[int, int] = (1920, 1080)) -> str | None:
    """Ensure an X11 display environment variable is set, starting Xvfb if necessary.

    Checks if $DISPLAY is already configured. If not, initializes a virtual
    framebuffer via pyvirtualdisplay and registers cleanup on program exit.

    Args:
        size: Screen resolution (width, height) for the virtual display.
            Defaults to (1920, 1080).

    Returns:
        The active DISPLAY environment variable value.

    Raises:
        RuntimeError: If DISPLAY is missing and pyvirtualdisplay cannot be imported.
    """
    global _display

    existing = os.environ.get("DISPLAY")
    if existing:
        return existing

    if _display is not None:
        return os.environ.get("DISPLAY")

    try:
        from pyvirtualdisplay import Display
    except ImportError as exc:
        raise RuntimeError(
            "A visible browser was requested but no $DISPLAY exists.\n"
            "On Kali/Debian install:\n"
            "    sudo apt install xvfb\n"
            "    pip install pyvirtualdisplay"
        ) from exc

    disp = Display(visible=False, size=size)
    disp.start()

    _display = disp
    atexit.register(_stop_display)
    return os.environ.get("DISPLAY")


def _stop_display() -> None:
    """Stop and clean up the active Xvfb virtual display if one was started."""
    global _display

    if _display is not None:
        try:
            _display.stop()
        except Exception:
            pass
        _display = None


# ---------------------------------------------------------------------------
# HTML helpers for parse_results_html (uses lxml, no Playwright)
# ---------------------------------------------------------------------------


def first_text_for_locator(locator) -> str | None:
    """Extract normalized inner text from the first element matching a Playwright locator.

    Args:
        locator: Playwright locator object.

    Returns:
        Whitespace-normalized text string, or None if the element is absent
        or timing out.
    """
    try:
        if not locator.count():
            return None
        value = locator.first.inner_text(timeout=1000)
        value = re.sub(r"\s+", " ", value).strip()
        return value or None
    except Exception:
        return None


def _xpath_has_class(name: str) -> str:
    """Build an XPath predicate expression matching an exact CSS class name.

    Args:
        name: CSS class name to match.

    Returns:
        XPath predicate expression string.
    """
    return 'contains(concat(" ", normalize-space(@class), " "), ' f'" {name} ")'


def _html_text(node) -> str:
    """Safely extract and normalize text content from an lxml element node.

    Args:
        node: lxml element node.

    Returns:
        Whitespace-normalized text string, or empty string on error.
    """
    try:
        return re.sub(r"\s+", " ", node.text_content()).strip()
    except Exception:
        return ""


def _direct_text_lines(node) -> list[str]:
    """Extract immediate text nodes from an element, respecting line breaks (<br>).

    Args:
        node: lxml element node.

    Returns:
        List of non-empty, whitespace-normalized strings.
    """
    try:
        values = node.xpath(".//text()")
    except Exception:
        return []
    return [
        re.sub(r"\s+", " ", value).strip()
        for value in values
        if value and value.strip()
    ]


def _normalize_phone(number: str | None) -> str:
    """Strip all non-digit characters from a phone number string.

    Args:
        number: Raw phone number string, or None.

    Returns:
        String containing only digit characters.
    """
    return re.sub(r"\D+", "", number or "")


def parse_results_html(raw_html: str) -> list[Candidate]:
    """Parse candidate cards from results HTML or resident cards from address HTML.

    Scans for visible ``div.card-summary[data-detail-link]`` elements,
    extracting name, age, current city and state, prior locations, relatives,
    and detail URLs. Filters out hidden or duplicate cards.

    Args:
        raw_html: Raw HTML content from a TPS search or address page.

    Returns:
        List of parsed Candidate records.
    """
    if not raw_html:
        return []

    try:
        from lxml import html as lxml_html

        root = lxml_html.fromstring(raw_html)
    except Exception:
        return []

    cards = root.xpath(
        "//div[" + _xpath_has_class("card-summary") + " and @data-detail-link]"
    )

    candidates: list[Candidate] = []
    seen_urls: set[str] = set()

    for card in cards:
        classes = set((card.get("class") or "").split())
        if "d-none" in classes or card.get("hidden") is not None:
            continue

        detail_path = (card.get("data-detail-link") or "").strip()
        match = _DETAIL_RE.search(detail_path)
        if not match:
            continue

        detail_url = urljoin(BASE_URL, match.group(0))
        if detail_url in seen_urls:
            continue
        seen_urls.add(detail_url)

        headers = card.xpath(".//*[" + _xpath_has_class("content-header") + "]")
        name = _html_text(headers[0]) if headers else "(unknown)"

        values = [
            _html_text(node)
            for node in card.xpath(".//*[" + _xpath_has_class("content-value") + "]")
        ]
        values = [value for value in values if value]

        age = None
        current_city = None
        current_state = None

        if values:
            age_match = re.search(r"\b(\d{1,3})\b", values[0])
            if age_match:
                age = int(age_match.group(1))

        if len(values) >= 2:
            loc_match = _CITY_STATE_RE.match(values[1])
            if loc_match:
                current_city, current_state = loc_match.groups()

        prior_locations: list[str] = []
        relatives_preview: list[str] = []

        labels = card.xpath(".//*[" + _xpath_has_class("content-label") + "]")
        for label in labels:
            label_text = _html_text(label).casefold()
            parent = label.getparent()
            if parent is None:
                continue

            value_nodes = parent.xpath("./*[" + _xpath_has_class("content-value") + "]")
            if not value_nodes:
                continue

            value_text = _html_text(value_nodes[0])

            if label_text.startswith("used to live in"):
                prior_locations = [
                    part.strip() for part in value_text.split(",") if part.strip()
                ]
            elif label_text.startswith("related to"):
                relatives_preview = [
                    part.strip() for part in value_text.split(",") if part.strip()
                ]

        candidates.append(
            Candidate(
                name=name,
                age=age,
                current_city=current_city,
                current_state=current_state,
                prior_locations=unique_keep_order(prior_locations),
                relatives_preview=unique_keep_order(relatives_preview),
                detail_url=detail_url,
            )
        )

    return candidates


def parse_detail_html(
    raw_html: str,
    *,
    fallback_text: str,
    source_url: str,
    searched_name: str,
    searched_location: str | None,
    http_status: int | None,
) -> dict:
    """Person-detail HTML parser combining JSON-LD, DOM markup, and text fallback.

    Extracts comprehensive person records including canonical name, age, birth date,
    aliases, current and previous addresses, phone numbers with carriers, email addresses,
    possible relatives and associates, background descriptions, and FAQs. Performs
    completeness validation against advertised counts.

    Args:
        raw_html: Full raw HTML of the person detail page.
        fallback_text: Raw plain text extracted from the page body as fallback.
        source_url: Canonical URL of the fetched profile.
        searched_name: Subject name query string.
        searched_location: Location query filter, if provided.
        http_status: HTTP status code of the response.

    Returns:
        Dictionary containing 'source' metadata, 'person' profile details,
        and 'validation' audit report.
    """
    try:
        from lxml import html as lxml_html

        root = lxml_html.fromstring(raw_html)
    except Exception:
        fallback = parse_detail_text(
            fallback_text,
            source_url=source_url,
            searched_name=searched_name,
            searched_location=searched_location,
            http_status=http_status,
        )
        fallback["source"]["parser"] = "text-fallback"
        fallback["validation"] = {
            "complete": False,
            "warnings": ["HTML parser unavailable or final HTML could not be parsed."],
        }
        return fallback

    jsonld_objects = _parse_jsonld_blocks(root)
    profile: dict = {}
    faqs: list[dict] = []

    for obj in jsonld_objects:
        obj_type = obj.get("@type")

        if obj_type == "ProfilePage" and isinstance(obj.get("mainEntity"), dict):
            profile = obj["mainEntity"]

        elif obj_type == "FAQPage":
            for item in obj.get("mainEntity") or []:
                if not isinstance(item, dict):
                    continue
                q = item.get("name")
                answer_obj = item.get("acceptedAnswer") or {}
                answer = (
                    answer_obj.get("text") if isinstance(answer_obj, dict) else None
                )
                if q and answer:
                    faqs.append({"question": q, "answer": answer})

    seen_questions: set[str] = set()
    unique_faqs: list[dict] = []
    for item in faqs:
        key = item["question"].casefold()
        if key in seen_questions:
            continue
        seen_questions.add(key)
        unique_faqs.append(item)
    faqs = unique_faqs

    display_name = None
    h1_nodes = root.xpath("//h1[" + _xpath_has_class("oh1") + "]")
    if h1_nodes:
        display_name = _html_text(h1_nodes[0])

    name = display_name or profile.get("name") or searched_name
    canonical_name = profile.get("name")

    age = None
    born = None

    person_details = root.xpath(
        '//div[@id="personDetails" or ' + _xpath_has_class("personDetails") + "]"
    )
    intro_text = _html_text(person_details[0]) if person_details else ""

    age_match = re.search(
        r"\bAge\s+(\d{1,3})(?:,\s*Born\s+([A-Za-z]+\s+\d{4}))?",
        intro_text,
        re.IGNORECASE,
    )
    if age_match:
        age = int(age_match.group(1))
        born = age_match.group(2)

    if age is None and fallback_text:
        lines = clean_lines(fallback_text)
        for line in lines[:30]:
            match = _AGE_RE.match(line)
            if match:
                age = int(match.group(1))
                born = match.group(2)
                break

    aliases = profile.get("alternateName") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    aliases = unique_keep_order(
        [str(value).strip() for value in aliases if str(value).strip()]
    )

    def section_after(marker_id: str):
        """Locate the DOM element immediately following a section anchor marker ID.

        Args:
            marker_id: Element ID attribute of the section marker.

        Returns:
            The following-sibling div element, or None if not found.
        """
        markers = root.xpath(f'//*[@id="{marker_id}"]')
        if not markers:
            return None
        siblings = markers[0].xpath("following-sibling::div[1]")
        return siblings[0] if siblings else None

    # ---------------- current address ----------------
    current_address = None
    current_section = section_after("toc-current-address")

    if current_section is not None:
        links = current_section.xpath('.//a[@data-link-to-more="address"]')
        if links:
            link = links[0]
            address_lines = _direct_text_lines(link)

            street = address_lines[0] if address_lines else None
            city = state = zip_code = None

            if len(address_lines) >= 2:
                match = _CITY_STATE_ZIP_RE.match(address_lines[1])
                if match:
                    city, state, zip_code = match.groups()

            meta_nodes = link.xpath(
                "ancestor::div[1]//*[" + _xpath_has_class("dt-sb") + "]"
            )
            meta = [_html_text(node) for node in meta_nodes]
            meta = [value for value in meta if value]

            county = next(
                (value for value in meta if value.lower().endswith(" county")),
                None,
            )
            period = next(
                (value for value in meta if value.startswith("(")),
                None,
            )

            current_address = {
                "street": street,
                "city": city,
                "state": state,
                "zip": zip_code,
                "county": county,
                "reported_period": TruePeopleSearch._parse_period_text(period),
                "url": urljoin(BASE_URL, link.get("href") or ""),
            }

    json_address = profile.get("address") or profile.get("homeLocation") or {}
    if isinstance(json_address, dict):
        if json_address.get("@type") == "Place":
            address_obj = json_address.get("address") or {}
        else:
            address_obj = json_address

        if isinstance(address_obj, dict):
            if current_address is None:
                current_address = {
                    "street": address_obj.get("streetAddress"),
                    "city": address_obj.get("addressLocality"),
                    "state": address_obj.get("addressRegion"),
                    "zip": address_obj.get("postalCode"),
                    "county": None,
                    "reported_period": {
                        "start": None,
                        "end": None,
                        "raw": None,
                    },
                    "url": None,
                }

    # ---------------- phones ----------------
    phone_by_norm: dict[str, dict] = {}

    json_phones = profile.get("telephone") or []
    if isinstance(json_phones, str):
        json_phones = [json_phones]

    for number in json_phones:
        norm = _normalize_phone(number)
        if not norm:
            continue
        phone_by_norm[norm] = {
            "number": number,
            "type": None,
            "possible_primary": False,
            "last_reported": None,
            "carrier": None,
            "url": None,
        }

    phone_links = root.xpath('//a[@data-link-to-more="phone"]')

    for link in phone_links:
        number = _html_text(link)
        norm = _normalize_phone(number)
        if not norm:
            continue

        card_nodes = link.xpath(
            "ancestor::div[" + _xpath_has_class("col-md-6") + "][1]"
        )
        card = card_nodes[0] if card_nodes else link.getparent()

        type_nodes = (
            card.xpath(".//*[" + _xpath_has_class("smaller") + "]")
            if card is not None
            else []
        )
        phone_type = _html_text(type_nodes[0]) if type_nodes else None

        meta_nodes = (
            card.xpath(".//*[" + _xpath_has_class("dt-sb") + "]")
            if card is not None
            else []
        )
        meta = [_html_text(node) for node in meta_nodes]
        meta = [value for value in meta if value]

        primary = any("possible primary phone" in value.casefold() for value in meta)
        last_reported = None
        carrier = None

        for value in meta:
            lower = value.casefold()
            if lower.startswith("last reported "):
                last_reported = value[len("Last reported ") :].strip()
            elif "possible primary phone" not in lower:
                carrier = value

        phone_by_norm[norm] = {
            "number": number,
            "type": phone_type,
            "possible_primary": primary,
            "last_reported": last_reported,
            "carrier": carrier,
            "url": urljoin(BASE_URL, link.get("href") or ""),
        }

    phones = list(phone_by_norm.values())

    # ---------------- emails ----------------
    emails = profile.get("email") or []
    if isinstance(emails, str):
        emails = [emails]
    emails = unique_keep_order(
        [str(value).strip() for value in emails if str(value).strip()]
    )

    if not emails:
        email_section = section_after("toc-emails")
        if email_section is not None:
            emails = unique_keep_order(_EMAIL_RE.findall(_html_text(email_section)))

    # ---------------- previous addresses ----------------
    previous_addresses: list[dict] = []
    seen_addresses: set[tuple] = set()
    previous_section = section_after("toc-previous-addresses")

    if previous_section is not None:
        for link in previous_section.xpath('.//a[@data-link-to-more="address"]'):
            address_lines = _direct_text_lines(link)
            if len(address_lines) < 2:
                continue

            loc_match = _CITY_STATE_ZIP_RE.match(address_lines[1])
            if not loc_match:
                continue

            city, state, zip_code = loc_match.groups()
            street = address_lines[0]

            key = (
                street.casefold(),
                city.casefold(),
                state,
                zip_code,
            )
            if key in seen_addresses:
                continue
            seen_addresses.add(key)

            card_nodes = link.xpath(
                "ancestor::div[" + _xpath_has_class("col-md-6") + "][1]"
            )
            card = card_nodes[0] if card_nodes else link.getparent()

            meta_nodes = (
                card.xpath(".//*[" + _xpath_has_class("dt-sb") + "]")
                if card is not None
                else []
            )
            meta = [_html_text(node) for node in meta_nodes]
            meta = [value for value in meta if value]

            county = next(
                (value for value in meta if value.lower().endswith(" county")),
                None,
            )
            period = next(
                (value for value in meta if value.startswith("(")),
                None,
            )

            previous_addresses.append(
                {
                    "street": street,
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "county": county,
                    "reported_period": TruePeopleSearch._parse_period_text(period),
                    "url": urljoin(BASE_URL, link.get("href") or ""),
                }
            )

    # ---------------- relatives / associates ----------------
    def parse_people(marker_id: str, relation_type: str, jsonld_people) -> list[dict]:
        """Parse people cards (relatives or associates) from DOM links and JSON-LD data.

        Args:
            marker_id: Element ID of the section heading.
            relation_type: Value of the data-link-to-more attribute ('relative' or 'associate').
            jsonld_people: Iterable of JSON-LD person dictionaries.

        Returns:
            Merged list of person dictionaries with 'name', 'age', and 'url'.
        """
        section = section_after(marker_id)
        people: list[dict] = []
        by_url: dict[str, dict] = {}

        if section is not None:
            links = section.xpath(f'.//a[@data-link-to-more="{relation_type}"]')
            for link in links:
                display = _html_text(link)
                url = urljoin(BASE_URL, link.get("href") or "")

                card_nodes = link.xpath(
                    "ancestor::div[" + _xpath_has_class("col-6") + "][1]"
                )
                card = card_nodes[0] if card_nodes else link.getparent()

                age = None
                if card is not None:
                    meta_nodes = card.xpath(".//*[" + _xpath_has_class("dt-sb") + "]")
                    for node in meta_nodes:
                        match = re.search(
                            r"\bAge\s+(\d{1,3})\b",
                            _html_text(node),
                            re.IGNORECASE,
                        )
                        if match:
                            age = int(match.group(1))
                            break

                item = {
                    "name": display,
                    "age": age,
                    "url": url,
                }
                people.append(item)
                if url:
                    by_url[url] = item

        for obj in jsonld_people or []:
            if not isinstance(obj, dict):
                continue
            url = obj.get("url") or obj.get("@id")
            full_name = obj.get("name")

            if url and url in by_url:
                if full_name:
                    by_url[url]["name"] = full_name
            elif full_name:
                item = {
                    "name": full_name,
                    "age": None,
                    "url": url,
                }
                people.append(item)
                if url:
                    by_url[url] = item

        return people

    relatives = parse_people(
        "toc-relatives",
        "relative",
        profile.get("relatedTo"),
    )
    associates = parse_people(
        "toc-associates",
        "associate",
        profile.get("knows"),
    )

    # ---------------- completeness audit ----------------
    warnings: list[str] = []

    expected = {
        "aliases": len(aliases),
        "phones": len(json_phones),
        "emails": len(emails),
        "relatives": len(profile.get("relatedTo") or []),
        "associates": len(profile.get("knows") or []),
    }

    parsed_counts = {
        "aliases": len(aliases),
        "phones": len(phones),
        "emails": len(emails),
        "relatives": len(relatives),
        "associates": len(associates),
    }

    for field, expected_count in expected.items():
        parsed_count = parsed_counts[field]
        if expected_count and parsed_count < expected_count:
            warnings.append(
                f"{field}: JSON-LD advertises {expected_count}, "
                f"but only {parsed_count} parsed."
            )

    visible_phone_count = len(phone_links)
    visible_previous_address_count = (
        len(previous_section.xpath('.//a[@data-link-to-more="address"]'))
        if previous_section is not None
        else 0
    )

    if visible_phone_count and len(phones) < visible_phone_count:
        warnings.append(
            f"phones: detail HTML contains {visible_phone_count} phone card(s), "
            f"but only {len(phones)} parsed."
        )

    if (
        visible_previous_address_count
        and len(previous_addresses) < visible_previous_address_count
    ):
        warnings.append(
            f"previous_addresses: detail HTML contains "
            f"{visible_previous_address_count} address card(s), "
            f"but only {len(previous_addresses)} parsed."
        )

    canonical_url = profile.get("url") or profile.get("@id") or source_url

    person = {
        "name": name,
        "canonical_name": canonical_name,
        "age": age,
        "born": born,
        "aliases": aliases,
        "current_address": current_address,
        "phones": phones,
        "emails": emails,
        "previous_addresses": previous_addresses,
        "possible_relatives": relatives,
        "possible_associates": associates,
        "background_profile": profile.get("description"),
        "faqs": faqs,
        "collected_at": datetime.now(UTC).isoformat(),
    }

    return {
        "source": {
            "site": "TruePeopleSearch",
            "url": canonical_url,
            "http_status": http_status,
            "searched_name": searched_name,
            "searched_location": searched_location,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "parser": "final-html+jsonld+text-fallback",
        },
        "person": person,
        "validation": {
            "complete": not warnings,
            "warnings": warnings,
            "counts": {
                "jsonld_expected": expected,
                "html_visible": {
                    "phones": visible_phone_count,
                    "previous_addresses": visible_previous_address_count,
                },
                "parsed": parsed_counts
                | {
                    "previous_addresses": len(previous_addresses),
                },
            },
        },
    }


# ---------------------------------------------------------------------------
# Candidate scoring
# ---------------------------------------------------------------------------


def _norm_match_text(value: str | None) -> str:
    """Normalize text for fuzzy comparison by lowercasing and stripping non-alphanumeric chars.

    Args:
        value: String to normalize, or None.

    Returns:
        Normalized text string with alphanumeric characters separated by single spaces.
    """
    value = (value or "").casefold()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _name_parts(value: str | None) -> list[str]:
    """Split a name string into normalized individual name tokens.

    Args:
        value: Raw name string, or None.

    Returns:
        List of individual normalized name tokens.
    """
    return _norm_match_text(value).split()


def _location_parts(value: str | None) -> tuple[str | None, str | None]:
    """Split a location query into normalized city and two-letter state parts.

    Accepts formats such as 'City, ST', 'City, ST ZIP', or 'City ST'.

    Args:
        value: Raw location query string, or None.

    Returns:
        Tuple of (normalized_city, state_lowercase). If unparseable as a compound
        location, returns (normalized_string, None).
    """
    raw = (value or "").strip()
    if not raw:
        return None, None

    match = re.match(r"^(.+?),\s*([A-Za-z]{2})(?:\s+\d{5}(?:-\d{4})?)?$", raw)
    if match:
        return _norm_match_text(match.group(1)), match.group(2).casefold()

    match = re.match(r"^(.+?)\s+([A-Za-z]{2})$", raw)
    if match:
        return _norm_match_text(match.group(1)), match.group(2).casefold()

    return _norm_match_text(raw), None


def score_candidate(
    candidate: Candidate,
    *,
    query_name: str,
    query_location: str | None = None,
    query_age: int | None = None,
) -> CandidateScore:
    """Calculate deterministic, auditable candidate relevance score.

    Applies heuristics:
        * +100 for exact normalized name match
        * +80 for identical first and last name tokens
        * +60 for identical surname and compatible first name prefix
        * +20 for identical surname
        * +50 for name containment
        * +500 for exact age match
        * +40 for current city and state match
        * +30 for prior location match
        * +15 for current city match without state confirmation

    Args:
        candidate: Candidate record to score.
        query_name: The search query name.
        query_location: Location query string, if provided. Defaults to None.
        query_age: Target age filter, if provided. Defaults to None.

    Returns:
        CandidateScore instance containing numerical score and list of reasoning strings.
    """
    score = 0
    reasons: list[str] = []

    q_parts = _name_parts(query_name)
    c_parts = _name_parts(candidate.name)

    q_norm = " ".join(q_parts)
    c_norm = " ".join(c_parts)

    if q_norm and c_norm == q_norm:
        score += 100
        reasons.append("exact normalized name +100")
    elif len(q_parts) >= 2 and len(c_parts) >= 2:
        q_first, q_last = q_parts[0], q_parts[-1]
        c_first, c_last = c_parts[0], c_parts[-1]

        if q_first == c_first and q_last == c_last:
            score += 80
            reasons.append("same first/last name +80")
        elif q_last == c_last and (
            q_first.startswith(c_first) or c_first.startswith(q_first)
        ):
            score += 60
            reasons.append("same surname + compatible first name +60")
        elif q_last == c_last:
            score += 20
            reasons.append("same surname +20")
    if q_norm and c_norm and (q_norm in c_norm or c_norm in q_norm):
        score += 50
        reasons.append("name contains query/record +50")

    if query_age is not None and candidate.age == query_age:
        score += 500
        reasons.append(f"exact age match ({query_age}) +500")

    query_city, query_state = _location_parts(query_location)

    if query_city:
        current_city = _norm_match_text(candidate.current_city)
        current_state = (candidate.current_state or "").casefold()

        current_city_match = current_city == query_city
        current_state_match = not query_state or current_state == query_state

        if current_city_match and current_state_match:
            score += 40
            reasons.append("current location matches query +40")
        else:
            prior_norms = [
                _norm_match_text(value) for value in candidate.prior_locations
            ]
            location_hit = False

            for prior in prior_norms:
                if query_city not in prior:
                    continue
                if query_state and query_state not in prior.split():
                    continue
                location_hit = True
                break

            if location_hit:
                score += 30
                reasons.append("prior location matches query +30")
            elif current_city_match:
                score += 15
                reasons.append("current city matches query +15")

    return CandidateScore(
        index=0,
        score=score,
        reasons=reasons,
        candidate=candidate,
    )


def score_candidates(
    candidates: list[Candidate],
    *,
    query_name: str,
    query_location: str | None = None,
    query_age: int | None = None,
) -> list[CandidateScore]:
    """Score a sequence of candidates against query parameters.

    Assigns 1-based indexes to candidates. When query_age is specified, candidates
    with non-matching ages are excluded.

    Args:
        candidates: Sequence of candidate records.
        query_name: Query name string.
        query_location: Location query string, if provided. Defaults to None.
        query_age: Target age filter, if provided. Defaults to None.

    Returns:
        List of CandidateScore instances for matching candidates.
    """
    scored: list[CandidateScore] = []

    for index, candidate in enumerate(candidates, 1):
        if query_age is not None:
            if candidate.age != query_age:
                continue

        item = score_candidate(
            candidate,
            query_name=query_name,
            query_location=query_location,
            query_age=query_age,
        )
        item.index = index
        scored.append(item)

    return scored


def _tps_facts(
    query_name: str,
    query_location: str | None = None,
    query_age: int | None = None,
    subject_facts: dict | None = None,
) -> pv.SubjectFacts:
    """Subject facts for TPS verification from query args or a facts dict.

    The query name's middle tokens are anchors too: a query for
    "Farrah L Johnson" must reject a "Farrah E Johnson" card.
    """
    parts = _name_parts(query_name)
    query_middles = [p.title() if len(p) > 1 else p.upper()
                     for p in parts[1:-1]] if len(parts) >= 3 else []
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        if not (facts.first and facts.last):
            facts.first = facts.first or (parts[0] if parts else "")
            facts.last = facts.last or (parts[-1] if len(parts) >= 2 else "")
        if not facts.middle_names and query_middles:
            facts.middle_names = query_middles
        return facts
    city, state = _location_parts(query_location)
    return pv.SubjectFacts.from_dict({
        "first": parts[0] if parts else "",
        "last": parts[-1] if len(parts) >= 2 else "",
        "middle_names": query_middles,
        "age": query_age,
        "cities": [city] if city else [],
        "states": [state] if state else [],
    })


def _verification_candidate(candidate: Candidate) -> dict:
    """Adapt a TPS search Candidate to verifier fields."""
    cities: list[str] = []
    states: list[str] = []
    places: list[dict] = []
    if candidate.current_city or candidate.current_state:
        places.append({
            "city": candidate.current_city,
            "state": candidate.current_state,
        })
    if candidate.current_city:
        cities.append(candidate.current_city)
    if candidate.current_state:
        states.append(candidate.current_state)
    for prior in candidate.prior_locations or []:
        city, state = _location_parts(prior)
        if city or state:
            places.append({"city": city, "state": state})
        if city:
            cities.append(city)
        if state:
            states.append(state)
    return {
        "name": candidate.name or "",
        "aliases": [],
        "age": candidate.age,
        "birth_year": None,
        "birth_month": None,
        "cities": cities,
        "states": states,
        "places": places,
        "addresses": [],
        "streets": [],
        "phones": [],
        "emails": [],
        "partial_phones": [],
        "partial_emails": [],
        "relatives": list(candidate.relatives_preview or []),
        "employment": [],
        "searched_surname": candidate.searched_surname or "",
    }


def _verification_person(person: dict) -> dict:
    """Adapt a TPS detail person dict to verifier fields."""
    cities: list[str] = []
    states: list[str] = []
    streets: list[str] = []
    places: list[dict] = []
    address_dicts: list[dict] = []
    addresses = []
    if person.get("current_address"):
        addresses.append(person["current_address"])
    addresses.extend(person.get("previous_addresses") or [])
    for addr in addresses:
        if isinstance(addr, dict):
            city = str(addr["city"]) if addr.get("city") else None
            state = str(addr["state"]) if addr.get("state") else None
            street = str(addr["street"]) if addr.get("street") else None
            if city:
                cities.append(city)
            if state:
                states.append(state)
            if street:
                streets.append(street)
            if city or state:
                places.append({"city": city, "state": state})
            address_dicts.append({
                "street": street, "city": city, "state": state,
                "zip": addr.get("zip"),
            })
        elif addr:
            city, state = _location_parts(str(addr))
            if city:
                cities.append(city)
            if state:
                states.append(state)
            if city or state:
                places.append({"city": city, "state": state})

    def _values(items: object, key: str) -> list[str]:
        out: list[str] = []
        for item in items or []:
            if isinstance(item, dict):
                value = item.get(key) or item.get("value") or ""
            else:
                value = item
            if value:
                out.append(str(value))
        return out

    birth_year = None
    birth_month = None
    born = person.get("born")
    if born:
        m = re.search(r"(\d{4})", str(born))
        if m:
            birth_year = int(m.group(1))
        month_match = re.search(
            r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)",
            str(born).lower(),
        )
        if month_match:
            birth_month = {
                "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5,
                "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
                "nov": 11, "dec": 12,
            }[month_match.group(1)]
    relatives = _values(person.get("possible_relatives"), "name")
    relatives += _values(person.get("possible_associates"), "name")
    employment: list[dict] = []
    for item in person.get("employment") or person.get("jobs") or []:
        if isinstance(item, dict):
            name = item.get("employer") or item.get("name") or item.get("company")
            if name:
                employment.append({"employer": str(name)})
        elif item:
            employment.append({"employer": str(item)})
    return {
        "name": person.get("name") or person.get("canonical_name") or "",
        "aliases": list(person.get("aliases") or []),
        "age": person.get("age"),
        "birth_year": birth_year,
        "birth_month": birth_month,
        "cities": cities,
        "states": states,
        "places": places,
        "addresses": address_dicts,
        "streets": streets,
        "phones": _values(person.get("phones"), "number"),
        "emails": _values(person.get("emails"), "email"),
        "partial_phones": [],
        "partial_emails": [],
        "relatives": relatives,
        "employment": employment,
    }


def verify_tps_candidates(
    candidates: list[Candidate],
    *,
    query_name: str,
    query_location: str | None = None,
    query_age: int | None = None,
    subject_facts: dict | None = None,
) -> dict:
    """Verify TPS candidates against the hardened person gate.

    A candidate is selectable only when the anchored gate verifies
    it (see person_verification.verify_candidate): name agreement
    without a middle-name conflict, tiered corroboration (a
    strong anchor match when the seed carries strong anchors),
    and zero anchor contradictions. There is no sole-candidate
    bypass — a lone exact-name result that matches no anchor is
    a lead for the investigator, not a match. When two verified
    candidates score within 0.15, selection is ambiguous and no
    candidate is chosen.

    Returns:
        Dict with chosen_index (0-based or None), ambiguous,
        verdicts (per candidate), leads (name-agreeing but
        unverified candidates with verdicts), and the
        SubjectFacts used.
    """
    facts = _tps_facts(query_name, query_location, query_age, subject_facts)
    verdicts = [
        pv.verify_candidate(facts, _verification_candidate(candidate))
        for candidate in candidates
    ]
    selectable = [
        i for i, verdict in enumerate(verdicts) if verdict["verified"]
    ]
    leads = [
        {
            "index": i,
            "name": candidates[i].name or "",
            "age": candidates[i].age,
            "city": candidates[i].current_city,
            "state": candidates[i].current_state,
            "verdict": verdict,
        }
        for i, verdict in enumerate(verdicts)
        if not verdict["verified"] and verdict["name_agreement"] != "none"
    ]
    chosen_index: int | None = None
    ambiguous = False
    if len(selectable) == 1:
        chosen_index = selectable[0]
    elif len(selectable) > 1:
        ranked = sorted(
            selectable, key=lambda i: verdicts[i]["score"], reverse=True
        )
        if verdicts[ranked[0]]["score"] - verdicts[ranked[1]]["score"] >= pv.AMBIGUITY_MARGIN:
            chosen_index = ranked[0]
        else:
            ambiguous = True
    return {
        "chosen_index": chosen_index,
        "ambiguous": ambiguous,
        "verdicts": verdicts,
        "leads": leads,
        "facts": facts,
    }


def select_best_candidate(
    candidates: list[Candidate],
    *,
    query_name: str,
    query_location: str | None = None,
    query_age: int | None = None,
    subject_facts: dict | None = None,
) -> tuple[Candidate | None, int | None, list[CandidateScore]]:
    """Select the verified candidate, if exactly one is selectable.

    Selection is gated by verify_tps_candidates: only a candidate
    the anchored gate verifies may be selected (no sole-candidate
    bypass), hard rejects block selection, and two verified
    candidates within the ambiguity margin yield no selection. The legacy
    relevance scores are still returned for candidate-card
    emission; when the verified candidate was excluded from them
    by the exact-age filter, its score entry is appended so
    emission stays aligned.

    Args:
        candidates: Candidates to evaluate.
        query_name: Search query name.
        query_location: Query location string, if provided. Defaults to None.
        query_age: Target age filter, if provided. Defaults to None.
        subject_facts: Richer known subject facts (SubjectFacts
            fields) for corroboration. Defaults to None.

    Returns:
        Tuple of (best_candidate, best_index, all_scores). If no
        candidate is verified (or selection is ambiguous), returns
        (None, None, scored_list).
    """
    scored = score_candidates(
        candidates,
        query_name=query_name,
        query_location=query_location,
        query_age=query_age,
    )

    if not candidates:
        return None, None, scored

    selection = verify_tps_candidates(
        candidates,
        query_name=query_name,
        query_location=query_location,
        query_age=query_age,
        subject_facts=subject_facts,
    )
    chosen_index = selection["chosen_index"]
    if chosen_index is None:
        return None, None, scored

    best = candidates[chosen_index]
    best_index = chosen_index + 1
    if all(item.index != best_index for item in scored):
        item = score_candidate(
            best,
            query_name=query_name,
            query_location=query_location,
            query_age=query_age,
        )
        item.index = best_index
        scored.append(item)
    return best, best_index, scored


def prompt_search_inputs(
    name: str | None = None,
    location: str | None = None,
) -> tuple[str, str | None]:
    """Interactively prompt user via stdin for missing person name or location inputs.

    Repeatedly prompts for a name if none was provided. Optionally prompts for
    location if location is None.

    Args:
        name: Pre-existing name argument, or None. Defaults to None.
        location: Pre-existing location argument, or None. Defaults to None.

    Returns:
        Tuple of (resolved_name, resolved_location).

    Raises:
        RuntimeError: If stdin is closed or unavailable when name is required.
    """
    resolved_name = (name or "").strip()

    while not resolved_name:
        try:
            resolved_name = input("Name to search: ").strip()
        except EOFError as exc:
            raise RuntimeError("Name is required and stdin is unavailable.") from exc

    resolved_location = location
    if resolved_location is None:
        try:
            raw = input(
                "Location (City, ST or ZIP; press Enter for name-only search): "
            ).strip()
        except EOFError:
            raw = ""
        resolved_location = raw or None
    else:
        resolved_location = resolved_location.strip() or None

    return resolved_name, resolved_location


# ---------------------------------------------------------------------------
# Main adapter
# ---------------------------------------------------------------------------


class _CDPResult:
    """Minimal Scrapling-response stand-in for CDP fetches.

    Exposes the attributes the TPS fetch methods read via duck-typing:
    .status, .html_content, .url, and .get_all_text().
    """

    def __init__(self, status: int, html_content: str, url: str, text: str = ""):
        self.status = status
        self.html_content = html_content
        self.url = url
        self._text = text

    def get_all_text(self, strip: bool = False) -> str:
        """Return the page's visible text (captured at fetch time)."""
        text = self._text
        if strip:
            text = "\n".join(ln.strip() for ln in text.splitlines() if ln.strip())
        return text


def _ensure_chrome(fn):
    """Decorator: run a TPS entry method inside a Chrome session.

    If the client already has a CDP browser (set by _run_with_chrome or
    an outer session), use it. Otherwise open a ChromeSession (connects
    to Mat's running Chrome, or launches one and closes it when done),
    set it on the client, and run the method. Falls back to the
    standalone StealthyFetcher profile if no session can be established.
    """
    import functools

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if self._cdp_browser is not None:
            return fn(self, *args, **kwargs)
        # Sync Playwright cannot start inside a running event
        # loop (host API); run the whole session off-loop.
        return _run_sync_off_loop(_ensure_chrome_inner, fn, self,
                                  args, kwargs)

    return wrapper


def _ensure_chrome_inner(fn, self, args, kwargs):
    """Open a ChromeSession and run ``fn`` inside it (off-loop)."""
    try:
        from chrome_cdp import ChromeSession

        session = ChromeSession()
        browser = session.__enter__()
    except Exception:
        self._cdp_browser = None
        return fn(self, *args, **kwargs)
    self._cdp_browser = browser
    try:
        return fn(self, *args, **kwargs)
    finally:
        self._cdp_browser = None
        session.__exit__(None, None, None)


class TruePeopleSearch:
    """TruePeopleSearch scraping client and orchestration engine.

    Built around Scrapling's StealthyFetcher with persistent Chrome profiles,
    Xvfb virtual display support, semantic readiness probes, ad-domain blocking,
    anti-bot challenge detection, and fallback HTML/JSON-LD parsers.

    Attributes:
        TOOL_NAME: Tool identifier string ('truepeoplesearch').
        capture_dir: Base directory for storing captured HTML, profile data, and JSON.
        headless: Whether the browser runs headless.
        real_chrome: Whether to use installed Google Chrome binary.
        timeout_ms: Browser navigation and selector timeout in milliseconds.
        manual_wait_seconds: Maximum seconds to wait for manual CAPTCHA solving.
        save_html: Whether to dump raw HTML snapshots to capture_dir.
        profile_dir: Directory where persistent Chrome profile data is kept.
    """

    TOOL_NAME = "truepeoplesearch"

    def __init__(
        self,
        capture_dir: Path,
        *,
        headless: bool = False,
        real_chrome: bool = True,
        timeout_ms: int = 60000,
        manual_wait_seconds: int = 120,
        save_html: bool = True,
    ) -> None:
        """Initialize a TruePeopleSearch scraping client.

        Args:
            capture_dir: Root directory for captures and browser profile.
            headless: Run browser in headless mode. Defaults to False.
            real_chrome: Use installed Google Chrome binary instead of bundled browser.
                Defaults to True.
            timeout_ms: Navigation and element timeout in milliseconds. Defaults to 60000.
            manual_wait_seconds: Maximum wait time allowed for manual challenge solving.
                Defaults to 120.
            save_html: Save HTML page snapshots to capture directory. Defaults to True.
        """
        self.capture_dir = Path(capture_dir)
        self.headless = headless
        self.real_chrome = real_chrome
        self.timeout_ms = timeout_ms
        self.manual_wait_seconds = manual_wait_seconds
        self.save_html = save_html

        self.capture_dir.mkdir(parents=True, exist_ok=True)

        self.profile_dir = self.capture_dir / "_tps_profile"
        self.profile_dir.mkdir(parents=True, exist_ok=True)

        self._live_candidates: list[Candidate] = []
        self._live_candidate_debug: list[dict] = []
        self._live_detail_text: str = ""
        self._live_detail_structured: dict | None = None
        # CDP browser (Mat's live Chrome) when set by a ChromeSession
        # wrapper. When set, fetches go through CDP instead of the
        # standalone StealthyFetcher profile.
        self._cdp_browser = None

    def _browser_kwargs(self) -> dict:
        """Build argument dictionary for Scrapling's StealthyFetcher.

        Returns:
            Dictionary configuring browser stealth parameters, timeouts,
            profile path, and Chrome settings.
        """
        return {
            "headless": self.headless,
            "block_webrtc": True,
            "hide_canvas": True,
            "google_search": True,
            "disable_resources": True,
            "network_idle": False,
            "timeout": self.timeout_ms,
            "retries": 1 if not self.headless else 2,
            "retry_delay": 5,
            "real_chrome": self.real_chrome,
            "user_data_dir": str(self.profile_dir),
        }

    def _ensure_display(self) -> None:
        """Ensure an X11 display is available if running headfully on headless systems.

        Skipped when a CDP browser is set — the browser is already
        running (Mat's Chrome or a launched instance), so no display
        is needed for the fetch.
        """
        if self._cdp_browser is not None:
            return
        if not self.headless and not os.environ.get("DISPLAY"):
            ensure_display()

    @staticmethod
    def _live_page_has_challenge(page) -> bool:
        """Inspect live Playwright page URL, iframes, and text for challenge markers.

        Detects Cloudflare Turnstile, DataDome, captcha-delivery, and TPS's own
        /more/check rate limit interstitial.

        Args:
            page: Playwright Page instance.

        Returns:
            True if a security challenge or blocker is detected, False otherwise.
        """
        try:
            url = (page.url or "").lower()
            if (
                "internalcaptcha" in url
                or "captcha-delivery" in url
                or "/more/check" in url
            ):
                return True
        except Exception:
            pass

        try:
            if page.locator(
                'iframe[src*="captcha-delivery"], ' 'iframe[src*="internalcaptcha"]'
            ).count():
                return True
        except Exception:
            pass

        try:
            body = page.locator("body").inner_text(timeout=1200).lower()
        except Exception:
            body = ""

        return any(
            phrase in body
            for phrase in (
                "verify you are human",
                "you have been blocked",
                "enable javascript and cookies to continue",
                "unusual traffic from your",
                "please enable js and disable any ad blocker",
                "one quick check",
                "tap the four shapes",
            )
        )

    @staticmethod
    def _nearest_candidate_card_text(anchor) -> str:
        """Traverse DOM ancestors from an anchor element to extract candidate card text.

        Args:
            anchor: Playwright element handle for the candidate anchor link.

        Returns:
            Inner text of the enclosing candidate card element, or empty string.
        """
        try:
            return anchor.evaluate("""
                (el) => {
                    let node = el;
                    let best = "";
                    for (let depth = 0; depth < 9 && node; depth++) {
                        node = node.parentElement;
                        if (!node) break;

                        const text = (node.innerText || "").trim();
                        if (!text) continue;

                        const hasAge =
                            /(^|\\n)Age(\\n|\\s)+\\d{1,3}($|\\n)/i.test(text) ||
                            /\\bAge\\s+\\d{1,3}\\b/i.test(text);

                        const hasCardLabel =
                            /(^|\\n)(Lives in|Used to live in|Related to)($|\\n)/i.test(text);

                        if (hasAge && hasCardLabel && text.length <= 3500) {
                            best = text;
                            break;
                        }
                    }
                    return best;
                }
                """) or ""
        except Exception:
            return ""

    def _extract_visible_candidates_live(self, page) -> list[Candidate]:
        """Extract candidate records directly from visible Playwright card elements in real time.

        Iterates through 'div.card-summary[data-detail-link]' elements on the live page,
        skipping hidden or duplicate cards, and extracting name, age, current city/state,
        prior locations, and relatives preview.

        Args:
            page: Playwright Page instance.

        Returns:
            List of parsed Candidate instances.
        """
        cards = page.locator("div.card-summary[data-detail-link]")
        candidates: list[Candidate] = []
        debug: list[dict] = []
        seen_urls: set[str] = set()

        try:
            count = cards.count()
        except Exception:
            count = 0

        for i in range(count):
            card = cards.nth(i)

            try:
                class_names = (card.get_attribute("class") or "").split()
                if "d-none" in class_names:
                    continue
                if card.get_attribute("hidden") is not None:
                    continue
            except Exception:
                pass

            try:
                if not card.is_visible():
                    continue
            except Exception:
                continue

            try:
                detail_path = (card.get_attribute("data-detail-link") or "").strip()
            except Exception:
                detail_path = ""

            match = _DETAIL_RE.search(detail_path)
            if not match:
                continue

            detail_url = urljoin(BASE_URL, match.group(0))
            if detail_url in seen_urls:
                continue
            seen_urls.add(detail_url)

            try:
                name = re.sub(
                    r"\s+",
                    " ",
                    card.locator(".content-header").first.inner_text(timeout=1000),
                ).strip()
            except Exception:
                name = "(unknown)"

            try:
                values = [
                    re.sub(r"\s+", " ", value).strip()
                    for value in card.locator(".content-value").all_inner_texts()
                ]
            except Exception:
                values = []

            age = None
            current_city = None
            current_state = None

            if values:
                age_match = re.search(r"\d{1,3}", values[0])
                if age_match:
                    age = int(age_match.group(0))

            if len(values) >= 2:
                location_match = _CITY_STATE_RE.match(values[1])
                if location_match:
                    current_city = location_match.group(1)
                    current_state = location_match.group(2)

            prior_locations: list[str] = []
            relatives_preview: list[str] = []

            try:
                labels = card.locator(".content-label")
                label_count = labels.count()
            except Exception:
                labels = None
                label_count = 0

            for label_index in range(label_count):
                label = labels.nth(label_index)

                try:
                    label_text = re.sub(
                        r"\s+",
                        " ",
                        label.inner_text(timeout=1000),
                    ).strip()

                    value_text = label.evaluate(
                        "(el) => el.nextElementSibling ? "
                        "el.nextElementSibling.innerText : ''"
                    )
                    value_text = re.sub(r"\s+", " ", value_text or "").strip()
                except Exception:
                    continue

                if label_text.casefold().startswith("used to live in"):
                    prior_locations = [
                        part.strip() for part in value_text.split(",") if part.strip()
                    ]

                elif label_text.casefold().startswith("related to"):
                    relatives_preview = [
                        part.strip() for part in value_text.split(",") if part.strip()
                    ]

            try:
                card_text = card.inner_text(timeout=1000)
            except Exception:
                card_text = ""

            candidates.append(
                Candidate(
                    name=name,
                    age=age,
                    current_city=current_city,
                    current_state=current_state,
                    prior_locations=unique_keep_order(prior_locations),
                    relatives_preview=unique_keep_order(relatives_preview),
                    detail_url=detail_url,
                )
            )

            debug.append(
                {
                    "detail_url": detail_url,
                    "name": name,
                    "values": values,
                    "prior_locations": prior_locations,
                    "relatives_preview": relatives_preview,
                    "card_text": card_text,
                }
            )

        self._live_candidate_debug = debug
        return candidates

    @staticmethod
    def _parse_period_text(raw: str | None) -> dict:
        """Parse residency period text into structured start, end, and raw fields.

        Example:
            '(Jan 2010 - Dec 2018)' -> {'start': 'Jan 2010', 'end': 'Dec 2018', 'raw': 'Jan 2010 - Dec 2018'}

        Args:
            raw: Raw period string from profile metadata.

        Returns:
            Dictionary containing 'start', 'end', and 'raw' period strings.
        """
        raw = (raw or "").strip()
        raw = raw.strip("()").strip()

        start = None
        end = None
        if raw:
            if " - " in raw:
                start, end = [part.strip() for part in raw.split(" - ", 1)]
            else:
                start = raw

        return {"start": start, "end": end, "raw": raw or None}

    @staticmethod
    def _parse_address_anchor_text(raw: str) -> dict:
        """Parse multi-line street address text from anchor tags into components.

        Args:
            raw: Multi-line address string extracted from link inner text.

        Returns:
            Dictionary containing 'street', 'city', 'state', and 'zip'.
        """
        parts = [
            re.sub(r"\s+", " ", value).strip()
            for value in raw.splitlines()
            if value.strip()
        ]

        street = parts[0] if parts else None
        city = state = zip_code = None

        if len(parts) >= 2:
            match = _CITY_STATE_ZIP_RE.match(parts[1])
            if match:
                city, state, zip_code = match.groups()

        return {
            "street": street,
            "city": city,
            "state": state,
            "zip": zip_code,
        }

    @staticmethod
    def _extract_jsonld_profile(page) -> tuple[dict | None, list[dict]]:
        """Extract ProfilePage entity and FAQPage items from live JSON-LD scripts on the page.

        Args:
            page: Playwright Page instance.

        Returns:
            Tuple of (profile_dict, faqs_list).
        """
        profile = None
        faqs: list[dict] = []

        try:
            scripts = page.locator(
                'script[type="application/ld+json"]'
            ).all_text_contents()
        except Exception:
            scripts = []

        for raw in scripts:
            try:
                payload = json.loads(raw)
            except Exception:
                continue

            if not isinstance(payload, dict):
                continue

            type_name = payload.get("@type") or payload.get("type")

            if type_name == "ProfilePage" and isinstance(
                payload.get("mainEntity"), dict
            ):
                profile = payload["mainEntity"]

            if type_name == "FAQPage":
                for item in payload.get("mainEntity") or []:
                    if not isinstance(item, dict):
                        continue
                    question = item.get("name")
                    answer_obj = item.get("acceptedAnswer") or {}
                    answer = (
                        answer_obj.get("text") if isinstance(answer_obj, dict) else None
                    )
                    if question and answer:
                        faqs.append({"question": question, "answer": answer})

        seen_questions: set[str] = set()
        unique_faqs: list[dict] = []
        for item in faqs:
            key = item["question"].casefold()
            if key in seen_questions:
                continue
            seen_questions.add(key)
            unique_faqs.append(item)

        return profile, unique_faqs

    def _extract_detail_dom_live(self, page) -> dict:
        """Extract structured person data from live Playwright page DOM elements and JSON-LD.

        Combines live DOM selectors for addresses, phone cards with carrier info, emails,
        relatives, and associates with JSON-LD ProfilePage schema.

        Args:
            page: Playwright Page instance.

        Returns:
            Structured profile dictionary containing extracted person details.
        """
        profile, faqs = self._extract_jsonld_profile(page)
        profile = profile or {}

        def first_text(selector: str) -> str | None:
            """Extract normalized text from the first element matching selector.

            Args:
                selector: CSS or XPath selector string.

            Returns:
                Normalized text string, or None if no match is found.
            """
            try:
                loc = page.locator(selector)
                if not loc.count():
                    return None
                value = loc.first.inner_text(timeout=400)
                value = re.sub(r"\s+", " ", value).strip()
                return value or None
            except Exception:
                return None

        def all_texts(selector: str) -> list[str]:
            """Extract list of normalized text strings from all elements matching selector.

            Args:
                selector: CSS or XPath selector string.

            Returns:
                List of normalized non-empty text strings.
            """
            try:
                values = page.locator(selector).all_inner_texts()
            except Exception:
                return []
            return [
                re.sub(r"\s+", " ", value).strip()
                for value in values
                if value and value.strip()
            ]

        name = profile.get("name") or first_text("h1.oh1")

        age = None
        born = None
        try:
            intro = (
                page.locator("h1.oh1").first.locator("xpath=..").inner_text(timeout=400)
            )
        except Exception:
            intro = ""

        match = re.search(
            r"\bAge\s+(\d{1,3})(?:,\s*Born\s+([^\n]+))?",
            intro,
            re.IGNORECASE,
        )
        if match:
            age = int(match.group(1))
            born = match.group(2).strip() if match.group(2) else None

        aliases = profile.get("alternateName") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        aliases = unique_keep_order([str(v).strip() for v in aliases if str(v).strip()])

        current_address = None
        current_section = page.locator("#toc-current-address + div.row.pl-md-1")
        try:
            current_link = current_section.locator(
                'a[data-link-to-more="address"]'
            ).first
            if current_link.count():
                current_address = self._parse_address_anchor_text(
                    current_link.inner_text(timeout=400)
                )
                meta = all_texts("#toc-current-address + div.row.pl-md-1 .dt-sb")
                county = next((v for v in meta if v.lower().endswith(" county")), None)
                period_raw = next((v for v in meta if v.strip().startswith("(")), None)
                current_address["county"] = county
                current_address["reported_period"] = self._parse_period_text(period_raw)
                current_address["url"] = urljoin(
                    BASE_URL,
                    current_link.get_attribute("href") or "",
                )
        except Exception:
            current_address = None

        home_location = profile.get("homeLocation") or {}
        if current_address and isinstance(home_location, dict):
            geo = home_location.get("geo") or {}
            if isinstance(geo, dict):
                lat = geo.get("latitude")
                lon = geo.get("longitude")
                if lat is not None or lon is not None:
                    current_address["geo"] = {
                        "latitude": lat,
                        "longitude": lon,
                    }

        phones: list[dict] = []
        seen_numbers: set[str] = set()

        try:
            phone_links = page.locator(
                '#toc-phones + div.row.pl-md-1 a[data-link-to-more="phone"]'
            )
            phone_count = phone_links.count()
        except Exception:
            phone_links = None
            phone_count = 0

        for i in range(phone_count):
            link = phone_links.nth(i)
            try:
                number = re.sub(r"\s+", " ", link.inner_text(timeout=400)).strip()
                container = link.locator(
                    "xpath=ancestor::div[contains(@class,'col-md-6')][1]"
                )
                phone_type = first_text_for_locator(container.locator(".smaller"))
                meta = [
                    re.sub(r"\s+", " ", v).strip()
                    for v in container.locator(".dt-sb").all_inner_texts()
                    if v and v.strip()
                ]
            except Exception:
                continue

            if not number or number in seen_numbers:
                continue
            seen_numbers.add(number)

            possible_primary = any(
                "possible primary phone" in value.casefold() for value in meta
            )
            last_reported = None
            carrier = None

            for value in meta:
                lower = value.casefold()
                if lower.startswith("last reported "):
                    last_reported = value[len("Last reported ") :].strip()
                elif "possible primary phone" not in lower:
                    carrier = value

            phones.append(
                {
                    "number": number,
                    "type": phone_type,
                    "possible_primary": possible_primary,
                    "last_reported": last_reported,
                    "carrier": carrier,
                    "url": urljoin(BASE_URL, link.get_attribute("href") or ""),
                }
            )

        for number in profile.get("telephone") or []:
            if number not in seen_numbers:
                phones.append(
                    {
                        "number": number,
                        "type": None,
                        "possible_primary": False,
                        "last_reported": None,
                        "carrier": None,
                        "url": None,
                    }
                )
                seen_numbers.add(number)

        emails = profile.get("email") or []
        if isinstance(emails, str):
            emails = [emails]
        emails = unique_keep_order([str(v).strip() for v in emails if str(v).strip()])

        if not emails:
            try:
                email_text = page.locator("#toc-emails + div.row.pl-md-1").inner_text(
                    timeout=400
                )
            except Exception:
                email_text = ""
            emails = unique_keep_order(_EMAIL_RE.findall(email_text))

        previous_addresses: list[dict] = []
        seen_addresses: set[tuple] = set()

        try:
            address_links = page.locator(
                "#toc-previous-addresses + div.row.pl-md-1 "
                'a[data-link-to-more="address"]'
            )
            address_count = address_links.count()
        except Exception:
            address_links = None
            address_count = 0

        for i in range(address_count):
            link = address_links.nth(i)
            try:
                record = self._parse_address_anchor_text(link.inner_text(timeout=400))
                container = link.locator(
                    "xpath=ancestor::div[contains(@class,'col-md-6')][1]"
                )
                meta = [
                    re.sub(r"\s+", " ", value).strip()
                    for value in container.locator(".dt-sb").all_inner_texts()
                    if value and value.strip()
                ]
            except Exception:
                continue

            key = (
                (record.get("street") or "").casefold(),
                (record.get("city") or "").casefold(),
                record.get("state"),
                record.get("zip"),
            )
            if key in seen_addresses:
                continue
            seen_addresses.add(key)

            record["county"] = next(
                (value for value in meta if value.lower().endswith(" county")),
                None,
            )
            period_raw = next(
                (value for value in meta if value.strip().startswith("(")),
                None,
            )
            record["reported_period"] = self._parse_period_text(period_raw)
            record["url"] = urljoin(BASE_URL, link.get_attribute("href") or "")
            previous_addresses.append(record)

        def people_from_section(marker_id: str, relation_name: str) -> list[dict]:
            """Extract relative or associate cards from DOM section following marker_id.

            Args:
                marker_id: Section heading element ID (e.g. 'toc-relatives').
                relation_name: Relationship link attribute value ('relative' or 'associate').

            Returns:
                List of people dictionaries with 'name', 'age', 'url', and 'visible_initially'.
            """
            people: list[dict] = []
            try:
                links = page.locator(
                    f"#{marker_id} + div.row.pl-md-1 "
                    f'a[data-link-to-more="{relation_name}"]'
                )
                count = links.count()
            except Exception:
                return people

            for idx in range(count):
                link = links.nth(idx)
                try:
                    display_name = re.sub(
                        r"\s+",
                        " ",
                        link.inner_text(timeout=400),
                    ).strip()
                    href = urljoin(BASE_URL, link.get_attribute("href") or "")
                    container = link.locator(
                        "xpath=ancestor::div[contains(@class,'col-6')][1]"
                    )
                    age_text = first_text_for_locator(container.locator(".dt-sb"))
                    age_match = re.search(
                        r"\bAge\s+(\d{1,3})\b", age_text or "", re.IGNORECASE
                    )
                    visible = link.is_visible()
                except Exception:
                    continue

                people.append(
                    {
                        "name": display_name,
                        "age": int(age_match.group(1)) if age_match else None,
                        "url": href,
                        "visible_initially": visible,
                    }
                )

            return people

        relatives = people_from_section("toc-relatives", "relative")
        associates = people_from_section("toc-associates", "associate")

        def merge_jsonld_people(current: list[dict], jsonld_values) -> list[dict]:
            """Merge JSON-LD people records into existing DOM-parsed list by URL.

            Args:
                current: List of person dictionaries parsed from the DOM.
                jsonld_values: Iterable of JSON-LD person dictionaries.

            Returns:
                Updated list of merged person dictionaries.
            """
            by_url = {item.get("url"): item for item in current if item.get("url")}

            for obj in jsonld_values or []:
                if not isinstance(obj, dict):
                    continue
                url = obj.get("url") or obj.get("@id")
                full_name = obj.get("name")

                if url in by_url:
                    if full_name:
                        by_url[url]["name"] = full_name
                elif full_name:
                    item = {
                        "name": full_name,
                        "age": None,
                        "url": url,
                        "visible_initially": False,
                    }
                    current.append(item)
                    if url:
                        by_url[url] = item

            return current

        relatives = merge_jsonld_people(relatives, profile.get("relatedTo"))
        associates = merge_jsonld_people(associates, profile.get("knows"))

        description = profile.get("description")
        if not description:
            description = first_text("#toc-bio .col.mt-1")

        canonical_url = profile.get("url") or profile.get("@id") or page.url

        return {
            "name": name,
            "age": age,
            "born": born,
            "aliases": aliases,
            "current_address": current_address,
            "phones": phones,
            "emails": emails,
            "previous_addresses": previous_addresses,
            "possible_relatives": relatives,
            "possible_associates": associates,
            "background_profile": description,
            "faqs": faqs,
            "_canonical_url": canonical_url,
            "_parser": "jsonld+dom",
        }

    def _install_ad_blocker(self, page) -> None:
        """Install network route interceptors to block third-party advertising and tracking domains.

        Args:
            page: Playwright Page instance.
        """
        try:

            def _block_ads(route):
                """Route handler aborting requests matching known ad hosts.

                Args:
                    route: Playwright Route instance.
                """
                url = (route.request.url or "").lower()
                if any(host in url for host in _AD_HOSTS):
                    try:
                        route.abort()
                    except Exception:
                        pass
                else:
                    try:
                        route.continue_()
                    except Exception:
                        pass

            page.route("**/*", _block_ads)
        except Exception:
            pass

    @staticmethod
    def _halt_pending_network(page) -> None:
        """Stop ongoing network activity (e.g. streaming ads or trackers) via window.stop().

        Args:
            page: Playwright Page instance.
        """
        try:
            page.evaluate("() => window.stop()")
        except Exception:
            pass

    @staticmethod
    def _detail_ready(page) -> bool:
        """Person detail page readiness probe."""
        try:
            return bool(
                page.locator(
                    "#personDetails, "
                    "#toc-current-address, "
                    "#toc-phones, "
                    "#toc-previous-addresses"
                ).count()
            )
        except Exception:
            return False

    @staticmethod
    def _address_ready(page) -> bool:
        """Address page readiness probe (uses address-page section IDs).

        Args:
            page: Playwright Page instance.

        Returns:
            True if any core address-page section markers exist in the DOM.
        """
        try:
            return bool(
                page.locator(
                    "#toc-property-details, "
                    "#toc-about-address, "
                    "div.card-summary[data-detail-link], "
                    ".record-count"
                ).count()
            )
        except Exception:
            return False

    def _page_action(self, stage: str):
        """Create a page_action callback for Scrapling to monitor page readiness and challenges.

        Args:
            stage: Pipeline stage identifier ('results', 'address', or 'detail').

        Returns:
            Callable action receiving the Playwright Page instance.
        """
        if self.headless:
            wait_seconds = min(15, max(3, self.manual_wait_seconds))
        else:
            wait_seconds = max(1, self.manual_wait_seconds)

        def action(page) -> None:
            """Main polling action executing readiness probes and handling challenges.

            Args:
                page: Playwright Page instance.
            """
            self._install_ad_blocker(page)

            deadline = time.monotonic() + wait_seconds
            announced_challenge = False

            print(
                f"[*] {stage}: waiting for usable page content "
                f"(max {wait_seconds}s)"
            )

            while time.monotonic() < deadline:
                challenge = self._live_page_has_challenge(page)

                if challenge and not announced_challenge and not self.headless:
                    print(
                        "[!] CAPTCHA/security page detected.\n"
                        "    Complete it manually in Chrome; the script is "
                        "watching for the real page and will continue "
                        "automatically."
                    )
                    announced_challenge = True

                if stage == "results":
                    if not challenge:
                        candidates = self._extract_visible_candidates_live(page)
                        if candidates:
                            self._live_candidates = candidates
                            self._halt_pending_network(page)
                            print(
                                f"[+] {len(candidates)} visible result card(s) "
                                f"ready; continuing."
                            )
                            return

                        try:
                            no_results = page.locator(
                                "text=/no results|0 results|"
                                "we could not find|no records found/i"
                            ).count()
                        except Exception:
                            no_results = 0

                        if no_results:
                            self._halt_pending_network(page)
                            print("[*] Results page is ready and contains no matches.")
                            return

                elif stage == "address":
                    if not challenge and self._address_ready(page):
                        try:
                            body = page.locator("body").inner_text(timeout=1500)
                        except Exception:
                            body = ""

                        self._live_detail_text = body
                        self._halt_pending_network(page)

                        print("[+] Address page sections are ready; continuing.")
                        return

                else:  # detail
                    if not challenge and self._detail_ready(page):
                        try:
                            body = page.locator("body").inner_text(timeout=1500)
                        except Exception:
                            body = ""

                        self._live_detail_text = body
                        try:
                            self._live_detail_structured = (
                                self._extract_detail_dom_live(page)
                            )
                        except Exception as exc:
                            self._live_detail_structured = None
                            print(
                                f"[!] DOM detail parser fallback: "
                                f"{type(exc).__name__}: {exc}"
                            )

                        self._halt_pending_network(page)
                        print("[+] Detail record sections are ready; continuing.")
                        return

                try:
                    page.wait_for_timeout(250)
                except Exception:
                    time.sleep(0.25)

            if stage == "detail":
                try:
                    self._live_detail_text = page.locator("body").inner_text(
                        timeout=1500
                    )
                except Exception:
                    pass
                if not self._live_page_has_challenge(page):
                    try:
                        self._live_detail_structured = self._extract_detail_dom_live(
                            page
                        )
                    except Exception:
                        pass
                self._halt_pending_network(page)

            if self._live_page_has_challenge(page):
                print(f"[!] {stage}: wait expired while challenge was still visible.")
            else:
                print(f"[*] {stage}: readiness wait expired; using current DOM.")

        return action

    @staticmethod
    def _raw_html(page) -> str:
        """Extract raw HTML string from a Scrapling response object.

        Args:
            page: Scrapling response or Playwright page.

        Returns:
            Decoded HTML string.
        """
        for attr in ("html_content", "body"):
            value = getattr(page, attr, None)
            if value:
                return (
                    value.decode(errors="ignore")
                    if isinstance(value, bytes)
                    else str(value)
                )
        return str(page)

    @staticmethod
    def _status(page) -> int | None:
        """Retrieve HTTP status code from Scrapling response.

        Args:
            page: Scrapling response object.

        Returns:
            HTTP status code integer or None.
        """
        return getattr(page, "status", None)

    @classmethod
    def _page_url(cls, page) -> str:
        """Retrieve final response URL from Scrapling response or Playwright page.

        Args:
            page: Scrapling response or Playwright page.

        Returns:
            URL string.
        """
        for attr in ("url", "current_url", "response_url"):
            value = getattr(page, attr, None)
            if isinstance(value, str) and value:
                return value
        return ""

    @classmethod
    def _is_final_dom_challenge(cls, page) -> bool:
        """Check whether the final page content contains challenge markers or CAPTCHA signatures.

        Args:
            page: Scrapling response or Playwright page.

        Returns:
            True if final DOM contains challenge markers.
        """
        page_url = cls._page_url(page).lower()
        if "internalcaptcha" in page_url or "captcha-delivery" in page_url:
            return True

        html = cls._raw_html(page).lower()
        return any(marker in html for marker in _CHALLENGE_MARKERS)

    def _dump(self, subject: str, tag: str, page) -> Path:
        """Save a snapshot of the raw page HTML to capture_dir.

        Args:
            subject: Identifier used in filename.
            tag: Stage descriptor (e.g. 'results', 'detail', 'address').
            page: Scrapling response.

        Returns:
            Path to saved HTML file.
        """
        path = self.capture_dir / f"tps_{safe_name(subject)}_{tag}.html"
        path.write_text(self._raw_html(page), encoding="utf-8")
        return path

    def _fetch_via_cdp(self, browser, url: str, stage: str):
        """Fetch a URL through Mat's live Chrome via CDP.

        Creates a tab in Mat's browser, navigates, and runs the same
        page_action the StealthyFetcher path uses (live-DOM readiness
        polling, candidate/detail extraction, challenge handling). The
        page_action populates self._live_candidates / _live_detail_text
        as side effects, exactly as it does on the StealthyFetcher path.

        Returns a _CDPResult with .status, .html_content, .url, and
        .get_all_text() so the callers can use it like a Scrapling
        response. Raises on failure so the caller can fall back.
        """
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            resp = page.goto(url, timeout=self.timeout_ms, wait_until="domcontentloaded")
            action = self._page_action(stage)
            action(page)
            html = page.content()
            try:
                text = page.inner_text("body")
            except Exception:
                text = ""
            return _CDPResult(
                status=resp.status if resp else 0,
                html_content=html,
                url=page.url,
                text=text,
            )
        finally:
            page.close()

    def _fetch_page(self, url: str, stage: str):
        """Fetch a URL, preferring Mat's live Chrome via CDP.

        When self._cdp_browser is set (by a ChromeSession wrapper),
        fetches through CDP. Otherwise falls back to the standalone
        StealthyFetcher profile. Returns a Scrapling response or a
        _CDPResult — both expose .status, .html_content, .url, and
        .get_all_text().

        Raises:
            PageFetchError: When every transport fails (CDP goto
                timeout plus fallback failure included), with both
                causes in the message. Callers turn this into a
                clean incomplete/search_error outcome.
        """
        cdp_error: Exception | None = None
        if self._cdp_browser is not None:
            try:
                return self._fetch_via_cdp(self._cdp_browser, url, stage)
            except Exception as exc:  # noqa: BLE001 - fallback below
                cdp_error = exc
        try:
            from scrapling.fetchers import StealthyFetcher

            return StealthyFetcher.fetch(
                url,
                page_action=self._page_action(stage),
                **self._browser_kwargs(),
            )
        except Exception as exc:  # noqa: BLE001 - typed clean failure
            if cdp_error is not None:
                raise PageFetchError(
                    f"{stage} fetch failed: CDP "
                    f"{type(cdp_error).__name__}: {cdp_error}; "
                    f"StealthyFetcher fallback "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            raise PageFetchError(
                f"{stage} fetch failed: StealthyFetcher "
                f"{type(exc).__name__}: {exc}"
            ) from exc

    # ---------------- person search ----------------

    def _fetch_results_candidates(
        self,
        results_url: str,
        subject_label: str,
    ) -> tuple[list[Candidate], int | None, str]:
        """Fetch a TPS ``/results`` page and parse its candidate cards.

        Shared by person, phone, and email searches: all three render
        the same ``div.card-summary[data-detail-link]`` cards, so the
        same live extraction, HTML dump, debug JSON, and challenge
        handling apply.

        Args:
            results_url: Fully built ``/results?...`` URL.
            subject_label: Label used for the HTML dump and debug
                file names (name, phone, or email).

        Raises:
            RuntimeError: When the final page is a CAPTCHA/challenge
                page and no candidates were parsed. A challenge is a
                failed search, not an empty result: raising keeps it
                from being mistaken for a genuine no-match (and from
                being cached as one by bridge triggers). Matches the
                error ``fetch_detail``/``address_lookup`` return on
                challenges.

        Returns:
            ``(candidates, http_status, results_url)``.
        """
        self._ensure_display()
        self._live_candidates = []
        self._live_candidate_debug = []

        results = self._fetch_page(results_url, "results")

        status = self._status(results)
        final_html = self._raw_html(results)

        if self.save_html:
            self._dump(subject_label, "results", results)

        candidates = parse_results_html(final_html)

        debug_path = (
            self.capture_dir / f"{safe_name(subject_label)}_candidate_debug.json"
        )
        debug_path.write_text(
            json.dumps(
                {
                    "live_candidates": [asdict(c) for c in self._live_candidates],
                    "final_html_candidates": [asdict(c) for c in candidates],
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        if self._is_final_dom_challenge(results) and not candidates:
            raise RuntimeError("site returned a CAPTCHA/challenge page")

        return candidates, status, results_url

    def fetch_candidates(
        self,
        subject_name: str,
        *,
        citystatezip: str | None = None,
    ) -> tuple[list[Candidate], int | None, str]:
        """Fetch person search results for a name and optional location query.

        Args:
            subject_name: Person name to search for.
            citystatezip: City, State, or ZIP code filter. Defaults to None.

        Returns:
            Tuple of (candidates, http_status, results_url).
        """
        params = f"name={quote_plus(subject_name)}"
        if citystatezip:
            params += f"&citystatezip={quote_plus(citystatezip)}"

        results_url = f"{BASE_URL}/results?{params}"
        return self._fetch_results_candidates(results_url, subject_name)

    def fetch_phone_candidates(
        self,
        phone: str,
    ) -> tuple[list[Candidate], int | None, str]:
        """Fetch the TPS reverse-phone results page for ``phone``.

        The number is normalized to ``(AAA)BBB-CCCC`` first
        (see :func:`normalize_phone_for_tps`). Queries the
        ``/resultphone?phoneno=`` endpoint.

        Args:
            phone: Phone number in any common format.

        Raises:
            ValueError: When the value is not a 10-digit US number.

        Returns:
            Tuple of ``(candidates, http_status, results_url)``.
        """
        normalized = normalize_phone_for_tps(phone)
        if normalized is None:
            raise ValueError(f"not a 10-digit US phone number: {phone!r}")
        results_url = f"{BASE_URL}/resultphone?phoneno={quote_plus(normalized)}"
        return self._fetch_results_candidates(results_url, normalized)

    def fetch_email_candidates(
        self,
        email: str,
    ) -> tuple[list[Candidate], int | None, str]:
        """Fetch the TPS reverse-email results page for ``email``.

        Queries the ``/resultemail?email=`` endpoint.

        Args:
            email: Email address to search for.

        Returns:
            Tuple of ``(candidates, http_status, results_url)``.
        """
        address = (email or "").strip()
        results_url = f"{BASE_URL}/resultemail?email={quote_plus(address)}"
        return self._fetch_results_candidates(results_url, address)

    def fetch_address_candidates(
        self,
        streetaddress: str,
        citystatezip: str,
    ) -> tuple[list[Candidate], int | None, str]:
        """Fetch the TPS address results page for a street address and location.

        Queries the ``/resultaddress?streetaddress=...&citystatezip=...`` endpoint.

        Args:
            streetaddress: Street address (e.g. '1911 Spang Ave').
            citystatezip: City, state, and/or ZIP (e.g. 'Terre Haute, IN 47805').

        Returns:
            Tuple of ``(candidates, http_status, results_url)``.
        """
        results_url = (
            f"{BASE_URL}/resultaddress?"
            f"streetaddress={quote_plus(streetaddress.strip())}&"
            f"citystatezip={quote_plus(citystatezip.strip())}"
        )
        return self._fetch_results_candidates(
            results_url, f"{streetaddress}_{citystatezip}"
        )

    def fetch_detail(self, url: str, *, subject_name: str = "") -> RawResult:
        """Fetch and parse the detailed profile page for a person candidate.

        Args:
            url: Absolute or relative detail page URL.
            subject_name: Name of the subject for logging and fallback. Defaults to "".

        Returns:
            RawResult object containing extracted person document and status.
        """
        self._ensure_display()
        self._live_detail_text = ""
        self._live_detail_structured = None

        if not url.startswith("http"):
            url = urljoin(BASE_URL, url)

        try:
            detail = self._fetch_page(url, "detail")
        except Exception as exc:
            return RawResult(
                tool_name=self.TOOL_NAME,
                subject_name=subject_name,
                text="",
                url=url,
                ok=False,
                error=f"detail fetch failed: {type(exc).__name__}: {exc}",
            )

        status = self._status(detail)
        final_html = self._raw_html(detail)

        if self.save_html:
            self._dump(subject_name or "detail", "detail", detail)

        text = self._live_detail_text.strip()

        if not text:
            try:
                text = detail.get_all_text(strip=True)
            except Exception:
                text = final_html

        if self._is_final_dom_challenge(detail) and len(text) < 400:
            return RawResult(
                tool_name=self.TOOL_NAME,
                subject_name=subject_name,
                text="",
                url=url,
                http_status=status,
                ok=False,
                error="site returned a CAPTCHA/challenge page",
            )

        structured_doc = parse_detail_html(
            final_html,
            fallback_text=text,
            source_url=url,
            searched_name=subject_name,
            searched_location=None,
            http_status=status,
        )

        return RawResult(
            tool_name=self.TOOL_NAME,
            subject_name=subject_name,
            text=text,
            url=structured_doc.get("source", {}).get("url") or url,
            http_status=status,
            ok=bool(text) or bool(structured_doc.get("person")),
            error=(
                None if (text or structured_doc.get("person")) else "empty detail data"
            ),
            structured=structured_doc,
        )

    def search(
        self,
        subject_name: str,
        *,
        citystatezip: str | None = None,
    ) -> SearchOutcome:
        """Perform person search and return candidates in a SearchOutcome contract.

        Args:
            subject_name: Person name to search for.
            citystatezip: Location filter. Defaults to None.

        Returns:
            Populated SearchOutcome object.
        """
        candidates, status, results_url = self.fetch_candidates(
            subject_name,
            citystatezip=citystatezip,
        )
        return SearchOutcome(
            tool_name=self.TOOL_NAME,
            query_name=subject_name,
            query_location=citystatezip,
            search_url=results_url,
            http_status=status,
            candidates=candidates,
        )

    @_ensure_chrome
    def lookup(
        self,
        subject_name: str | None = None,
        *,
        citystatezip: str | None = None,
        query_age: int | None = None,
        pick: int | None = None,
        auto_select_best: bool = False,
        interactive: bool = False,
        prompt_for_missing: bool = False,
        display_candidates: bool = False,
        list_only: bool = False,
        subject_facts: dict | None = None,
        direct_url: str | None = None,
    ) -> LookupOutcome:
        """Execute end-to-end person lookup including search, scoring, selection, and detail retrieval.

        Auto-selection is gated by person verification (name
        agreement + corroboration; see verify_tps_candidates):
        unverified or ambiguous results end in
        ``selection_required`` with no candidate chosen, and an
        auto-selected candidate's detail page is re-verified
        before the match is trusted. Explicit picks and
        interactive selection are the investigator's choice and
        are not gated, but their verdicts are still recorded.

        Args:
            subject_name: Name to search. Defaults to None.
            citystatezip: Location filter. Defaults to None.
            query_age: Target age filter. Defaults to None.
            pick: Explicit 1-based candidate index (0 for none). Defaults to None.
            auto_select_best: Automatically verify and pick the selectable candidate. Defaults to False.
            interactive: Prompt user in terminal to select candidate. Defaults to False.
            prompt_for_missing: Prompt via stdin if name is not provided. Defaults to False.
            display_candidates: Print candidate summary cards to terminal. Defaults to False.
            list_only: Return candidates without fetching detail page. Defaults to False.
            subject_facts: Known subject facts (SubjectFacts
                fields) used to corroborate candidates. Defaults
                to None (query name/location/age only).
            direct_url: Stored TPS person profile URL to fetch
                directly, skipping search and candidate matching.
                The fetched record still faces the full
                person-verification gate; a contradicting record
                ends ``no_match`` with the verdict recorded so
                the caller can flag the URL suspect. Defaults to
                None (normal search).

        Returns:
            Comprehensive LookupOutcome containing candidates, scores, and person details.

        Raises:
            ValueError: If subject_name is empty and prompt_for_missing is False.
        """
        if prompt_for_missing:
            subject_name, citystatezip = prompt_search_inputs(
                subject_name,
                citystatezip,
            )

        subject_name = (subject_name or "").strip()
        if not subject_name:
            raise ValueError("subject_name is required unless prompt_for_missing=True")

        if direct_url:
            return self._lookup_direct(
                subject_name,
                direct_url=direct_url,
                citystatezip=citystatezip,
                query_age=query_age,
                subject_facts=subject_facts,
            )

        # Track J: search every known surname variant (primary +
        # alternate surnames from subject facts) with the same
        # location, annotate each card with the surname that
        # produced it, pool, and dedupe by profile URL. Records
        # filed under a married/maiden name are found instead of
        # missed; the gate still decides identity.
        name_parts = _name_parts(subject_name)
        forms = pv.search_name_forms(
            name_parts[0] if name_parts else "",
            name_parts[-1] if len(name_parts) >= 2 else "",
            subject_facts,
        )
        pooled: list[Candidate] = []
        by_key: dict[str, Candidate] = {}
        search_url: str | None = None
        search_http_status: int | None = None
        for form in forms:
            search_name = (
                subject_name if form["is_primary"] else form["full_name"]
            )
            form_search = self.search(
                search_name,
                citystatezip=citystatezip,
            )
            if form["is_primary"] or search_url is None:
                search_url = form_search.search_url
                search_http_status = form_search.http_status
            for cand in form_search.candidates:
                cand.searched_surname = form["surname"]
                cand.variant_source = form["source"]
                # Identity: profile URL + age. The same profile
                # surfacing under two surname searches carries
                # the same age; two cards sharing a URL with
                # different ages are distinct records and must
                # both reach the gate (ambiguity preserved).
                key = (
                    f"url:{cand.detail_url}|{cand.age or ''}"
                    if cand.detail_url
                    else "nc:" + "|".join([
                        (cand.name or "").strip().lower(),
                        str(cand.age or ""),
                        (cand.current_city or "").strip().lower(),
                    ])
                )
                existing = by_key.get(key)
                if existing is None:
                    by_key[key] = cand
                    pooled.append(cand)
                elif (
                    form["surname"]
                    and form["surname"] != existing.searched_surname
                    and form["surname"] not in existing.also_found_via
                ):
                    existing.also_found_via.append(form["surname"])

        class _PooledSearch:
            """SearchOutcome-shaped view over the pooled cards."""

            candidates = pooled

        search = _PooledSearch()

        scores = score_candidates(
            search.candidates,
            query_name=subject_name,
            query_location=citystatezip,
            query_age=query_age,
        )

        outcome = LookupOutcome(
            tool_name=self.TOOL_NAME,
            query_name=subject_name,
            query_location=citystatezip,
            search_url=search_url,
            search_http_status=search_http_status,
            candidates=search.candidates,
            candidate_scores=scores,
            searched_names=[
                {
                    "surname": form["surname"],
                    "full_name": form["full_name"],
                    "source": form["source"],
                }
                for form in forms
            ],
        )

        if display_candidates or interactive:
            print_candidate_cards(
                search.candidates,
                candidate_scores=scores if auto_select_best else None,
            )

        if not search.candidates:
            outcome.match_status = "no_candidates"
            outcome.match_found = False
            outcome.selection_method = "none"
            return outcome

        if list_only:
            outcome.match_status = "list_only"
            outcome.match_found = False
            outcome.selection_method = "none"
            return outcome

        selected: Candidate | None = None
        selected_index: int | None = None
        status_name = "selection_required"
        selection_method: str | None = None

        if pick is not None:
            selected, status_name, selected_index = choose_candidate(
                search.candidates,
                pick=pick,
                interactive=False,
            )
            selection_method = "explicit_pick"

        elif auto_select_best:
            selected, selected_index, scores = select_best_candidate(
                search.candidates,
                query_name=subject_name,
                query_location=citystatezip,
                query_age=query_age,
                subject_facts=subject_facts,
            )
            outcome.candidate_scores = scores
            status_name = "selected" if selected is not None else "selection_required"
            selection_method = "auto_best"

        elif interactive:
            selected, status_name, selected_index = choose_candidate(
                search.candidates,
                pick=None,
                interactive=True,
            )
            selection_method = "interactive"

        else:
            status_name = "selection_required"
            selection_method = "none"

        outcome.match_status = status_name
        outcome.selection_method = selection_method
        outcome.selected_index = selected_index
        outcome.selected_candidate = selected

        verification = verify_tps_candidates(
            search.candidates,
            query_name=subject_name,
            query_location=citystatezip,
            query_age=query_age,
            subject_facts=subject_facts,
        )
        chosen_verdict = None
        if selected is not None and selected_index is not None:
            chosen_verdict = verification["verdicts"][selected_index - 1]
        outcome.verification = {
            "verified": bool(chosen_verdict and chosen_verdict["verified"]),
            "ambiguous": verification["ambiguous"],
            "chosen_verdict": chosen_verdict,
            "candidate_verdicts": verification["verdicts"],
            "leads": verification.get("leads") or [],
        }

        if selected is None:
            outcome.match_found = False
            return outcome

        self._attach_detail(
            outcome,
            selected,
            subject_name=subject_name,
            searched_location=citystatezip,
        )
        if outcome.match_status != "selected":
            return outcome

        if selection_method == "auto_best" and outcome.person:
            # The detail page is the same record's page, but it can
            # contradict the card (different person behind the
            # link, conflicting age/birth year). Re-verify before
            # trusting the match; on failure, drop the person so
            # nothing fans out downstream.
            person_v = _verification_person(outcome.person)
            person_v["searched_surname"] = selected.searched_surname or ""
            detail_verdict = pv.verify_candidate(
                verification["facts"], person_v
            )
            outcome.verification["detail_verdict"] = detail_verdict
            if outcome.structured_document is not None:
                outcome.structured_document["verification"] = {
                    "card_verdict": chosen_verdict,
                    "detail_verdict": detail_verdict,
                }
            if not detail_verdict["verified"]:
                outcome.match_status = "no_match"
                outcome.error = (
                    "Detail page failed person re-verification: "
                    + "; ".join(detail_verdict["reasons"])
                )
                outcome.match_found = False
                outcome.person = None
                outcome.verification["verified"] = False
                return outcome
            outcome.verification["chosen_verdict"] = detail_verdict

        if query_age is not None and outcome.person:
            # Nickname- and variant-aware agreement (Kenny ==
            # Kenneth; a record under a married/maiden surname
            # variant agrees too): the plain substring check
            # rejected nickname-seeded subjects whose TPS record
            # carries the formal name.
            candidate_names = [outcome.person.get("name", "")] + list(
                outcome.person.get("aliases", [])
            )
            subject_names = [subject_name]
            facts_obj = verification.get("facts")
            if facts_obj is not None:
                subject_names = facts_obj.subject_names() or subject_names
            name_match = (
                pv.name_agreement(subject_names, candidate_names) != "none"
            )

            if not name_match:
                outcome.match_status = "no_match"
                outcome.error = (
                    "Age matched, but neither primary name nor aliases "
                    "matched the query name."
                )
                outcome.match_found = False

        return outcome

    def _lookup_direct(
        self,
        subject_name: str,
        *,
        direct_url: str,
        citystatezip: str | None = None,
        query_age: int | None = None,
        subject_facts: dict | None = None,
    ) -> LookupOutcome:
        """Fetch a stored TPS profile URL directly; verify, never search.

        Skips the search + candidate matching entirely: the
        stored record's detail page is fetched and the parsed
        person faces the full person-verification gate. A
        contradicting record ends ``no_match`` with the verdict
        in ``verification.detail_verdict`` so the caller flags
        the URL suspect.
        """
        outcome = LookupOutcome(
            tool_name=self.TOOL_NAME,
            query_name=subject_name,
            query_location=citystatezip,
            search_url=direct_url,
            direct_fetch=True,
            direct_url=direct_url,
        )
        selected = Candidate(
            name=subject_name,
            age=query_age,
            current_city=None,
            current_state=None,
            detail_url=direct_url,
        )
        outcome.selected_candidate = selected
        outcome.selected_index = 1
        outcome.selection_method = "direct_fetch"
        outcome.candidates = [selected]
        self._attach_detail(
            outcome,
            selected,
            subject_name=subject_name,
            searched_location=citystatezip,
        )
        if outcome.match_status != "selected" or not outcome.person:
            outcome.match_found = False
            outcome.verification = {
                "verified": False,
                "ambiguous": False,
                "chosen_verdict": None,
                "candidate_verdicts": [],
                "detail_verdict": {
                    "verified": False,
                    "score": 0.0,
                    "name_agreement": "none",
                    "corroborators": [],
                    "rejects": ["detail_fetch_failed"],
                    "reasons": [
                        outcome.error
                        or "direct-fetched record could not be read"
                    ],
                    "anchors_matched": [],
                    "anchors_contradicted": [],
                    "anchors_unchecked": [],
                    "contradictions": [],
                },
            }
            return outcome
        # Keep the synthetic candidate truthful for downstream
        # candidate reporting.
        person = outcome.person
        selected.name = (
            person.get("canonical_name") or person.get("name") or subject_name
        )
        if person.get("age"):
            try:
                selected.age = int(person["age"])
            except (TypeError, ValueError):
                pass
        current = person.get("current_address") or {}
        if isinstance(current, dict):
            selected.current_city = current.get("city")
            selected.current_state = current.get("state")
        facts = _tps_facts(
            subject_name,
            query_location=citystatezip,
            query_age=query_age,
            subject_facts=subject_facts,
        )
        detail_verdict = pv.verify_candidate(facts, _verification_person(person))
        outcome.verification = {
            "verified": bool(detail_verdict["verified"]),
            "ambiguous": False,
            "chosen_verdict": detail_verdict if detail_verdict["verified"] else None,
            "candidate_verdicts": [detail_verdict],
            "detail_verdict": detail_verdict,
        }
        if outcome.structured_document is not None:
            outcome.structured_document["verification"] = {
                "detail_verdict": detail_verdict,
                "direct_fetch": True,
            }
        if not detail_verdict["verified"]:
            outcome.match_status = "no_match"
            outcome.error = (
                "Direct-fetched record failed person verification: "
                + "; ".join(detail_verdict["reasons"])
            )
            outcome.match_found = False
            outcome.person = None
            return outcome
        return outcome

    def _attach_detail(
        self,
        outcome: LookupOutcome | PhoneOutcome | EmailOutcome,
        selected: Candidate,
        *,
        subject_name: str,
        searched_location: str | None = None,
    ) -> None:
        """Fetch a selected candidate's detail page into ``outcome``.

        Shared by person, phone, and email lookups: fetches
        ``selected.detail_url``, parses the structured person document
        (falling back to the text parser when the HTML parser yields
        nothing), and fills the outcome's person, validation, and
        detail fields. Sets ``match_status`` to ``"selected"`` on
        success or ``"detail_error"`` on failure.

        Args:
            outcome: The lookup outcome to fill in place.
            selected: The candidate whose detail page to fetch.
            subject_name: Query value recorded as the searched name
                in the structured document's source metadata.
            searched_location: Query location recorded alongside the
                searched name (person searches only).
        """
        outcome.match_found = True

        detail = self.fetch_detail(
            selected.detail_url,
            subject_name=subject_name,
        )

        outcome.detail_http_status = detail.http_status
        outcome.detail_url = detail.url or selected.detail_url

        if not detail.ok:
            outcome.match_status = "detail_error"
            outcome.error = detail.error or "detail fetch failed"
            return

        structured_doc = detail.structured

        if structured_doc and isinstance(structured_doc, dict):
            person = structured_doc.get("person")
            source_meta = structured_doc.get("source") or {}
            if source_meta.get("url"):
                outcome.detail_url = source_meta["url"]
            outcome.validation = structured_doc.get("validation")
        else:
            structured_doc = parse_detail_text(
                detail.text,
                source_url=outcome.detail_url,
                searched_name=subject_name,
                searched_location=searched_location,
                http_status=detail.http_status,
            )
            structured_doc.setdefault("source", {})["parser"] = "text-fallback"
            structured_doc["validation"] = {
                "complete": False,
                "warnings": [
                    "Final HTML structured parser was unavailable; "
                    "text fallback used."
                ],
            }
            person = structured_doc.get("person")
            outcome.validation = structured_doc["validation"]

        structured_doc.setdefault("source", {})["searched_location"] = (
            searched_location
        )

        outcome.person = person
        if isinstance(person, dict) and outcome.detail_url:
            person.setdefault("detail_url", outcome.detail_url)
            person.setdefault("record_url", outcome.detail_url)
        outcome.structured_document = structured_doc
        outcome.match_status = "selected"

    # ---------------- reverse phone lookup ----------------

    @_ensure_chrome
    def phone_lookup(
        self,
        phone: str,
        *,
        auto_select_best: bool = False,
        list_only: bool = False,
    ) -> PhoneOutcome:
        """Reverse phone lookup: people associated with ``phone``.

        TPS orders phone results by relevance, so auto-select picks
        the first candidate (the number's owner when the number is
        known). Every candidate is always returned in the outcome,
        so callers can see all associated people, not just the owner.

        Args:
            phone: Phone number in any common format (E.164, dashed,
                parenthesized). Must be a 10-digit US number.
            auto_select_best: Fetch the first candidate's detail page.
            list_only: Return candidates without fetching any detail.

        Returns:
            PhoneOutcome with candidates and, when selected, the full
            person detail document.
        """
        normalized = normalize_phone_for_tps(phone)
        if normalized is None:
            return PhoneOutcome(
                tool_name=self.TOOL_NAME,
                query_phone=phone,
                match_status="invalid_input",
                error=(
                    f"not a 10-digit US phone number: {phone!r} "
                    "(TPS is a US-only search)"
                ),
            )

        candidates, status, results_url = self.fetch_phone_candidates(normalized)

        outcome = PhoneOutcome(
            tool_name=self.TOOL_NAME,
            query_phone=normalized,
            search_url=results_url,
            search_http_status=status,
            candidates=candidates,
        )

        if not candidates:
            outcome.match_status = "no_candidates"
            outcome.selection_method = "none"
            return outcome

        if list_only:
            outcome.match_status = "list_only"
            outcome.selection_method = "none"
            return outcome

        if auto_select_best:
            selected = candidates[0]
            outcome.selected_candidate = selected
            outcome.selected_index = 0
            outcome.selection_method = "auto_best_first"
            outcome.match_status = "selected"
            self._attach_detail(outcome, selected, subject_name=normalized)
            return outcome

        outcome.match_status = "selection_required"
        outcome.selection_method = "none"
        return outcome

    # ---------------- reverse email lookup ----------------

    @_ensure_chrome
    def email_lookup(
        self,
        email: str,
        *,
        auto_select_best: bool = False,
        list_only: bool = False,
    ) -> EmailOutcome:
        """Reverse email lookup: people associated with ``email``.

        TPS orders email results by relevance, so auto-select picks
        the first candidate. Every candidate is always returned in
        the outcome. Note TPS email coverage is sparse: a valid
        search for an address TPS has no record of returns
        ``no_candidates``, which is an honest no-match, not an error.

        Args:
            email: Email address to search for.
            auto_select_best: Fetch the first candidate's detail page.
            list_only: Return candidates without fetching any detail.

        Returns:
            EmailOutcome with candidates and, when selected, the full
            person detail document.
        """
        address = (email or "").strip()
        if "@" not in address or "." not in address.rsplit("@", 1)[-1]:
            return EmailOutcome(
                tool_name=self.TOOL_NAME,
                query_email=email,
                match_status="invalid_input",
                error=f"not shaped like an email address: {email!r}",
            )

        candidates, status, results_url = self.fetch_email_candidates(address)

        outcome = EmailOutcome(
            tool_name=self.TOOL_NAME,
            query_email=address,
            search_url=results_url,
            search_http_status=status,
            candidates=candidates,
        )

        if not candidates:
            outcome.match_status = "no_candidates"
            outcome.selection_method = "none"
            return outcome

        if list_only:
            outcome.match_status = "list_only"
            outcome.selection_method = "none"
            return outcome

        if auto_select_best:
            selected = candidates[0]
            outcome.selected_candidate = selected
            outcome.selected_index = 0
            outcome.selection_method = "auto_best_first"
            outcome.match_status = "selected"
            self._attach_detail(outcome, selected, subject_name=address)
            return outcome

        outcome.match_status = "selection_required"
        outcome.selection_method = "none"
        return outcome

    # ---------------- address lookup ----------------

    @_ensure_chrome
    def address_lookup(
        self,
        address: str,
        *,
        citystatezip: str | None = None,
    ) -> AddressOutcome:
        """Look up an address on TruePeopleSearch.

        Supports querying via the ``/resultaddress?streetaddress=...&citystatezip=...``
        endpoint for standard street addresses, or navigating directly to
        ``/find/address/{slug}`` for canonical slugs and full URLs.

        Args:
            address: Street address ('1911 Spang Ave'), comma form ('1911 Spang Ave, Terre Haute, IN 47805'),
                TPS address slug ('1911-spang-ave_terre-haute-in-47805'), or full URL.
            citystatezip: Optional City, State, and/or ZIP (e.g. 'Terre Haute, IN 47805'). Defaults to None.

        Returns:
            AddressOutcome populated with structured document, residents, and property details.
        """
        raw_address = (address or "").strip()
        slug = None
        url = None

        if raw_address.startswith("http"):
            url = raw_address
            slug_match = _ADDRESS_DETAIL_RE.search(raw_address)
            if slug_match:
                slug = slug_match.group(0).rsplit("/", 1)[-1]
        elif citystatezip:
            street = raw_address
            csz = citystatezip.strip()
            url = (
                f"{BASE_URL}/resultaddress?"
                f"streetaddress={quote_plus(street)}&"
                f"citystatezip={quote_plus(csz)}"
            )
            slug = build_address_slug(f"{street}, {csz}")
        else:
            parsed = _parse_address_slug(raw_address)
            if parsed and parsed.get("street") and parsed.get("city"):
                street = parsed["street"]
                csz = f"{parsed['city']}, {parsed['state']} {parsed.get('zip', '')}".strip()
                url = (
                    f"{BASE_URL}/resultaddress?"
                    f"streetaddress={quote_plus(street)}&"
                    f"citystatezip={quote_plus(csz)}"
                )
                slug = parsed.get("slug") or build_address_slug(raw_address)
            elif parsed and parsed.get("slug"):
                slug = parsed["slug"]
                url = f"{BASE_URL}/find/address/{slug}"
            else:
                slug = build_address_slug(raw_address)
                if slug:
                    url = f"{BASE_URL}/find/address/{slug}"

        if not url:
            return AddressOutcome(
                tool_name=self.TOOL_NAME,
                query_address=address,
                ok=False,
                error=(
                    "could not parse address; supply a street address with city/state/zip, "
                    "a TPS slug, or a full URL"
                ),
            )

        self._ensure_display()
        self._live_detail_text = ""

        try:
            page = self._fetch_page(url, "address")
        except Exception as exc:
            return AddressOutcome(
                tool_name=self.TOOL_NAME,
                query_address=address,
                address_slug=slug,
                address_url=url,
                ok=False,
                error=f"address fetch failed: {type(exc).__name__}: {exc}",
            )

        status = self._status(page)
        final_html = self._raw_html(page)

        if self.save_html:
            self._dump(slug, "address", page)

        text = self._live_detail_text.strip()
        if not text:
            try:
                text = page.get_all_text(strip=True)
            except Exception:
                text = final_html

        if self._is_final_dom_challenge(page) and len(text) < 400:
            return AddressOutcome(
                tool_name=self.TOOL_NAME,
                query_address=address,
                address_slug=slug,
                address_url=url,
                http_status=status,
                ok=False,
                error="site returned a CAPTCHA/challenge page",
            )

        structured_doc = parse_address_detail_html(
            final_html,
            fallback_text=text,
            source_url=url,
            searched_address=address,
            http_status=status,
        )

        return AddressOutcome(
            tool_name=self.TOOL_NAME,
            query_address=address,
            address_slug=slug,
            address_url=structured_doc.get("source", {}).get("url") or url,
            http_status=status,
            ok=True,
            structured_document=structured_doc,
            residents=structured_doc.get("residents", []) or [],
            property=structured_doc.get("property", {}) or {},
            validation=structured_doc.get("validation"),
        )


# ---------------------------------------------------------------------------
# CLI helpers
# ---------------------------------------------------------------------------


def print_candidate_cards(
    candidates: list[Candidate],
    *,
    candidate_scores: list[CandidateScore] | None = None,
) -> None:
    """Format and print summary cards for candidates to standard output.

    Displays 1-based index, name, age, current city/state, previous locations,
    relatives preview, detail URL, and optional auto-scoring reasons.

    Args:
        candidates: Sequence of Candidate records to display.
        candidate_scores: Optional sequence of CandidateScore instances
            matching candidate indices. Defaults to None.
    """
    if not candidates:
        print("    no visible candidate cards found")
        return

    score_map = {item.index: item for item in (candidate_scores or [])}

    print(f"\nFound {len(candidates)} candidate(s):")

    for i, candidate in enumerate(candidates, 1):
        current = (
            f"{candidate.current_city}, {candidate.current_state}"
            if candidate.current_city and candidate.current_state
            else "unknown"
        )

        print("\n" + "=" * 72)
        print(f"[{i}] {candidate.name}")
        print(
            f"    Age:       "
            f"{candidate.age if candidate.age is not None else 'unknown'}"
        )
        print(f"    Current:   {current}")

        if candidate.prior_locations:
            print("    Previous:  " + " | ".join(candidate.prior_locations))
        else:
            print("    Previous:  (not shown)")

        if candidate.relatives_preview:
            print("    Related:   " + " | ".join(candidate.relatives_preview))
        else:
            print("    Related:   (not shown)")

        if i in score_map:
            scored = score_map[i]
            print(f"    Auto score: {scored.score}")
            if scored.reasons:
                print("    Why:        " + "; ".join(scored.reasons))

        print(f"    Detail:    {candidate.detail_url}")

    print("\n" + "=" * 72)


def choose_candidate(
    candidates: list[Candidate],
    *,
    pick: int | None,
    interactive: bool = True,
) -> tuple[Candidate | None, str, int | None]:
    """Resolve candidate selection via explicit index, interactive CLI prompt, or default state.

    Args:
        candidates: List of candidate records to choose from.
        pick: Explicit candidate number (1-based, or 0 for none of these). Defaults to None.
        interactive: Whether to prompt the user via terminal stdin if pick is None.
            Defaults to True.

    Returns:
        Tuple of (selected_candidate, match_status, selected_index). match_status is one of
        'selected', 'no_match', 'no_candidates', 'cancelled', or 'selection_required'.

    Raises:
        ValueError: If pick is outside the valid range [0, len(candidates)].
    """
    if not candidates:
        return None, "no_candidates", None

    if pick == 0:
        return None, "no_match", None

    if pick is not None:
        if not 1 <= pick <= len(candidates):
            raise ValueError(
                f"--pick {pick} is invalid: the visible page has "
                f"{len(candidates)} candidate(s), so choose "
                f"1-{len(candidates)} or 0 for none."
            )
        return candidates[pick - 1], "selected", pick

    if not interactive or not sys.stdin.isatty():
        return None, "selection_required", None

    while True:
        raw = (
            input(
                f"\nSelect the correct person [1-{len(candidates)}], "
                "0 = none of these, q = cancel: "
            )
            .strip()
            .lower()
        )

        if raw in {"q", "quit", "cancel"}:
            return None, "cancelled", None

        if raw == "0":
            return None, "no_match", None

        if raw.isdigit() and 1 <= int(raw) <= len(candidates):
            index = int(raw)
            return candidates[index - 1], "selected", index

        print(f"Please enter 1-{len(candidates)}, 0 for none, or q to cancel.")


def build_parser() -> argparse.ArgumentParser:
    """Construct and configure the command-line argument parser for tps.py.

    Supports person lookups (default), address lookups (--address), reverse
    phone lookups (--phone), and reverse email lookups (--email), with options
    for headless execution, candidate picking, scoring, and output dirs.

    Returns:
        Configured ArgumentParser instance.
    """
    parser = argparse.ArgumentParser(
        description=(
            "TruePeopleSearch scraper -> structured JSON. "
            "Defaults: visible browser + installed Chrome."
        )
    )

    parser.add_argument(
        "name",
        nargs="?",
        default=None,
        help=(
            "Full name to search; omitted = prompt interactively. "
            "When --address/--phone/--email is used, this is interpreted "
            "as the address/phone number/email address."
        ),
    )
    parser.add_argument(
        "--city",
        default=None,
        help="City/state/ZIP; omitted with no name = prompt interactively",
    )
    parser.add_argument(
        "--age",
        type=int,
        default=None,
        help="Target age to perfectly match against",
    )

    parser.add_argument(
        "--address",
        action="store_true",
        help=(
            "Treat the positional argument as an address "
            "(slug, URL, or 'Street, City, ST ZIP')"
        ),
    )

    parser.add_argument(
        "--phone",
        action="store_true",
        help=(
            "Treat the positional argument as a phone number "
            "(reverse lookup; 10-digit US number in any common format)"
        ),
    )

    parser.add_argument(
        "--email",
        action="store_true",
        help=(
            "Treat the positional argument as an email address "
            "(reverse lookup)"
        ),
    )

    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without a visible browser (default is visible/headful)",
    )
    parser.add_argument(
        "--bundled-browser",
        action="store_true",
        help="Use Scrapling's bundled browser instead of installed Chrome",
    )

    parser.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--real-chrome", action="store_true", help=argparse.SUPPRESS)

    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--pick",
        type=int,
        default=None,
        help="Select candidate number directly; 0 means none of these",
    )
    selection.add_argument(
        "--auto-best",
        action="store_true",
        help=(
            "Automatically score candidates by name/location, select the "
            "highest-scoring result, and fetch its detail data"
        ),
    )

    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Search and display candidates without fetching a detail page",
    )
    parser.add_argument(
        "--no-interactive",
        action="store_true",
        help=(
            "Never prompt for candidate selection. Without --pick or "
            "--auto-best, return selection_required."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60000,
        help="Browser timeout in ms",
    )
    parser.add_argument(
        "--manual-wait",
        type=int,
        default=120,
        help=(
            "Maximum seconds to keep the visible browser open if a challenge "
            "prevents the real page from appearing. Ready pages return "
            "immediately."
        ),
    )
    parser.add_argument(
        "--capture-dir",
        type=Path,
        default=Path("data/captures"),
        help="Persistent profile / capture directory",
    )
    return parser


def save_lookup_outcome(outcome: LookupOutcome, capture_dir: Path) -> Path:
    """Serialize and write a person LookupOutcome to disk as JSON.

    Args:
        outcome: Populated LookupOutcome instance.
        capture_dir: Target directory path for the JSON artifact.

    Returns:
        Path to the saved JSON file.
    """
    path = capture_dir / f"{safe_name(outcome.query_name)}_lookup.json"
    path.write_text(
        json.dumps(outcome.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def save_address_outcome(outcome: AddressOutcome, capture_dir: Path) -> Path:
    """Serialize and write an AddressOutcome to disk as JSON.

    Args:
        outcome: Populated AddressOutcome instance.
        capture_dir: Target directory path for the JSON artifact.

    Returns:
        Path to the saved JSON file.
    """
    tag = outcome.address_slug or safe_name(outcome.query_address)
    path = capture_dir / f"{safe_name(tag)}_address.json"
    path.write_text(
        json.dumps(outcome.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def save_phone_outcome(outcome: PhoneOutcome, capture_dir: Path) -> Path:
    """Serialize and write a PhoneOutcome to disk as JSON.

    Args:
        outcome: Populated PhoneOutcome instance.
        capture_dir: Target directory path for the JSON artifact.

    Returns:
        Path to the saved JSON file.
    """
    path = capture_dir / f"{safe_name(outcome.query_phone)}_phone.json"
    path.write_text(
        json.dumps(outcome.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def save_email_outcome(outcome: EmailOutcome, capture_dir: Path) -> Path:
    """Serialize and write an EmailOutcome to disk as JSON.

    Args:
        outcome: Populated EmailOutcome instance.
        capture_dir: Target directory path for the JSON artifact.

    Returns:
        Path to the saved JSON file.
    """
    path = capture_dir / f"{safe_name(outcome.query_email)}_email.json"
    path.write_text(
        json.dumps(outcome.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _run_sync_off_loop(fn, *args, **kwargs):
    """Run a sync-Playwright callable off any running event loop.

    The host API serves requests from an asyncio event loop;
    Playwright's sync API refuses to start inside a running
    loop ("Sync API inside the asyncio loop"). When a loop is
    running in this thread, execute ``fn`` on a worker thread
    (which has no running loop) and return its result.
    """
    import asyncio
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn(*args, **kwargs)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn, *args, **kwargs).result()


def _run_with_chrome(client: TruePeopleSearch, fn):
    """Run a client call inside a Chrome session.

    Opens a ChromeSession (connects to Mat's running Chrome, or launches
    one and closes it when done), sets the client to fetch via CDP, and
    runs fn(client). If no Chrome session can be established, falls back
    to the standalone StealthyFetcher profile. A failure inside fn is
    NOT retried — only session-open failures fall back.
    """
    return _run_sync_off_loop(_run_with_chrome_inner, client, fn)


def _run_with_chrome_inner(client: TruePeopleSearch, fn):
    try:
        from chrome_cdp import ChromeSession

        session = ChromeSession()
        browser = session.__enter__()
    except Exception:
        client._cdp_browser = None
        return fn(client)
    client._cdp_browser = browser
    try:
        return fn(client)
    finally:
        client._cdp_browser = None
        session.__exit__(None, None, None)


def lookup_person(
    name: str | None = None,
    location: str | None = None,
    *,
    pick: int | None = None,
    auto_select_best: bool = False,
    interactive: bool = False,
    prompt_for_missing: bool = False,
    headless: bool = False,
    real_chrome: bool = True,
    capture_dir: Path | str = Path("data/captures"),
    timeout_ms: int = 60000,
    manual_wait_seconds: int = 120,
    save_html: bool = True,
    query_age: int | None = None,
    subject_facts: dict | None = None,
) -> LookupOutcome:
    """One-call public API for person lookups.

    Args:
        name: Full name of the subject to search for.
        location: Optional location filter (City, State or ZIP). Defaults to None.
        pick: 1-based index to select candidate directly (0 for none). Defaults to None.
        auto_select_best: Automatically verify and pick the selectable candidate. Defaults to False.
        interactive: Prompt interactively in terminal for candidate selection. Defaults to False.
        prompt_for_missing: Prompt for name/location if omitted. Defaults to False.
        headless: Run browser headlessly. Defaults to False.
        real_chrome: Use installed Google Chrome binary. Defaults to True.
        capture_dir: Directory for storing output artifacts and browser profile.
            Defaults to Path("data/captures").
        timeout_ms: Navigation and selector timeout in milliseconds. Defaults to 60000.
        manual_wait_seconds: Wait time allowed for manual CAPTCHA completion. Defaults to 120.
        save_html: Dump raw HTML pages to capture directory. Defaults to True.
        query_age: Target age used to corroborate candidates. Defaults to None.
        subject_facts: Known subject facts (SubjectFacts fields)
            used to corroborate candidates. Defaults to None.

    Returns:
        LookupOutcome populated with candidates, candidate scores, and person details.
    """
    client = TruePeopleSearch(
        capture_dir=Path(capture_dir),
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=timeout_ms,
        manual_wait_seconds=manual_wait_seconds,
        save_html=save_html,
    )

    def _do_lookup(c: TruePeopleSearch, search_name: str) -> LookupOutcome:
        return c.lookup(
            search_name,
            citystatezip=location,
            query_age=query_age,
            pick=pick,
            auto_select_best=auto_select_best,
            interactive=interactive,
            prompt_for_missing=prompt_for_missing,
            display_candidates=interactive,
            subject_facts=subject_facts,
        )

    outcome = _run_with_chrome(client, lambda c: _do_lookup(c, name))
    # Nickname fallback: if no candidates (or none verified) and the
    # first name is a known nickname (e.g. Jim), retry with the
    # formal name (James); adopt the retry only when it improves
    # the outcome (candidates found, or a verified selection).
    if (not outcome.candidates or outcome.match_status == "selection_required") and name:
        try:
            from name_variants import split_name, name_variants

            parts = split_name(name)
            variants = name_variants(parts["first"], parts["last"])
            if len(variants) > 1:
                formal = variants[0]
                retry = _run_with_chrome(client, lambda c: _do_lookup(c, formal))
                adopt = bool(retry.candidates) and (
                    not outcome.candidates or retry.match_status == "selected"
                )
                if adopt:
                    outcome = retry
                    outcome.query_name = formal
                    outcome.name_variant_used = True
                    outcome.requested_name = name
                    outcome.searched_name = formal
        except Exception:
            pass
    return outcome


def lookup_address(
    address: str,
    *,
    citystatezip: str | None = None,
    headless: bool = False,
    real_chrome: bool = True,
    capture_dir: Path | str = Path("data/captures"),
    timeout_ms: int = 60000,
    manual_wait_seconds: int = 120,
    save_html: bool = True,
) -> AddressOutcome:
    """One-call public API for address lookups.

    Accepts an address string (with optional citystatezip), address slug,
    or full URL.

    Args:
        address: Address string to look up.
        citystatezip: Optional City, State, or ZIP code filter. Defaults to None.
        headless: Run browser headlessly. Defaults to False.
        real_chrome: Use installed Google Chrome binary. Defaults to True.
        capture_dir: Directory for storing output artifacts and browser profile.
            Defaults to Path("data/captures").
        timeout_ms: Navigation and selector timeout in milliseconds. Defaults to 60000.
        manual_wait_seconds: Wait time allowed for manual CAPTCHA completion. Defaults to 120.
        save_html: Dump raw HTML pages to capture directory. Defaults to True.

    Returns:
        AddressOutcome populated with residents, property details, tax history,
        neighbors, and validation.
    """
    client = TruePeopleSearch(
        capture_dir=Path(capture_dir),
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=timeout_ms,
        manual_wait_seconds=manual_wait_seconds,
        save_html=save_html,
    )
    return _run_with_chrome(
        client,
        lambda c: c.address_lookup(address, citystatezip=citystatezip),
    )


def lookup_phone(
    phone: str,
    *,
    auto_select_best: bool = False,
    list_only: bool = False,
    headless: bool = False,
    real_chrome: bool = True,
    capture_dir: Path | str = Path("data/captures"),
    timeout_ms: int = 60000,
    manual_wait_seconds: int = 120,
    save_html: bool = True,
) -> PhoneOutcome:
    """One-call public API for reverse phone lookups.

    Args:
        phone: 10-digit US phone number in any common format.
        auto_select_best: Automatically fetch detail for first associated candidate.
            Defaults to False.
        list_only: Return candidates without fetching detail page. Defaults to False.
        headless: Run browser headlessly. Defaults to False.
        real_chrome: Use installed Google Chrome binary. Defaults to True.
        capture_dir: Directory for storing output artifacts and browser profile.
            Defaults to Path("data/captures").
        timeout_ms: Navigation and selector timeout in milliseconds. Defaults to 60000.
        manual_wait_seconds: Wait time allowed for manual CAPTCHA completion. Defaults to 120.
        save_html: Dump raw HTML pages to capture directory. Defaults to True.

    Returns:
        PhoneOutcome populated with associated people and optional detail document.
    """
    client = TruePeopleSearch(
        capture_dir=Path(capture_dir),
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=timeout_ms,
        manual_wait_seconds=manual_wait_seconds,
        save_html=save_html,
    )
    return _run_with_chrome(
        client,
        lambda c: c.phone_lookup(
            phone,
            auto_select_best=auto_select_best,
            list_only=list_only,
        ),
    )


def lookup_email(
    email: str,
    *,
    auto_select_best: bool = False,
    list_only: bool = False,
    headless: bool = False,
    real_chrome: bool = True,
    capture_dir: Path | str = Path("data/captures"),
    timeout_ms: int = 60000,
    manual_wait_seconds: int = 120,
    save_html: bool = True,
) -> EmailOutcome:
    """One-call public API for reverse email lookups.

    Args:
        email: Email address to search for.
        auto_select_best: Automatically fetch detail for first associated candidate.
            Defaults to False.
        list_only: Return candidates without fetching detail page. Defaults to False.
        headless: Run browser headlessly. Defaults to False.
        real_chrome: Use installed Google Chrome binary. Defaults to True.
        capture_dir: Directory for storing output artifacts and browser profile.
            Defaults to Path("data/captures").
        timeout_ms: Navigation and selector timeout in milliseconds. Defaults to 60000.
        manual_wait_seconds: Wait time allowed for manual CAPTCHA completion. Defaults to 120.
        save_html: Dump raw HTML pages to capture directory. Defaults to True.

    Returns:
        EmailOutcome populated with associated people and optional detail document.
    """
    client = TruePeopleSearch(
        capture_dir=Path(capture_dir),
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=timeout_ms,
        manual_wait_seconds=manual_wait_seconds,
        save_html=save_html,
    )
    return _run_with_chrome(
        client,
        lambda c: c.email_lookup(
            email,
            auto_select_best=auto_select_best,
            list_only=list_only,
        ),
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    """CLI entry point for TruePeopleSearch scraper utility.

    Parses command-line arguments, initializes TruePeopleSearch client, executes
    the selected lookup mode (person, address, phone, or email), and outputs
    terminal summaries and structured JSON files.

    Returns:
        Integer exit status code (0 for success, 1 for lookup failure, 2 for
        invalid arguments, 130 for keyboard cancellation).
    """
    args = build_parser().parse_args()

    headless = bool(args.headless)
    real_chrome = not bool(args.bundled_browser)

    client = TruePeopleSearch(
        capture_dir=args.capture_dir,
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=args.timeout,
        manual_wait_seconds=args.manual_wait,
        save_html=True,
    )

    print(f"[*] headless:    {headless}")
    print(f"[*] real Chrome: {real_chrome}")
    print(f"[*] profile:     {client.profile_dir}")

    # ---------------- address mode ----------------
    if args.address:
        query_address = args.name
        citystatezip = args.city
        if not query_address:
            try:
                query_address = input("Address to search: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[!] address is required")
                return 130

        if not query_address:
            print("[!] address is required")
            return 2

        loc_str = f" / {citystatezip}" if citystatezip else ""
        print(f"[*] address lookup: {query_address}{loc_str}")

        try:
            outcome = client.address_lookup(query_address, citystatezip=citystatezip)
        except KeyboardInterrupt:
            print("\nCancelled.")
            return 130
        except Exception as exc:
            outcome = AddressOutcome(
                tool_name=client.TOOL_NAME,
                query_address=query_address,
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
            )

        outcome_path = save_address_outcome(outcome, args.capture_dir)
        print(f"[*] address JSON -> {outcome_path}")

        if not outcome.ok:
            print(f"[!] address lookup failed: {outcome.error}")
            return 1

        doc = outcome.structured_document or {}
        validation = outcome.validation or {}
        warnings = validation.get("warnings") or []

        print("    ----- parsed summary -----")
        addr = doc.get("address") or {}
        print(
            f"    address:    "
            f"{addr.get('street') or '?'}, "
            f"{addr.get('city') or '?'}, "
            f"{addr.get('state') or '?'} "
            f"{addr.get('zip') or '?'}"
        )
        prop = doc.get("property") or {}
        print(f"    bedrooms:   {prop.get('bedrooms')}")
        print(f"    bathrooms:  {prop.get('bathrooms')}")
        print(f"    sqft:       {prop.get('square_feet')}")
        print(f"    year built: {prop.get('year_built')}")
        print(f"    residents:  {len(outcome.residents)}")
        print(f"    neighbors:  {len(doc.get('neighbors', []))}")
        print(f"    faqs:       {len(doc.get('faqs', []))}")
        print(f"    complete:   {validation.get('complete', not warnings)}")

        if warnings:
            print("    parser warnings:")
            for warning in warnings:
                print(f"      - {warning}")

        return 0

    # ---------------- phone mode ----------------
    if args.phone:
        query_phone = args.name
        if not query_phone:
            try:
                query_phone = input("Phone number to search: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[!] phone number is required")
                return 130

        if not query_phone:
            print("[!] phone number is required")
            return 2

        print(f"[*] phone lookup: {query_phone}")

        try:
            outcome = client.phone_lookup(
                query_phone,
                auto_select_best=args.auto_best,
                list_only=args.list_only,
            )
        except KeyboardInterrupt:
            print("\nCancelled.")
            return 130
        except Exception as exc:
            outcome = PhoneOutcome(
                tool_name=client.TOOL_NAME,
                query_phone=query_phone,
                match_status="search_error",
                error=f"{type(exc).__name__}: {exc}",
            )

        outcome_path = save_phone_outcome(outcome, args.capture_dir)
        print(f"[*] phone JSON -> {outcome_path}")

        if outcome.match_status in {"invalid_input", "detail_error", "search_error"}:
            print(f"[!] phone lookup failed: {outcome.error}")
            return 1

        print(f"    navigation status: {outcome.search_http_status}")
        print(f"    results URL:       {outcome.search_url}")
        print(f"    candidates:        {len(outcome.candidates)}")
        for candidate in outcome.candidates:
            print(
                f"      - {candidate.name} "
                f"(age {candidate.age}, "
                f"{candidate.current_city}, {candidate.current_state})"
            )

        person = outcome.person
        if isinstance(person, dict):
            print("    ----- selected person -----")
            print(f"    name:       {person.get('name')}")
            print(f"    age:        {person.get('age')}")
            print(f"    phones:     {len(person.get('phones', []))}")
            print(f"    emails:     {len(person.get('emails', []))}")
            print(
                f"    addresses:  "
                f"{len(person.get('previous_addresses', [])) + (1 if person.get('current_address') else 0)}"
            )
            print(f"    relatives:  {len(person.get('possible_relatives', []))}")
            print(f"    associates: {len(person.get('possible_associates', []))}")

        return 0

    # ---------------- email mode ----------------
    if args.email:
        query_email = args.name
        if not query_email:
            try:
                query_email = input("Email address to search: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[!] email address is required")
                return 130

        if not query_email:
            print("[!] email address is required")
            return 2

        print(f"[*] email lookup: {query_email}")

        try:
            outcome = client.email_lookup(
                query_email,
                auto_select_best=args.auto_best,
                list_only=args.list_only,
            )
        except KeyboardInterrupt:
            print("\nCancelled.")
            return 130
        except Exception as exc:
            outcome = EmailOutcome(
                tool_name=client.TOOL_NAME,
                query_email=query_email,
                match_status="search_error",
                error=f"{type(exc).__name__}: {exc}",
            )

        outcome_path = save_email_outcome(outcome, args.capture_dir)
        print(f"[*] email JSON -> {outcome_path}")

        if outcome.match_status in {"invalid_input", "detail_error", "search_error"}:
            print(f"[!] email lookup failed: {outcome.error}")
            return 1

        print(f"    navigation status: {outcome.search_http_status}")
        print(f"    results URL:       {outcome.search_url}")
        print(f"    candidates:        {len(outcome.candidates)}")
        for candidate in outcome.candidates:
            print(
                f"      - {candidate.name} "
                f"(age {candidate.age}, "
                f"{candidate.current_city}, {candidate.current_state})"
            )

        person = outcome.person
        if isinstance(person, dict):
            print("    ----- selected person -----")
            print(f"    name:       {person.get('name')}")
            print(f"    age:        {person.get('age')}")
            print(f"    phones:     {len(person.get('phones', []))}")
            print(f"    emails:     {len(person.get('emails', []))}")
            print(
                f"    addresses:  "
                f"{len(person.get('previous_addresses', [])) + (1 if person.get('current_address') else 0)}"
            )
            print(f"    relatives:  {len(person.get('possible_relatives', []))}")
            print(f"    associates: {len(person.get('possible_associates', []))}")

        return 0

    # ---------------- person mode ----------------
    name = args.name
    city = args.city

    if not name:
        try:
            name, city = prompt_search_inputs(name, city)
        except (KeyboardInterrupt, RuntimeError) as exc:
            print(f"\n[!] {exc}")
            return 130

    print(f"[*] querying TPS for: {name}" + (f" / {city}" if city else ""))

    try:
        outcome = client.lookup(
            name,
            citystatezip=city,
            query_age=args.age,
            pick=args.pick,
            auto_select_best=args.auto_best,
            interactive=not args.no_interactive
            and not args.auto_best
            and args.pick is None,
            display_candidates=True,
            list_only=args.list_only,
        )
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130
    except Exception as exc:
        outcome = LookupOutcome(
            tool_name=client.TOOL_NAME,
            query_name=name,
            query_location=city,
            match_status="search_error",
            selection_method="none",
            error=f"{type(exc).__name__}: {exc}",
        )
        path = save_lookup_outcome(outcome, args.capture_dir)
        print(f"[!] search failed: {outcome.error}")
        print(f"[*] lookup outcome -> {path}")
        return 1

    print(f"    navigation status: {outcome.search_http_status}")
    print(f"    results URL:       {outcome.search_url}")

    candidate_path = args.capture_dir / f"{safe_name(name)}_candidates.json"
    candidate_path.write_text(
        json.dumps(
            [asdict(candidate) for candidate in outcome.candidates],
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"[*] candidates JSON -> {candidate_path}")

    if args.auto_best and outcome.selected_candidate is not None:
        selected_score = next(
            (
                item
                for item in outcome.candidate_scores
                if item.index == outcome.selected_index
            ),
            None,
        )
        if selected_score:
            print(
                f"[*] auto-best selected [{selected_score.index}] "
                f"{selected_score.candidate.name} "
                f"(score {selected_score.score})"
            )
            if selected_score.reasons:
                print("    reasons: " + "; ".join(selected_score.reasons))

    if outcome.match_status == "no_candidates":
        print("[=] No candidates were returned by the visible TPS results page.")

    elif outcome.match_status == "no_match":
        print(
            "[=] Candidates were returned, but none were identified "
            "as the correct person."
        )

    elif outcome.match_status == "selection_required":
        print("[=] Candidate selection is required; no person was selected.")

    elif outcome.match_status == "cancelled":
        print("[=] Candidate selection was cancelled.")

    elif outcome.match_status == "detail_error":
        print(f"[!] detail error: {outcome.error}")

    structured_document = outcome.structured_document

    if structured_document:
        structured_path = args.capture_dir / f"{safe_name(name)}_detail.json"
        structured_path.write_text(
            json.dumps(structured_document, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"[*] structured JSON -> {structured_path}")

    outcome_path = save_lookup_outcome(outcome, args.capture_dir)
    print(f"[*] lookup outcome -> {outcome_path}")

    person = outcome.person
    if isinstance(person, dict):
        validation = outcome.validation or {}
        warnings = validation.get("warnings") or []

        print("    ----- parsed summary -----")
        print(f"    name:       {person.get('name')}")
        print(f"    age:        {person.get('age')}")
        print(f"    aliases:    {len(person.get('aliases', []))}")
        print(f"    phones:     {len(person.get('phones', []))}")
        print(f"    emails:     {len(person.get('emails', []))}")
        print(
            f"    addresses:  "
            f"{len(person.get('previous_addresses', [])) + (1 if person.get('current_address') else 0)}"
        )
        print(f"    relatives:  {len(person.get('possible_relatives', []))}")
        print(f"    associates: {len(person.get('possible_associates', []))}")
        print(
            f"    parser:     "
            f"{(structured_document or {}).get('source', {}).get('parser', 'unknown')}"
        )
        print(f"    complete:   {validation.get('complete', not warnings)}")

        if warnings:
            print("    parser warnings:")
            for warning in warnings:
                print(f"      - {warning}")

    if outcome.match_status in {
        "no_candidates",
        "no_match",
        "selection_required",
        "cancelled",
        "list_only",
        "selected",
    }:
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
