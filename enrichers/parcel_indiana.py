"""Indiana statewide parcel/assessor sources beyond Beacon Schneider.

Two official, cost-free, no-registration sources, used together so
neither is a single point of failure and each corroborates the
other where their fields overlap:

1. IGIO / IndianaMap "Parcel Boundaries of Indiana 2025"
   (Indiana Geographic Information Office, GIS Data Harvest).
   Public ArcGIS FeatureServer REST query, no key or sign-in.
   Address -> parcel_id/state_parcel_id/local_id, situs address,
   DLGF property class code, taxing units, centroid, county, and
   ``loaddate`` (the harvest load date for that county, used as
   the source-reported date). It carries NO owner names and NO
   assessed values. Terms: the layer is published for public
   access/download; IGIO requests (does not require) credit to
   the Indiana GIS Data Harvest Program, and warns parcel maps
   are not surveys. Note: the sibling ``..._Current`` service
   answered ``499 Token Required`` when probed 2026-12-15, so
   the dated 2025 service is pinned and a token/error response
   fails closed with a named cause instead of guessing.
2. Indiana DLGF Assessment Search
   (assessment.dlgf.in.gov). Statewide assessed-value search
   over all 92 counties by owner name, street address, or parcel
   number; free, no login; DLGF states the data is public record
   compiled from county submissions (formats vary by county).
   Result rows carry parcel (18-digit), owner, situs address,
   city, zip, and a Details link; the detail page adds owner
   mailing address, legal description, property class code,
   Date Transferred to Owner, assessed land/improvements/
   total, and appraisal date. Verified live 2026-12-15 from
   the Kali host against known Terre Haute ground truth
   (street and owner searches; dashed parcel search returned
   no rows, the 18-digit form is the search key). The same
   searches from another egress redirected to the site's
   generic error page, so callers must treat a DLGF failure
   as a named partial cause, never as "no record".

Full sale/transfer history is deliberately NOT sourced here:
the DLGF Sales Disclosure search requires a captcha (not
bypassed), and Beacon already parses transfer history for
counties on its portals. The DLGF detail page's single
"Date Transferred to Owner" is captured as ``transfer_date``. This module extends Beacon with statewide coverage
and an independent official corroboration path; it does not
duplicate Beacon's county-portal report.

All parsing is deterministic (no LLM): ArcGIS JSON attributes
and DLGF HTML tables are mapped through explicit header/field
synonyms, and anything unrecognized is preserved verbatim in
``raw_fields`` rather than dropped or guessed at.
"""

from __future__ import annotations

import hashlib
import html as _html
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

# Source identifiers. Both contain tier-1 markers ("parcel" /
# "assessor") for address_verdict.classify_source_tier, so a
# dated observation from either counts as official-record
# evidence, distinct from people-search aggregators.
SOURCE_IGIO = "indiana_parcel_assessor_igio"
SOURCE_DLGF = "indiana_assessor_dlgf"

IGIO_SERVICE_URL = (
    "https://gisdata.in.gov/server/rest/services/Hosted/"
    "Parcel_Boundaries_of_Indiana_2025/FeatureServer/0"
)
IGIO_CREDIT = (
    "Indiana GIS Data Harvest Program, Indiana Geographic "
    "Information Office (IGIO); parcel boundaries maintained "
    "by Indiana county agencies. Not a survey."
)
DLGF_SEARCH_URL = (
    "https://assessment.dlgf.in.gov/assessment/AssessmentSearch.aspx"
)

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# DLGF county dropdown values (assessment search form, probed
# 2026-12-15). Indiana county numbers: Vigo = 84, which is also
# the first parcel-id segment and IGIO county_id.
COUNTY_CODES: Dict[str, str] = {
    "adams": "1", "allen": "2", "bartholomew": "3", "benton": "4",
    "blackford": "5", "boone": "6", "brown": "7", "carroll": "8",
    "cass": "9", "clark": "10", "clay": "11", "clinton": "12",
    "crawford": "13", "daviess": "14", "dearborn": "15",
    "decatur": "16", "dekalb": "17", "delaware": "18",
    "dubois": "19", "elkhart": "20", "fayette": "21", "floyd": "22",
    "fountain": "23", "franklin": "24", "fulton": "25",
    "gibson": "26", "grant": "27", "greene": "28", "hamilton": "29",
    "hancock": "30", "harrison": "31", "hendricks": "32",
    "henry": "33", "howard": "34", "huntington": "35",
    "jackson": "36", "jasper": "37", "jay": "38", "jefferson": "39",
    "jennings": "40", "johnson": "41", "knox": "42",
    "kosciusko": "43", "lagrange": "44", "lake": "45",
    "laporte": "46", "lawrence": "47", "madison": "48",
    "marion": "49", "marshall": "50", "martin": "51", "miami": "52",
    "monroe": "53", "montgomery": "54", "morgan": "55",
    "newton": "56", "noble": "57", "ohio": "58", "orange": "59",
    "owen": "60", "parke": "61", "perry": "62", "pike": "63",
    "porter": "64", "posey": "65", "pulaski": "66", "putnam": "67",
    "randolph": "68", "ripley": "69", "rush": "70",
    "st. joseph": "71", "st joseph": "71", "saint joseph": "71",
    "scott": "72", "shelby": "73", "spencer": "74", "starke": "75",
    "steuben": "76", "sullivan": "77", "switzerland": "78",
    "tippecanoe": "79", "tipton": "80", "union": "81",
    "vanderburgh": "82", "vermillion": "83", "vigo": "84",
    "wabash": "85", "warren": "86", "warrick": "87",
    "washington": "88", "wayne": "89", "wells": "90",
    "white": "91", "whitley": "92",
}
COUNTY_NAMES: Dict[str, str] = {
    code: name.title()
    for name, code in COUNTY_CODES.items()
    if name not in ("st joseph", "saint joseph")
}

# Only unambiguous city -> county inferences. Anything else must
# come from an explicit county param or a parcel record; county
# is never guessed from a bare Indiana tie.
CITY_COUNTY: Dict[str, str] = {
    "terre haute": "84",  # Vigo County seat
}

_SUFFIXES = {
    "street": "st", "st": "st", "avenue": "ave", "ave": "ave",
    "road": "rd", "rd": "rd", "drive": "dr", "dr": "dr",
    "lane": "ln", "ln": "ln", "court": "ct", "ct": "ct",
    "boulevard": "blvd", "blvd": "blvd", "place": "pl",
    "circle": "cir", "highway": "hwy", "parkway": "pkwy",
    "trail": "trl", "north": "n", "south": "s", "east": "e",
    "west": "w", "northeast": "ne", "northwest": "nw",
    "southeast": "se", "southwest": "sw",
}


class ParcelSourceError(Exception):
    """A parcel source failed in a named, reportable way.

    Attributes:
        cause: Stable machine-readable cause token, e.g.
            ``igio_token_required`` or ``dlgf_error_page``. The
            enricher surfaces it verbatim in the incomplete job
            outcome so a blocked source is never read as an
            empty result.
    """

    def __init__(self, cause: str, detail: str = "") -> None:
        """Store the named cause plus optional human detail."""
        super().__init__(f"{cause}: {detail}" if detail else cause)
        self.cause = cause
        self.detail = detail


def normalize_street(street: str) -> str:
    """Normalize a street address for exact-match comparison.

    Args:
        street: Free-form street, e.g. ``"1911 Spang Avenue"``.

    Returns:
        Lowercase token string with canonical suffixes, e.g.
        ``"1911 spang ave"`` (empty when nothing usable).
    """
    tokens = re.sub(r"[^a-z0-9 ]+", " ", (street or "").lower()).split()
    return " ".join(_SUFFIXES.get(tok, tok) for tok in tokens)


def _clean(value: Any) -> str:
    """Coerce a source value to a stripped string ('' for None)."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _loaddate_iso(value: Any) -> str:
    """Convert an ArcGIS epoch-ms loaddate to an ISO date string."""
    try:
        millis = int(value)
    except (TypeError, ValueError):
        return _clean(value)[:10]
    if millis <= 0:
        return ""
    return datetime.fromtimestamp(
        millis / 1000, tz=timezone.utc
    ).date().isoformat()


def evidence_sha256(record: Dict[str, Any]) -> str:
    """SHA-256 of a parcel record's canonical JSON form.

    Args:
        record: Merged parcel record dict (JSON-serializable).

    Returns:
        Hex digest over sorted-key, separator-stable JSON, so
        the same source record always hashes identically.
    """
    canonical = json.dumps(
        record, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def county_code_for(value: Any) -> str:
    """Resolve a county name/code param to a DLGF county code.

    Args:
        value: County name (``"Vigo"``/``"Vigo County"``), code
            (``"84"``), or empty.

    Returns:
        DLGF county code string, or ``""`` when unresolvable.
    """
    text = _clean(value).lower()
    text = re.sub(r"\s+county$", "", text)
    if not text:
        return ""
    if text.isdigit():
        return text if text in COUNTY_NAMES else ""
    return COUNTY_CODES.get(text, "")


# ---------------------------------------------------------------------------
# IGIO IndianaMap parcel FeatureServer
# ---------------------------------------------------------------------------

_IGIO_FIELDS = (
    "state_parcel_id,parcel_id,local_id,prop_add,prop_city,"
    "prop_state,prop_zip,dlgf_prop_address,dlgf_prop_address_city,"
    "dlgf_prop_address_state,dlgf_prop_address_zip,"
    "dlgf_prop_class_code,county_fips,county_id,esri_zip,"
    "esri_poname,latitude,longitude,valid_tax_code,"
    "cnty_tax_dist_cd,tax_county,tax_township,tax_city,"
    "tax_school,tax_library,tax_special,source_originator,loaddate"
)


def parse_igio_feature(attributes: Dict[str, Any]) -> Dict[str, Any]:
    """Map one IGIO feature's attributes to a parcel record.

    Situs address prefers ``prop_*`` and falls back to the
    ``dlgf_prop_address*`` fields (Vigo County rows populate the
    DLGF fields and leave ``prop_*`` null, verified live).

    Args:
        attributes: ArcGIS feature ``attributes`` dict.

    Returns:
        Normalized parcel record dict; empty strings for fields
        the source did not supply (never invented values).
    """
    street = _clean(attributes.get("prop_add")) or _clean(
        attributes.get("dlgf_prop_address")
    )
    city = _clean(attributes.get("prop_city")) or _clean(
        attributes.get("dlgf_prop_address_city")
    )
    state = _clean(attributes.get("prop_state")) or _clean(
        attributes.get("dlgf_prop_address_state")
    ) or "IN"
    zip_code = (
        _clean(attributes.get("prop_zip"))
        or _clean(attributes.get("dlgf_prop_address_zip"))
        or _clean(attributes.get("esri_zip"))
    )
    return {
        "source": SOURCE_IGIO,
        "parcel_id": _clean(attributes.get("parcel_id")),
        "state_parcel_id": _clean(attributes.get("state_parcel_id")),
        "local_id": _clean(attributes.get("local_id")),
        "street": street.title() if street.isupper() else street,
        "city": city.title() if city.isupper() else city,
        "state": state.upper(),
        "zip": zip_code[:5],
        "county_id": _clean(attributes.get("county_id")),
        "county_fips": _clean(attributes.get("county_fips")),
        "county_name": _clean(attributes.get("tax_county")).title(),
        "property_class_code": _clean(
            attributes.get("dlgf_prop_class_code")
        ),
        "tax_district_code": _clean(attributes.get("cnty_tax_dist_cd")),
        "tax_township": _clean(attributes.get("tax_township")).title(),
        "tax_city": _clean(attributes.get("tax_city")).title(),
        "tax_school": _clean(attributes.get("tax_school")).title(),
        "latitude": attributes.get("latitude"),
        "longitude": attributes.get("longitude"),
        "source_originator": _clean(
            attributes.get("source_originator")
        ),
        # Harvest load date = when the county data was loaded
        # into the statewide layer; the reported date for
        # address-verdict recency (not our collection time).
        "reported_date": _loaddate_iso(attributes.get("loaddate")),
        "owner_name": "",
        "mailing_address": "",
        "assessed_value": "",
        "assessed_year": "",
    }


def _igio_query(where: str, timeout: int = 30) -> List[Dict[str, Any]]:
    """Run one IGIO FeatureServer query; fail closed on errors.

    Args:
        where: ArcGIS SQL where clause (already escaped).
        timeout: HTTP timeout seconds.

    Returns:
        Parsed parcel records (possibly empty for a true
        no-match).

    Raises:
        ParcelSourceError: Named cause on HTTP failure, an
            ArcGIS error payload (incl. token-required), or an
            unparseable response.
    """
    try:
        response = requests.get(
            IGIO_SERVICE_URL + "/query",
            params={
                "where": where,
                "outFields": _IGIO_FIELDS,
                "returnGeometry": "false",
                "resultRecordCount": "50",
                "f": "pjson",
            },
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise ParcelSourceError("igio_unreachable", str(exc)) from exc
    if response.status_code != 200:
        raise ParcelSourceError(
            "igio_http_error", f"HTTP {response.status_code}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise ParcelSourceError("igio_unparseable_response") from exc
    if isinstance(payload, dict) and payload.get("error"):
        error = payload["error"] or {}
        code = error.get("code")
        cause = (
            "igio_token_required" if code == 499 else "igio_query_error"
        )
        raise ParcelSourceError(
            cause, f"code={code} {error.get('message', '')}".strip()
        )
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        raise ParcelSourceError("igio_unparseable_response")
    return [
        parse_igio_feature(feature.get("attributes") or {})
        for feature in features
        if isinstance(feature, dict)
    ]


def _sql_literal(value: str) -> str:
    """Escape a string for an ArcGIS SQL single-quoted literal."""
    return value.replace("'", "''")


def igio_search_by_street(street: str) -> List[Dict[str, Any]]:
    """Find IGIO parcels by street address ONLY (Beacon rule).

    City/state/zip are never sent; they are verified from the
    returned records by the caller. Both situs-address field
    families are searched because counties populate different
    ones.

    Args:
        street: Street address, e.g. ``"1911 Spang Ave"``.

    Returns:
        Candidate parcel records whose normalized street equals
        the seed street (exact house number + street tokens).
    """
    normalized = normalize_street(street)
    if not normalized or not normalized.split()[0].isdigit():
        raise ParcelSourceError(
            "street_address_required",
            "parcel search needs a house number + street",
        )
    # LIKE prefix on the raw uppercase street, then exact
    # normalized comparison client-side (suffix spellings vary).
    prefix = _sql_literal(_clean(street).upper())
    where = (
        f"(UPPER(prop_add) LIKE '{prefix}%' "
        f"OR UPPER(dlgf_prop_address) LIKE '{prefix}%')"
    )
    records = _igio_query(where)
    return [
        record for record in records
        if normalize_street(record.get("street", "")) == normalized
    ]


def igio_search_by_parcel(parcel_id: str) -> List[Dict[str, Any]]:
    """Find IGIO parcels by exact parcel/state-parcel id.

    Args:
        parcel_id: Dashed parcel id or 18-digit state parcel id.

    Returns:
        Matching parcel records (usually zero or one).
    """
    value = _sql_literal(_clean(parcel_id))
    if not value:
        raise ParcelSourceError("parcel_id_required")
    where = (
        f"(parcel_id = '{value}' OR state_parcel_id = '{value}')"
    )
    return _igio_query(where)


def igio_query_url(parcel_id: str) -> str:
    """Human-replayable IGIO query URL for one parcel id."""
    from urllib.parse import urlencode

    query = urlencode({
        "where": f"parcel_id='{parcel_id}'",
        "outFields": "*",
        "returnGeometry": "false",
        "f": "pjson",
    })
    return f"{IGIO_SERVICE_URL}/query?{query}"


# ---------------------------------------------------------------------------
# DLGF Assessment Search
# ---------------------------------------------------------------------------

# Header synonyms -> record field. County formats vary, so the
# parser keys on header text, not column position, and keeps
# every unmapped column in raw_fields.
_DLGF_HEADER_MAP: Tuple[Tuple[str, str], ...] = (
    ("owner", "owner_name"),
    ("taxpayer", "owner_name"),
    ("mailing", "mailing_address"),
    ("parcel", "parcel_id"),
    ("property address", "street"),
    ("situs", "street"),
    ("address", "street"),
    ("assessed value total", "assessed_value"),
    ("total assessed", "assessed_value"),
    ("gross assessed", "assessed_value"),
    ("assessed value", "assessed_value"),
    ("land", "assessed_land"),
    ("improvement", "assessed_improvements"),
    ("legal", "legal_description"),
    ("property type", "property_type"),
    ("class", "property_type"),
    ("city", "city"),
    ("zip", "zip"),
    ("year", "assessed_year"),
    ("county", "county_name"),
    ("sale", "sale_info"),
    ("transfer", "sale_info"),
)


def _strip_tags(fragment: str) -> str:
    """Strip HTML tags/entities from a fragment to plain text."""
    text = re.sub(r"<[^>]+>", " ", fragment or "")
    return _clean(_html.unescape(text))


def parse_dlgf_results_html(page_html: str) -> List[Dict[str, Any]]:
    """Parse DLGF assessment result tables deterministically.

    Args:
        page_html: HTML returned by a DLGF search POST.

    Returns:
        One record dict per data row of every table whose
        headers include an owner/parcel/address column. Rows
        with no mapped identity field are skipped.

    Raises:
        ParcelSourceError: ``dlgf_error_page`` when the site
            returned its generic error page, so a blocked/broken
            search is never mistaken for zero results.
    """
    if "An error has occured" in page_html or "Error.htm" in page_html:
        raise ParcelSourceError(
            "dlgf_error_page",
            "DLGF assessment search returned its generic error page",
        )
    records: List[Dict[str, Any]] = []
    for table in re.findall(
        r"<table[^>]*>(.*?)</table>", page_html, re.S | re.I
    ):
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S | re.I)
        if len(rows) < 2:
            continue
        headers = [
            _strip_tags(cell).lower()
            for cell in re.findall(
                r"<t[hd][^>]*>(.*?)</t[hd]>", rows[0], re.S | re.I
            )
        ]
        fields: List[str] = []
        for header in headers:
            field = ""
            for marker, mapped in _DLGF_HEADER_MAP:
                if marker in header:
                    field = mapped
                    break
            fields.append(field)
        if not any(
            field in ("owner_name", "parcel_id", "street")
            for field in fields
        ):
            continue
        for row in rows[1:]:
            detail_match = re.search(
                r'href="(AssessmentDetail\.aspx\?ID=(\d+))"',
                row, re.I,
            )
            cells = [
                _strip_tags(cell)
                for cell in re.findall(
                    r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S | re.I
                )
            ]
            if not any(cells):
                continue
            record: Dict[str, Any] = {
                "source": SOURCE_DLGF,
                "owner_name": "",
                "mailing_address": "",
                "parcel_id": "",
                "street": "",
                "city": "",
                "state": "IN",
                "zip": "",
                "assessed_value": "",
                "assessed_land": "",
                "assessed_improvements": "",
                "assessed_year": "",
                "legal_description": "",
                "property_type": "",
                "county_name": "",
                "sale_info": "",
                "transfer_date": "",
                "appraisal_date": "",
                "detail_id": detail_match.group(2) if detail_match else "",
                "detail_url": (
                    "https://assessment.dlgf.in.gov/assessment/"
                    + detail_match.group(1)
                    if detail_match else ""
                ),
                "raw_fields": {},
            }
            for header, field, cell in zip(headers, fields, cells):
                if header:
                    record["raw_fields"][header] = cell
                if field and cell and not record.get(field):
                    record[field] = cell
            if record["owner_name"] or record["parcel_id"] or record["street"]:
                records.append(record)
    return records



_DLGF_DETAIL_MAP: Tuple[Tuple[str, str], ...] = (
    ("parcel", "parcel_id"),
    ("assessment year", "assessed_year"),
    ("date transferred", "transfer_date"),
    ("assessed value total land and improvements", "assessed_value"),
    ("current assessed value total land", "assessed_land"),
    ("current assessed value total improvements", "assessed_improvements"),
    ("owner address", "mailing_street"),
    ("owner city", "mailing_city"),
    ("owner state", "mailing_state"),
    ("owner zip", "mailing_zip"),
    ("owner", "owner_name"),
    ("property address", "street"),
    ("property city", "city"),
    ("property zip", "zip"),
    ("property class", "property_class_code"),
    ("legal description", "legal_description"),
    ("appraisal date", "appraisal_date"),
    ("neighborhood", "neighborhood_id"),
    ("district", "tax_district_code"),
)


def _us_date_iso(value: str) -> str:
    """Convert an MM/DD/YYYY (optionally timed) date to ISO."""
    match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", value or "")
    if not match:
        return ""
    month, day, year = (int(part) for part in match.groups())
    return f"{year:04d}-{month:02d}-{day:02d}"


def parse_dlgf_detail_html(page_html: str) -> Dict[str, Any]:
    """Parse a DLGF AssessmentDetail page (label/value rows).

    Args:
        page_html: Detail page HTML for one parcel.

    Returns:
        Record fields including assembled ``mailing_address``,
        ISO ``transfer_date``/``appraisal_date``, assessed
        land/improvements/total, legal description, and class
        code. Unmapped labels stay in ``raw_fields``.

    Raises:
        ParcelSourceError: ``dlgf_error_page`` on the generic
            error page; ``dlgf_detail_unparseable`` when no
            label/value pairs are found.
    """
    if "An error has occured" in page_html:
        raise ParcelSourceError(
            "dlgf_error_page",
            "DLGF detail page returned its generic error page",
        )
    record: Dict[str, Any] = {"source": SOURCE_DLGF, "raw_fields": {}}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page_html, re.S | re.I):
        cells = [
            _strip_tags(cell)
            for cell in re.findall(
                r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S | re.I
            )
        ]
        cells = [cell for cell in cells if cell]
        if len(cells) < 2:
            continue
        label, value = cells[0], cells[1]
        record["raw_fields"][label.lower()] = value
        lowered = label.lower()
        for marker, field in _DLGF_DETAIL_MAP:
            if marker in lowered:
                if not record.get(field):
                    record[field] = value
                break
    if not record["raw_fields"]:
        raise ParcelSourceError("dlgf_detail_unparseable")
    for field in ("transfer_date", "appraisal_date"):
        if record.get(field):
            record[field] = _us_date_iso(str(record[field]))
    mailing_parts = [
        str(record.get(key) or "")
        for key in (
            "mailing_street", "mailing_city",
            "mailing_state", "mailing_zip",
        )
    ]
    if any(mailing_parts):
        record["mailing_address"] = ", ".join(
            part for part in mailing_parts if part
        )
    if record.get("appraisal_date"):
        record["reported_date"] = record["appraisal_date"]
    return record


def dlgf_fetch_detail(detail_url: str, timeout: int = 30) -> Dict[str, Any]:
    """Fetch and parse one DLGF parcel detail page.

    Args:
        detail_url: ``AssessmentDetail.aspx?ID=...`` URL from a
            search result row.
        timeout: HTTP timeout seconds.

    Returns:
        Parsed detail record (see :func:`parse_dlgf_detail_html`).

    Raises:
        ParcelSourceError: Named cause on missing URL, HTTP
            failure, or an error/unparseable page.
    """
    if not detail_url:
        raise ParcelSourceError("dlgf_detail_url_missing")
    try:
        response = requests.get(
            detail_url,
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise ParcelSourceError("dlgf_unreachable", str(exc)) from exc
    if response.status_code != 200:
        raise ParcelSourceError(
            "dlgf_http_error", f"detail HTTP {response.status_code}"
        )
    record = parse_dlgf_detail_html(response.text)
    record["detail_url"] = detail_url
    return record


def _dlgf_form_fields(page_html: str) -> Dict[str, str]:
    """Extract ASP.NET hidden fields + latest assessment year."""
    fields = {
        match.group(1): _html.unescape(match.group(2))
        for match in re.finditer(
            r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"',
            page_html,
        )
    }
    years = [
        int(year)
        for year in re.findall(
            r'<option[^>]*value="((?:19|20)\d{2})"', page_html
        )
    ]
    fields["__latest_year"] = str(max(years)) if years else ""
    prop = re.search(
        r'<select name="ddlPropType".*?<option[^>]*value="([^"]*)"',
        page_html,
        re.S,
    )
    fields["__prop_type_blank"] = prop.group(1) if prop else " "
    return fields


def dlgf_search(
    county_code: str,
    *,
    owner_name: str = "",
    street: str = "",
    parcel_id: str = "",
    assessment_year: str = "",
    timeout: int = 30,
) -> List[Dict[str, Any]]:
    """Search DLGF Assessment Search within one county.

    Exactly the public form flow: GET for ASP.NET viewstate,
    POST the search. No login, no captcha on this form.

    Args:
        county_code: DLGF county code (``"84"`` for Vigo).
        owner_name: Owner first-or-last name search text.
        street: Street address search text (street only).
        parcel_id: Parcel number search text.
        assessment_year: Year override; defaults to the latest
            year the form offers.
        timeout: HTTP timeout seconds per request.

    Returns:
        Parsed assessment records with ``assessed_year`` and
        ``reported_date`` (Jan 1 of the assessment year, the
        Indiana assessment date) filled when known.

    Raises:
        ParcelSourceError: Named cause on missing county/key,
            HTTP failure, or the site error page.
    """
    if not county_code:
        raise ParcelSourceError(
            "county_required",
            "DLGF assessment search is county-scoped",
        )
    if not (owner_name or street or parcel_id):
        raise ParcelSourceError(
            "search_key_required",
            "DLGF needs an owner name, street, or parcel number",
        )
    session = requests.Session()
    headers = {"User-Agent": _USER_AGENT}
    try:
        form_page = session.get(
            DLGF_SEARCH_URL, headers=headers, timeout=timeout
        )
    except requests.RequestException as exc:
        raise ParcelSourceError("dlgf_unreachable", str(exc)) from exc
    if form_page.status_code != 200:
        raise ParcelSourceError(
            "dlgf_http_error", f"GET HTTP {form_page.status_code}"
        )
    fields = _dlgf_form_fields(form_page.text)
    year = assessment_year or fields.pop("__latest_year", "")
    prop_blank = fields.pop("__prop_type_blank", " ")
    fields.update({
        "ddlAssesYear": year,
        "ddlCounty": county_code,
        "ddlPropType": prop_blank,
        "txtName": owner_name,
        "txtStreet": street,
        "txtParcelNumber": parcel_id,
        "btnSearch": "Search",
    })
    try:
        response = session.post(
            DLGF_SEARCH_URL,
            data=fields,
            headers={**headers, "Referer": DLGF_SEARCH_URL},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise ParcelSourceError("dlgf_unreachable", str(exc)) from exc
    if response.status_code != 200:
        raise ParcelSourceError(
            "dlgf_http_error", f"POST HTTP {response.status_code}"
        )
    if "Error.htm" in response.url:
        raise ParcelSourceError(
            "dlgf_error_page",
            "DLGF assessment search redirected to its error page",
        )
    records = parse_dlgf_results_html(response.text)
    for record in records:
        if not record.get("assessed_year"):
            record["assessed_year"] = year
        if year.isdigit():
            # Indiana assessment date is January 1 of the
            # assessment year; that is the reported date.
            record["reported_date"] = f"{year}-01-01"
        record["county_id"] = county_code
    return records


def merge_parcel_records(
    igio_record: Optional[Dict[str, Any]],
    dlgf_record: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Merge IGIO + DLGF records for one parcel, field by field.

    IGIO wins situs/county/tax-unit fields (statewide harvest);
    DLGF wins owner/mailing/assessed fields (assessment roll).
    Neither source's empty value overwrites the other's data.

    Args:
        igio_record: IGIO parcel record or ``None``.
        dlgf_record: DLGF assessment record or ``None``.

    Returns:
        Merged record with ``sources`` listing contributors and
        ``reported_date`` = the latest source-reported date.
    """
    merged: Dict[str, Any] = {}
    sources: List[str] = []
    for record in (dlgf_record, igio_record):
        if not record:
            continue
        sources.append(str(record.get("source") or ""))
        for key, value in record.items():
            if key in ("source", "raw_fields"):
                continue
            if value not in ("", None) and merged.get(key) in ("", None):
                merged[key] = value
    if igio_record:
        for key in (
            "street", "city", "state", "zip", "county_id",
            "county_name", "parcel_id", "state_parcel_id",
        ):
            if igio_record.get(key):
                merged[key] = igio_record[key]
    if dlgf_record:
        for key in (
            "owner_name", "mailing_address", "assessed_value",
            "assessed_land", "assessed_improvements",
            "assessed_year", "legal_description", "property_type",
            "sale_info", "transfer_date", "appraisal_date",
            "detail_url", "detail_id",
        ):
            if dlgf_record.get(key):
                merged[key] = dlgf_record[key]
        merged["dlgf_raw_fields"] = dlgf_record.get("raw_fields") or {}
    dates = [
        str(record.get("reported_date") or "")
        for record in (igio_record, dlgf_record)
        if record and record.get("reported_date")
    ]
    merged["reported_date"] = max(dates) if dates else ""
    merged["sources"] = [source for source in sources if source]
    merged.setdefault("street", "")
    merged.setdefault("city", "")
    merged.setdefault("state", "IN")
    merged.setdefault("zip", "")
    merged.setdefault("parcel_id", "")
    merged.setdefault("owner_name", "")
    merged.setdefault("mailing_address", "")
    merged.setdefault("assessed_value", "")
    merged.setdefault("assessed_year", "")
    return merged
