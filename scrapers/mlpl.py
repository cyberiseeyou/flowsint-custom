#!/usr/bin/env python3
"""Indiana Marriage License Public Lookup (MLPL) client.

Free public records at https://public.courts.in.gov/mlpl/Search/ —
marriage licenses recorded in Indiana, 1993-present, all 92 counties.
No login, no CAPTCHA observed (verified live 2026-11-25).

How the site works (verified 2026-11-25):

- The search is a form POST to ``/mlpl/Search/Results``. Criteria live
  in the server-side session: a bare GET to Results cannot start a
  search (it replays whatever was POSTed last in that session). So the
  flow is: GET ``/mlpl/Search/`` (keep cookies, parse hidden form
  fields), POST the search, then GET Results in the same session.
- Results page: 10 rows per page by default, ``PageSize`` up to 100,
  pagination via ``?PageIndex=N&PageSize=100``. Columns: Applicant 1,
  Applicant 2, Marriage Date, Issuing County, view link.
- Detail page: ``/mlpl/Search/Detail?LicenseID=<id>``. NOTE: the view
  link's raw href says ``?ID=<id>`` but that fails with an ASP.NET
  error; ``LicenseID=`` is required. Detail fields: marriage date,
  license number (often UNAVAILABLE), county, book/page (often blank),
  both applicants, officiant.
- The surname search matches either applicant regardless of which name
  field it is entered in, so this client searches by last name only
  and filters rows client-side (either applicant's last name must
  match, and either applicant's first name when one is given).

Pure HTTP (httpx + lxml.html). No browser, no cookies beyond the
session the site itself sets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import httpx
from lxml import html as lxml_html

BASE_URL = "https://public.courts.in.gov/mlpl"
SEARCH_URL = f"{BASE_URL}/Search/"
RESULTS_URL = f"{BASE_URL}/Search/Results"
DETAIL_URL = f"{BASE_URL}/Search/Detail"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


class MLPLError(Exception):
    """The MLPL lookup failed (network, HTTP error, or page changed)."""


@dataclass
class MarriageRecord:
    """One marriage license row (results page, enriched from detail)."""

    license_id: str
    applicant1: str
    applicant2: str
    marriage_date: str | None = None
    county: str | None = None
    license_number: str | None = None
    book: str | None = None
    page: str | None = None
    officiant: str | None = None
    detail_url: str = field(init=False)

    def __post_init__(self) -> None:
        self.detail_url = f"{DETAIL_URL}?LicenseID={self.license_id}"

    def to_dict(self) -> dict[str, Any]:
        """Convert the record into a JSON-serializable dictionary."""
        return {
            "license_id": self.license_id,
            "applicant1": self.applicant1,
            "applicant2": self.applicant2,
            "marriage_date": self.marriage_date,
            "county": self.county,
            "license_number": self.license_number,
            "book": self.book,
            "page": self.page,
            "officiant": self.officiant,
            "detail_url": self.detail_url,
            "record_url": self.detail_url,
        }


def _split_applicant(name: str) -> tuple[str, str]:
    """Split a 'LAST, FIRST M.' applicant name into (last, first).

    Args:
        name: Applicant name as shown in MLPL results.

    Returns:
        Tuple of (last name, first name), either possibly empty.
    """
    if "," in name:
        last, rest = name.split(",", 1)
        first = rest.strip().split()[0] if rest.strip() else ""
        return last.strip(), first.strip()
    parts = name.strip().split()
    if not parts:
        return "", ""
    return parts[-1], parts[0]


def _name_matches(
    applicant: str, last_name: str, first_name: str | None
) -> bool:
    """Check whether one applicant matches the searched name.

    Args:
        applicant: Applicant name as shown in MLPL results.
        last_name: Searched last name.
        first_name: Searched first name, or None to ignore it.

    Returns:
        True when the last names match (and the first names match,
        when a first name was given).
    """
    last, first = _split_applicant(applicant)
    if last.casefold() != last_name.casefold():
        return False
    if first_name and first.casefold() != first_name.casefold():
        return False
    return True


def _parse_results_page(page_html: str) -> tuple[list[MarriageRecord], int]:
    """Parse one MLPL results page.

    The results table is found by its rows, not its headers: a
    results row has at least four cells, a MM/DD/YYYY date in the
    third cell, and a detail link (``?ID=<n>`` or ``?LicenseID=<n>``)
    in the row. The header row (when present) is skipped because its
    date cell is not a date.

    Args:
        page_html: HTML of the Results page.

    Returns:
        Tuple of (records on this page, total result count reported
        by the page header, or -1 when the header could not be read).
    """
    tree = lxml_html.fromstring(page_html)
    total = -1
    header = tree.xpath(
        "//*[contains(normalize-space(.), 'Records 1 - ')]"
    )
    if header:
        match = re.search(
            r"of\s+([\d,]+)", header[0].text_content()
        )
        if match:
            total = int(match.group(1).replace(",", ""))

    date_re = re.compile(r"^\d{2}/\d{2}/\d{4}$")
    records: list[MarriageRecord] = []
    for table in tree.xpath("//table"):
        for row in table.xpath(".//tr[td]"):
            cells = row.xpath("./td")
            if len(cells) < 4:
                continue
            marriage_date = cells[2].text_content().strip()
            if not date_re.match(marriage_date):
                continue
            applicant1 = cells[0].text_content().strip()
            applicant2 = cells[1].text_content().strip()
            county = cells[3].text_content().strip() or None
            license_id = None
            for link in row.xpath(".//a[@href]"):
                href = link.get("href") or ""
                match = re.search(r"[?&](?:LicenseID|ID)=(\d+)", href)
                if match:
                    license_id = match.group(1)
                    break
            if not license_id or not (applicant1 or applicant2):
                continue
            records.append(
                MarriageRecord(
                    license_id=license_id,
                    applicant1=applicant1,
                    applicant2=applicant2,
                    marriage_date=marriage_date,
                    county=county,
                )
            )
        if records:
            break

    if not records and total == -1:
        raise MLPLError(
            "could not parse the MLPL results page (no results table "
            "found — the page layout may have changed)"
        )
    return records, total


def _parse_detail_page(page_html: str, license_id: str) -> dict[str, str | None]:
    """Parse one MLPL detail page for its extra fields.

    Args:
        page_html: HTML of the Detail page.
        license_id: License ID the page was fetched for.

    Returns:
        Dict of the detail-only fields (license_number, book, page,
        officiant, plus marriage_date/county/applicants when found).
        Missing fields are None; this never raises on a changed
        layout — it just returns what it could find.
    """
    tree = lxml_html.fromstring(page_html)
    text = tree.text_content()
    flat = re.sub(r"\s+", " ", text)

    def _field(label: str) -> str | None:
        match = re.search(
            rf"{re.escape(label)}\s*:?\s*([^:]+?)(?=\s*(?:Marriage Date|County Issued|Book|Page|Applicant 1|Applicant 2|Official Title|Clerk of|Marriage License No|Back to|Return to|Print)\s*:?|$)",
            flat,
        )
        if not match:
            return None
        value = match.group(1).strip()
        return value or None

    detail: dict[str, str | None] = {"license_id": license_id}
    number = _field("Marriage License No")
    if number and number.upper() != "UNAVAILABLE":
        detail["license_number"] = number
    detail["book"] = _field("Book")
    detail["page"] = _field("Page")
    detail["officiant"] = _field("Official Title")
    return detail


def record_spouse(
    record: MarriageRecord,
    last_name: str,
    first_name: str | None,
) -> str | None:
    """Return the other applicant on a license (the subject's spouse).

    Args:
        record: A marriage license record.
        last_name: The subject's last name.
        first_name: The subject's first name, or None.

    Returns:
        The raw applicant name of the spouse, or None when neither
        applicant matches the subject (should not happen — search
        results are filtered — but a changed page layout could
        produce it).
    """
    applicants = [record.applicant1, record.applicant2]
    subject_idx = None
    for idx, applicant in enumerate(applicants):
        if _name_matches(applicant, last_name, first_name):
            subject_idx = idx
            break
    if subject_idx is None:
        return None
    return applicants[1 - subject_idx]


def fetch_record(
    direct_url: str | None = None,
    license_id: str | None = None,
    *,
    timeout: float = 30.0,
) -> MarriageRecord:
    """Fetch one license record directly by URL or LicenseID.

    Direct-fetch path (Track I1): no search session is started;
    the detail page is fetched and parsed. Applicants and the
    marriage date are read from the detail page labels when
    present. The caller still name-matches the record against
    the subject before trusting it.

    Raises:
        MLPLError: No LicenseID could be determined, or the
            detail page could not be fetched.
    """
    resolved_id = (license_id or "").strip()
    if not resolved_id and direct_url:
        match = re.search(r"[?&](?:LicenseID|ID)=(\d+)", direct_url)
        if match:
            resolved_id = match.group(1)
    if not resolved_id:
        raise MLPLError("no LicenseID in direct_url; cannot direct-fetch")
    with httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
        timeout=timeout,
    ) as client:
        try:
            resp = client.get(DETAIL_URL, params={"LicenseID": resolved_id})
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise MLPLError(f"MLPL detail fetch failed: {exc}") from exc
    detail = _parse_detail_page(resp.text, resolved_id)
    tree = lxml_html.fromstring(resp.text)
    flat = re.sub(r"\s+", " ", tree.text_content())

    def _field(label: str) -> str | None:
        match = re.search(
            rf"{re.escape(label)}\s*:?\s*([^:]+?)(?=\s*(?:Marriage Date|County Issued|Book|Page|Applicant 1|Applicant 2|Official Title|Clerk of|Marriage License No|Back to|Return to|Print)\s*:?|$)",
            flat,
        )
        if not match:
            return None
        value = match.group(1).strip()
        return value or None

    date_match = re.search(r"Marriage Date\s*:?\s*(\d{2}/\d{2}/\d{4})", flat)
    return MarriageRecord(
        license_id=resolved_id,
        applicant1=_field("Applicant 1") or "",
        applicant2=_field("Applicant 2") or "",
        marriage_date=date_match.group(1) if date_match else None,
        county=_field("County Issued"),
        license_number=detail.get("license_number"),
        book=detail.get("book"),
        page=detail.get("page"),
        officiant=detail.get("officiant"),
    )


def search_licenses(
    last_name: str,
    first_name: str | None = None,
    *,
    year_from: str | None = None,
    year_to: str | None = None,
    county: str | None = None,
    max_results: int = 20,
    fetch_detail: bool = True,
    timeout: float = 30.0,
) -> list[MarriageRecord]:
    """Search MLPL marriage licenses by applicant name.

    Searches by last name (the site matches either applicant) and
    filters rows client-side to those matching the name. Optionally
    enriches each kept row from its detail page (license number,
    book/page, officiant) — detail failures never drop the row.

    Args:
        last_name: Applicant last name (required by the site).
        first_name: Applicant first name, or None to ignore it.
        year_from: Marriage year range start, or None.
        year_to: Marriage year range end, or None.
        county: County option value, or None for all counties.
        max_results: Maximum records to return.
        fetch_detail: Fetch each kept row's detail page for the
            license number, book/page and officiant.
        timeout: HTTP timeout in seconds.

    Returns:
        List of MarriageRecord objects (possibly empty — an honest
        no-match, not an error).

    Raises:
        MLPLError: The site could not be reached or its pages could
            not be parsed.
    """
    last_name = (last_name or "").strip()
    if not last_name:
        raise MLPLError("a last name is required to search MLPL")

    with httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
        timeout=timeout,
    ) as client:
        try:
            form_resp = client.get(SEARCH_URL)
            form_resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise MLPLError(f"MLPL search page fetch failed: {exc}") from exc

        # Hidden form fields (e.g. anti-forgery token) must round-trip.
        # The form's own action is the POST target: the search page's
        # form posts to /mlpl/ (not to /mlpl/Search/Results) and the
        # server redirects to Results. Posting to Results directly
        # does not start a search.
        form_tree = lxml_html.fromstring(form_resp.text)
        form = form_tree.xpath("//form")[0] if form_tree.xpath("//form") else None
        action = (form.get("action") if form is not None else None) or "/mlpl/"
        post_url = httpx.URL(SEARCH_URL).join(action)
        payload: dict[str, str] = {}
        for hidden in form_tree.xpath("//form//input[@type='hidden']"):
            name = hidden.get("name")
            if name:
                payload[name] = hidden.get("value") or ""
        payload["GroomNameLast"] = last_name
        payload["GroomNameFirst"] = (first_name or "").strip()
        payload["BrideNameLast"] = ""
        payload["BrideNameFirst"] = ""
        payload["MarriageYearFrom"] = (year_from or "").strip()
        payload["MarriageYearTo"] = (year_to or "").strip()
        if county:
            payload["County"] = county

        try:
            resp = client.post(post_url, data=payload)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise MLPLError(f"MLPL search POST failed: {exc}") from exc

        records: list[MarriageRecord] = []
        # The POST response carries only the default 10 rows per page,
        # so re-fetch from page 1 with PageSize=100 and page forward.
        # The POST established the criteria in the server-side session;
        # these GETs replay it.
        page_index = 1
        total = -1
        while len(records) < max_results:
            try:
                page_resp = client.get(
                    RESULTS_URL,
                    params={"PageIndex": page_index, "PageSize": 100},
                )
                page_resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise MLPLError(
                    f"MLPL results page {page_index} fetch failed: {exc}"
                ) from exc
            page_records, total = _parse_results_page(page_resp.text)
            for record in page_records:
                if _name_matches(
                    record.applicant1, last_name, first_name
                ) or _name_matches(record.applicant2, last_name, first_name):
                    records.append(record)
                    if len(records) >= max_results:
                        break
            if not page_records:
                break
            if total != -1 and page_index * 100 >= total:
                break
            if len(page_records) < 100:
                break
            page_index += 1

        if fetch_detail:
            for record in records:
                try:
                    detail_resp = client.get(
                        DETAIL_URL, params={"LicenseID": record.license_id}
                    )
                    detail_resp.raise_for_status()
                    detail = _parse_detail_page(
                        detail_resp.text, record.license_id
                    )
                    record.license_number = detail.get("license_number")
                    record.book = detail.get("book")
                    record.page = detail.get("page")
                    record.officiant = detail.get("officiant")
                except (httpx.HTTPError, ValueError):
                    continue

    return records
