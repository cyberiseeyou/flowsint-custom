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

Surname variants (Track J, 2026-12-07): a subject's licenses may
sit under a maiden, married, or former surname. When
``subject_facts`` carries surname variants, the search runs once
per surname form (primary first), pools the licenses, dedupes by
license ID, and annotates each record with the surname that
produced it (``searched_surname`` / ``variant_source``).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
from lxml import html as lxml_html

try:  # Surname-variant forms + nickname equivalence (host scrapers).
    import person_verification as pv
except ImportError:  # pragma: no cover - standalone mlpl use
    pv = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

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
    # Surname-variant provenance (Track J): which searched surname
    # form produced this record, and any other forms that also
    # surfaced it (filled in when pooled results dedupe).
    searched_surname: str = ""
    variant_source: str = ""
    also_found_via: list[str] = field(default_factory=list)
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
            "searched_surname": self.searched_surname,
            "variant_source": self.variant_source,
            "also_found_via": list(self.also_found_via),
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


def _first_agrees(applicant_first: str, subject_first: str | None) -> bool:
    """First-name agreement: exact or nickname-equivalent.

    Nickname equivalence ("Kenny" ~ "Kenneth") uses the shared
    nickname map when person_verification is importable; without
    it, agreement is exact (the pre-Track-J behavior).
    """
    if not subject_first:
        return True
    a = (applicant_first or "").strip().casefold()
    b = subject_first.strip().casefold()
    if not a or not b:
        return False
    if a == b:
        return True
    nicknames = getattr(pv, "NICKNAME_TO_FORMAL", {}) if pv else {}
    formal_a = str(nicknames.get(a) or a).casefold()
    formal_b = str(nicknames.get(b) or b).casefold()
    return formal_a == formal_b


def _name_matches(
    applicant: str, last_name: str, first_name: str | None
) -> bool:
    """Check whether one applicant matches the searched name.

    Args:
        applicant: Applicant name as shown in MLPL results.
        last_name: Searched last name.
        first_name: Searched first name, or None to ignore it.

    Returns:
        True when the last names match (and the first names agree,
        when a first name was given).
    """
    last, first = _split_applicant(applicant)
    if last.casefold() != (last_name or "").casefold():
        return False
    return _first_agrees(first, first_name)


def _surname_forms(
    first_name: str | None,
    last_name: str,
    subject_facts: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Ordered surname forms to search: primary first, then variants.

    Delegates to ``pv.search_name_forms`` when person_verification
    is available; otherwise (standalone use) only the primary
    surname is searched, exactly as before Track J.
    """
    if pv is not None:
        return pv.search_name_forms(
            first_name or "", last_name or "", subject_facts
        )
    if subject_facts:
        logger.warning(
            "person_verification unavailable; surname variants in "
            "subject_facts cannot be searched"
        )
    return [{
        "first": (first_name or "").strip(),
        "last": (last_name or "").strip(),
        "full_name": f"{first_name or ''} {last_name or ''}".strip(),
        "surname": (last_name or "").strip(),
        "source": "primary",
        "source_url": "",
        "is_primary": True,
    }]


def searched_names_for(
    first_name: str | None,
    last_name: str,
    subject_facts: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The ``searched_names`` annotation for a license search.

    Host endpoints include this in their result dict so the
    enricher (and the investigator) can see every surname form
    that was searched, primary first.
    """
    return [
        {
            "surname": form["surname"],
            "full_name": form["full_name"],
            "source": form["source"],
        }
        for form in _surname_forms(first_name, last_name, subject_facts)
    ]


def _applicant_matches_form(
    applicant: str, form: dict[str, Any], first_name: str | None
) -> bool:
    """True when an applicant matches one searched surname form."""
    last, first = _split_applicant(applicant)
    if last.casefold() != str(form.get("surname") or "").casefold():
        return False
    subject_first = form.get("first") or first_name
    return _first_agrees(first, subject_first or None)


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


def subject_applicant(
    record: MarriageRecord,
    last_name: str,
    first_name: str | None,
    subject_facts: dict[str, Any] | None = None,
) -> str | None:
    """Return the applicant who is the subject, or None.

    Variant-aware (Track J): the subject may appear under any
    known surname form — the primary surname, a surname variant
    from ``subject_facts``, or the surname whose search produced
    this record (``record.searched_surname``). An applicant is
    the subject when their surname matches one of those forms
    AND their first name agrees with the subject's. A
    primary-surname match outranks a variant match when both
    applicants somehow qualify.
    """
    forms = _surname_forms(first_name, last_name, subject_facts)
    searched = (record.searched_surname or "").strip()
    if searched and all(
        searched.casefold() != str(f.get("surname") or "").casefold()
        for f in forms
    ):
        forms.append({
            "first": (first_name or "").strip(),
            "last": searched,
            "full_name": f"{first_name or ''} {searched}".strip(),
            "surname": searched,
            "source": record.variant_source or "searched_surname",
            "source_url": "",
            "is_primary": False,
        })
    applicants = [record.applicant1, record.applicant2]
    best: tuple[int, str] | None = None
    for applicant in applicants:
        if not applicant:
            continue
        for rank, form in enumerate(forms):
            if _applicant_matches_form(applicant, form, first_name):
                score = 100 - rank
                if best is None or score > best[0]:
                    best = (score, applicant)
                break
    return best[1] if best else None


def record_spouse(
    record: MarriageRecord,
    last_name: str,
    first_name: str | None,
    subject_facts: dict[str, Any] | None = None,
) -> str | None:
    """Return the other applicant on a license (the subject's spouse).

    Args:
        record: A marriage license record.
        last_name: The subject's primary last name.
        first_name: The subject's first name, or None.
        subject_facts: Optional subject facts carrying surname
            variants; the subject is identified under EITHER
            surname (see :func:`subject_applicant`).

    Returns:
        The raw applicant name of the spouse, or None when neither
        applicant matches the subject (should not happen — search
        results are filtered — but a changed page layout could
        produce it).
    """
    subject = subject_applicant(record, last_name, first_name, subject_facts)
    if subject is None:
        return None
    applicants = [record.applicant1, record.applicant2]
    subject_idx = applicants.index(subject)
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


def _search_one_form(
    client: httpx.Client,
    form: dict[str, Any],
    first_name: str | None,
    *,
    year_from: str | None,
    year_to: str | None,
    county: str | None,
    max_results: int,
) -> list[MarriageRecord]:
    """Run one MLPL search for a single surname form.

    Each surname form needs its own form POST: the criteria live
    in the server-side session, so the GET-form → POST → paged
    Results flow repeats per form inside the shared client
    session. Rows are filtered to this form (an applicant with
    the form's surname whose first name agrees) and annotated
    with ``searched_surname`` / ``variant_source``.
    """
    surname = str(form.get("surname") or "").strip()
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
    form_el = form_tree.xpath("//form")[0] if form_tree.xpath("//form") else None
    action = (form_el.get("action") if form_el is not None else None) or "/mlpl/"
    post_url = httpx.URL(SEARCH_URL).join(action)
    payload: dict[str, str] = {}
    for hidden in form_tree.xpath("//form//input[@type='hidden']"):
        name = hidden.get("name")
        if name:
            payload[name] = hidden.get("value") or ""
    payload["GroomNameLast"] = surname
    payload["GroomNameFirst"] = (form.get("first") or first_name or "").strip()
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
            if _applicant_matches_form(
                record.applicant1, form, first_name
            ) or _applicant_matches_form(record.applicant2, form, first_name):
                record.searched_surname = surname
                record.variant_source = str(form.get("source") or "")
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
    return records


def _record_pool_key(record: MarriageRecord) -> str:
    """Dedupe identity for pooled licenses: LicenseID, else content."""
    if record.license_id:
        return f"id:{record.license_id}"
    if record.license_number:
        return f"num:{record.license_number}"
    return (
        f"content:{record.applicant1}|{record.applicant2}|"
        f"{record.marriage_date or ''}"
    )


def _pool_records(
    per_form: list[list[MarriageRecord]], max_results: int
) -> list[MarriageRecord]:
    """Pool per-form results: dedupe, interleave, cap.

    The same license can surface under two surname searches
    (e.g. the subject's maiden name is the spouse's surname on
    the record). The first form to surface it wins the
    ``searched_surname`` annotation; later forms are kept in
    ``also_found_via``. Records interleave by rank within their
    form (primary rank 0, variant rank 0, primary rank 1, ...)
    so a prolific primary search cannot starve variant results
    out of the ``max_results`` cap.
    """
    seen: dict[str, MarriageRecord] = {}
    pooled: list[MarriageRecord] = []
    max_rank = max((len(records) for records in per_form), default=0)
    for rank in range(max_rank):
        for records in per_form:
            if rank >= len(records):
                continue
            record = records[rank]
            key = _record_pool_key(record)
            existing = seen.get(key)
            if existing is None:
                seen[key] = record
                pooled.append(record)
                if len(pooled) >= max_results:
                    return pooled
                continue
            via = record.searched_surname
            if via and via != existing.searched_surname:
                if via not in existing.also_found_via:
                    existing.also_found_via.append(via)
    return pooled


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
    subject_facts: dict[str, Any] | None = None,
) -> list[MarriageRecord]:
    """Search MLPL marriage licenses by applicant name.

    Searches by last name (the site matches either applicant) and
    filters rows client-side to those matching the name. With
    ``subject_facts`` carrying surname variants (Track J), every
    surname form is searched — primary first — and the licenses
    are pooled, deduped by LicenseID, and annotated with
    ``searched_surname`` / ``variant_source``. Without variants
    the behavior is the original single-surname search.
    Optionally enriches each kept row from its detail page
    (license number, book/page, officiant) — detail failures
    never drop the row.

    Args:
        last_name: Applicant last name (required by the site).
        first_name: Applicant first name, or None to ignore it.
        year_from: Marriage year range start, or None.
        year_to: Marriage year range end, or None.
        county: County option value, or None for all counties.
        max_results: Maximum records to return (pooled cap).
        fetch_detail: Fetch each kept row's detail page for the
            license number, book/page and officiant.
        timeout: HTTP timeout in seconds.
        subject_facts: Optional subject-facts dict; surname
            variants in it widen the search to every known
            surname form.

    Returns:
        List of MarriageRecord objects (possibly empty — an honest
        no-match, not an error).

    Raises:
        MLPLError: The site could not be reached or its pages could
            not be parsed. A failure on any surname form raises:
            the source was not fully checked, so the run must not
            read as a clean no-match.
    """
    last_name = (last_name or "").strip()
    if not last_name:
        raise MLPLError("a last name is required to search MLPL")
    forms = _surname_forms(first_name, last_name, subject_facts)

    with httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
        timeout=timeout,
    ) as client:
        per_form: list[list[MarriageRecord]] = []
        for form in forms:
            per_form.append(
                _search_one_form(
                    client,
                    form,
                    first_name,
                    year_from=year_from,
                    year_to=year_to,
                    county=county,
                    max_results=max_results,
                )
            )
        records = _pool_records(per_form, max_results)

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
