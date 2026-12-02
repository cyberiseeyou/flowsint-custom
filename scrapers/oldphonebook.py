"""Historic landline holder lookup (T161, Old Phone Book).

Bazzell's source, oldphonebook.com (white-pages listings by year,
1994–2014), is defunct: the domain is parked (verified
2026-12-02) and the Wayback Machine archived only its homepage.
This module therefore reconstructs the same evidence — who held
a landline number, at what address, in what year — from the
surviving free archives:

- **Wayback CDX** — archived oldphonebook.com result pages that
  mention the number (best effort; snapshots are rare).
- **Library of Congress** US Telephone Directory Collection —
  full-text search over digitized directories (pre-1976; AL, AK,
  AZ, AR, CA, CO, CT, DE, DC, FL, GA, HI, IA, MD, PA + Chicago).
  Hits return the directory year and OCR listing lines.
- **Internet Archive** city/telephone directories for the
  number's rate-center city — metadata search plus BookReader
  search-inside for the number, then OCR line parsing.

Every listing keeps its raw OCR line as evidence. Coverage is
honest: Indiana numbers from 1994–2014 will usually miss (the
OldPhoneBook dataset is gone and LOC stops at 1976), and the
enricher closes incomplete naming the sources checked.
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any, Dict, List, Optional

import phone_tools

WAYBACK_CDX = "http://web.archive.org/cdx/search/cdx"
WAYBACK_RAW = "https://web.archive.org/web/{ts}id_/{url}"
LOC_COLLECTION = (
    "https://www.loc.gov/collections/united-states-telephone-directory-collection/"
)
IA_ADVANCEDSEARCH = "https://archive.org/advancedsearch.php"
IA_SEARCHINSIDE = "https://archive.org/services/searchinside/searchinside.php"
IA_STREAM_TEXT = "https://archive.org/stream/{identifier}/{identifier}_djvu.txt"
USER_AGENT = "flowsint-osint/1.0 (+local investigator tooling)"

MAX_LOC_ITEMS = 5
MAX_IA_ITEMS = 5
MAX_TEXT_BYTES = 3_000_000


def digits10(raw: str) -> str:
    """Last 10 digits of a phone number (NANP national form)."""
    return re.sub(r"\D", "", raw or "")[-10:]


def number_variants(number10: str) -> List[str]:
    """Search spellings of a NANP number as printed in directories."""
    if len(number10) != 10:
        return []
    area, exch, sub = number10[:3], number10[3:6], number10[6:]
    return [
        f"{area}-{exch}-{sub}",
        f"{area} {exch}-{sub}",
        f"({area}) {exch}-{sub}",
        f"{exch}-{sub}",
        f"{exch} {sub}",
        number10,
    ]


def _get_json(url: str, timeout: int = 60) -> Optional[Any]:
    """GET JSON with the tooling UA; None on any failure."""
    import requests

    try:
        response = requests.get(
            url, headers={"User-Agent": USER_AGENT}, timeout=timeout
        )
    except Exception:
        return None
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except Exception:
        return None


def _get_text(url: str, timeout: int = 90, max_bytes: int = MAX_TEXT_BYTES) -> Optional[str]:
    """GET text (capped); None on failure."""
    import requests

    try:
        response = requests.get(
            url, headers={"User-Agent": USER_AGENT}, timeout=timeout, stream=True
        )
        if response.status_code != 200:
            return None
        chunks: List[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=65536):
            chunks.append(chunk)
            total += len(chunk)
            if total >= max_bytes:
                break
        return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Listing-line parsing (shared by LOC + IA OCR)
# ---------------------------------------------------------------------------

_STREET_NUMBER = re.compile(r"\b\d{1,6}\b")
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def parse_listing_line(line: str, number10: str) -> Optional[Dict[str, Any]]:
    """Parse one directory OCR line containing the number.

    Historic directory lines look like ``Labaume Roberta 403 W
    Logan 442-1568`` or ``Smith John r 1204 Ohio 812-234-5678``.
    The number (any variant) is removed; leading alpha tokens up
    to the first street number form the holder name, the rest is
    the street address. Lines without the number return None.

    Returns:
        ``{"name", "address", "zip", "raw_line"}`` or None.
    """
    text = re.sub(r"\s+", " ", (line or "")).strip()
    if not text:
        return None
    digits_in_line = re.sub(r"\D", "", text)
    if number10 not in digits_in_line and number10[3:] not in digits_in_line:
        return None
    # Directory OCR merges columns, so one "line" can hold
    # several listings. Parse only the window ending at this
    # number's occurrence: the holder name and street address
    # immediately precede the number in print.
    pos = -1
    for variant in number_variants(number10):
        pos = text.find(variant)
        if pos >= 0:
            break
    if pos < 0:
        match = re.search(r"\b\d{3}[- ]\d{4}\b", text)
        pos = match.start() if match else len(text)
    window = text[max(0, pos - 120):pos]
    # Cut at the previous listing's number when present.
    prev = list(re.finditer(r"\b\d{3}[- ]\d{4}\b", window))
    if prev:
        window = window[prev[-1].end():]
    cleaned = re.sub(r"\s+", " ", window).strip(" ,.-")
    if not cleaned:
        return None
    zip_match = _ZIP.search(cleaned)
    zip_code = zip_match.group(1) if zip_match else None
    street_match = _STREET_NUMBER.search(cleaned)
    if street_match and street_match.start() > 0:
        name = cleaned[: street_match.start()].strip(" ,.-")
        address = cleaned[street_match.start():].strip(" ,.-")
    else:
        name, address = cleaned, ""
    # Drop residence markers ("r", "res") trailing the name.
    name = re.sub(r"\s+(r|res|h)$", "", name, flags=re.IGNORECASE).strip()
    if not name:
        return None
    return {
        "name": name.title(),
        "address": address.title() if address else "",
        "zip": zip_code,
        "raw_line": text,
    }


def find_listings_in_text(
    text: str, number10: str, year: Optional[int], source: str,
    city: str = "", state: str = "",
) -> List[Dict[str, Any]]:
    """All listing lines for the number in an OCR text block."""
    listings: List[Dict[str, Any]] = []
    seen = set()
    for line in (text or "").splitlines():
        parsed = parse_listing_line(line, number10)
        if not parsed:
            continue
        key = (year, parsed["name"].lower(), parsed["address"].lower())
        if key in seen:
            continue
        seen.add(key)
        listings.append({
            "year": year,
            "name": parsed["name"],
            "address": parsed["address"],
            "city": city,
            "state": state,
            "zip": parsed["zip"],
            "raw_line": parsed["raw_line"],
            "source": source,
        })
    return listings


# ---------------------------------------------------------------------------
# Wayback: archived OldPhoneBook result pages
# ---------------------------------------------------------------------------

def parse_oldphonebook_html(html: str) -> List[Dict[str, Any]]:
    """Parse OldPhoneBook-style result tables (Year/Name/Address).

    The defunct site rendered a table of yearly listings. This
    parser is table-generic: any row whose cells include a
    4-digit year (1990–2020) plus name/address cells becomes a
    listing. Used for Wayback snapshots when they exist.
    """
    listings: List[Dict[str, Any]] = []
    if not html:
        return listings
    try:
        from bs4 import BeautifulSoup
    except Exception:
        return listings
    soup = BeautifulSoup(html, "html.parser")
    for row in soup.find_all("tr"):
        cells = [
            re.sub(r"\s+", " ", c.get_text(" ")).strip()
            for c in row.find_all(["td", "th"])
        ]
        if len(cells) < 3:
            continue
        year = None
        for cell in cells:
            match = re.fullmatch(r"(19|20)\d{2}", cell)
            if match:
                year = int(cell)
                break
        if year is None or not (1990 <= year <= 2020):
            continue
        rest = [c for c in cells if not re.fullmatch(r"(19|20)\d{2}", c)]
        if not rest:
            continue
        name = rest[0]
        address = rest[1] if len(rest) > 1 else ""
        city = rest[2] if len(rest) > 2 else ""
        state = rest[3] if len(rest) > 3 else ""
        zip_code = None
        if len(rest) > 4:
            zip_match = _ZIP.search(rest[4])
            zip_code = zip_match.group(1) if zip_match else None
        listings.append({
            "year": year, "name": name.title(), "address": address.title(),
            "city": city.title(), "state": state.upper(), "zip": zip_code,
            "raw_line": " | ".join(cells), "source": "oldphonebook_wayback",
        })
    return listings


def wayback_oldphonebook(number10: str) -> Dict[str, Any]:
    """Search Wayback for archived OldPhoneBook pages for a number."""
    result: Dict[str, Any] = {"listings": [], "error": None, "snapshots": 0}
    params = {
        "url": "oldphonebook.com/*",
        "output": "json",
        "limit": "50",
        "filter": f"urlkey:.*{number10}.*",
    }
    url = WAYBACK_CDX + "?" + urllib.parse.urlencode(params)
    data = _get_json(url, timeout=45)
    if not isinstance(data, list) or len(data) < 2:
        result["error"] = "no archived OldPhoneBook result pages for this number"
        return result
    header = data[0]
    try:
        ts_idx = header.index("timestamp")
        url_idx = header.index("original")
        status_idx = header.index("statuscode")
    except ValueError:
        result["error"] = "unexpected CDX response shape"
        return result
    for row in data[1:6]:
        if row[status_idx] != "200":
            continue
        result["snapshots"] += 1
        snapshot = WAYBACK_RAW.format(ts=row[ts_idx], url=row[url_idx])
        html = _get_text(snapshot, timeout=60)
        if html:
            result["listings"].extend(parse_oldphonebook_html(html))
    if not result["listings"] and not result["error"]:
        result["error"] = "archived pages found but no parseable listings"
    return result


# ---------------------------------------------------------------------------
# Library of Congress telephone directories
# ---------------------------------------------------------------------------

def _state_code(value: str) -> str:
    """Normalize a state name/code to its 2-letter code ('' if unknown)."""
    names = {
        "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
        "california": "CA", "colorado": "CO", "connecticut": "CT",
        "delaware": "DE", "district of columbia": "DC", "florida": "FL",
        "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
        "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY",
        "louisiana": "LA", "maine": "ME", "maryland": "MD",
        "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
        "mississippi": "MS", "missouri": "MO", "montana": "MT",
        "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
        "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
        "north carolina": "NC", "north dakota": "ND", "ohio": "OH",
        "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
        "rhode island": "RI", "south carolina": "SC",
        "south dakota": "SD", "tennessee": "TN", "texas": "TX",
        "utah": "UT", "vermont": "VT", "virginia": "VA",
        "washington": "WA", "west virginia": "WV", "wisconsin": "WI",
        "wyoming": "WY",
    }
    text = (value or "").strip().lower()
    if text in names:
        return names[text]
    if len(text) == 2 and text.upper() in names.values():
        return text.upper()
    return ""


def parse_loc_search(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Directory items from a loc.gov collection search response.

    The ``location`` list order varies (``["chicago suburban",
    "illinois", "united states"]`` vs ``["united states",
    "pomona", "california"]``), so city/state are identified by
    matching the state name, not by position.
    """
    items: List[Dict[str, Any]] = []
    for entry in (data or {}).get("results") or []:
        year = None
        date_text = str(entry.get("date") or "")
        match = re.search(r"(19|20)\d{2}", date_text)
        if match:
            year = int(match.group(0))
        locations = [str(loc) for loc in (entry.get("location") or [])]
        state = ""
        city = ""
        for loc in locations:
            code = _state_code(loc)
            if code and not state:
                state = code
            elif loc.strip().lower() != "united states" and not city:
                city = loc.title()
        text_url = None
        for resource in entry.get("resources") or []:
            if resource.get("text_file"):
                text_url = resource["text_file"]
                break
        items.append({
            "title": entry.get("title"),
            "year": year,
            "city": city,
            "state": state,
            "id": entry.get("id"),
            "text_url": text_url,
        })
    return items


def loc_directory_search(number10: str, state_code: str = "") -> Dict[str, Any]:
    """Full-text LOC directory search for the number's variants.

    7-digit phrase hits collide across area codes (a Chicago
    626-8622 also matches Pomona directories), so when the
    rate-center state is known the search is faceted to that
    state's directories first, then falls back to unfaceted.
    """
    result: Dict[str, Any] = {"listings": [], "error": None, "items": 0}
    # Pre-1960s directories print exchange names; 1960s-70s print
    # 7-digit numbers without area code. Search the full dashed
    # form and the bare 7-digit form.
    all_variants = number_variants(number10)
    variants = [all_variants[0], all_variants[3]] if len(all_variants) > 3 else all_variants
    state_names = {
        "IL": "illinois", "IN": "indiana", "OH": "ohio", "MI": "michigan",
        "KY": "kentucky", "CA": "california", "FL": "florida",
        "GA": "georgia", "PA": "pennsylvania", "MD": "maryland",
        "IA": "iowa", "HI": "hawaii", "AL": "alabama", "AK": "alaska",
        "AZ": "arizona", "AR": "arkansas", "CO": "colorado",
        "CT": "connecticut", "DE": "delaware", "DC": "district of columbia",
    }
    facet = state_names.get((state_code or "").upper())
    queries: List[Dict[str, str]] = []
    for variant in variants:
        if facet:
            queries.append({"q": f'"{variant}"', "fa": f"location:{facet}"})
        queries.append({"q": f'"{variant}"'})
    seen_items = set()
    for query in queries:
        params = {**query, "fo": "json", "c": "10", "sp": "1"}
        url = LOC_COLLECTION + "?" + urllib.parse.urlencode(params)
        data = _get_json(url, timeout=120)
        if not data:
            continue
        for item in parse_loc_search(data):
            if item["id"] in seen_items or not item["text_url"]:
                continue
            seen_items.add(item["id"])
            result["items"] += 1
            if result["items"] > MAX_LOC_ITEMS:
                break
            text = _get_text(item["text_url"], timeout=120, max_bytes=25_000_000)
            if not text:
                continue
            result["listings"].extend(find_listings_in_text(
                text, number10, item["year"], "loc_telephone_directories",
                city=item["city"], state=item["state"],
            ))
        if result["listings"]:
            break
    if not result["listings"] and not result["error"]:
        result["error"] = (
            "no LOC directory listings (collection is pre-1976 and "
            "covers 14 states + Chicago; Indiana not included)"
        )
    return result


# ---------------------------------------------------------------------------
# Internet Archive city/telephone directories
# ---------------------------------------------------------------------------

def parse_ia_search(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Directory items from an archive.org advancedsearch response."""
    items: List[Dict[str, Any]] = []
    docs = ((data or {}).get("response") or {}).get("docs") or []
    for doc in docs:
        year = None
        match = re.search(r"(19|20)\d{2}", str(doc.get("date") or ""))
        if match:
            year = int(match.group(0))
        items.append({
            "identifier": doc.get("identifier"),
            "title": doc.get("title"),
            "year": year,
        })
    return [item for item in items if item["identifier"]]


def ia_directory_search(
    number10: str, city: str, state: str
) -> Dict[str, Any]:
    """Search IA directories for the rate-center city, then inside."""
    result: Dict[str, Any] = {"listings": [], "error": None, "items": 0}
    if not city:
        result["error"] = "no rate-center city to scope archive.org search"
        return result
    query = (
        f'(title:("telephone directory" OR "city directory") '
        f'OR title:(directory)) AND "{city}"'
    )
    params = [
        ("q", query),
        ("fl[]", "identifier"), ("fl[]", "title"), ("fl[]", "date"),
        ("rows", str(MAX_IA_ITEMS)), ("sort[]", "date desc"),
        ("output", "json"),
    ]
    url = IA_ADVANCEDSEARCH + "?" + urllib.parse.urlencode(params)
    data = _get_json(url, timeout=60)
    items = parse_ia_search(data or {})
    if not items:
        result["error"] = f"no archive.org directories found for {city}"
        return result
    for item in items:
        if item["year"] and item["year"] > 2014:
            continue
        result["items"] += 1
        inside_url = IA_SEARCHINSIDE + "?" + urllib.parse.urlencode(
            {"identifier": item["identifier"], "q": number10[3:]}
        )
        inside = _get_json(inside_url, timeout=60)
        matches = (inside or {}).get("matches") or []
        if not matches:
            continue
        text = _get_text(
            IA_STREAM_TEXT.format(identifier=item["identifier"]), timeout=120
        )
        if not text:
            continue
        result["listings"].extend(find_listings_in_text(
            text, number10, item["year"], "archive_org_directories",
            city=city.title(), state=(state or "").upper(),
        ))
    if not result["listings"] and not result["error"]:
        result["error"] = "archive.org directories searched; number not listed"
    return result


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def lookup_oldphonebook(
    raw_phone: str, city_hint: str = "", state_hint: str = ""
) -> Dict[str, Any]:
    """Historic holder lookup across the surviving archives.

    Args:
        raw_phone: Phone number in any format.
        city_hint: Optional city scoping for the archive.org
            directory search (defaults to the number's rate-center
            city from libphonenumber).
        state_hint: Optional state paired with ``city_hint``.

    Returns:
        Dict: ``phone``, ``e164``, ``listings`` (deduped, newest
        first), ``sources_checked``, ``source_results``,
        ``errors``, ``site_status``.
    """
    normalized = phone_tools.normalize_phone(raw_phone)
    number10 = digits10(raw_phone)
    outcome: Dict[str, Any] = {
        "phone": raw_phone,
        "e164": normalized.get("e164"),
        "listings": [],
        "sources_checked": [],
        "source_results": {},
        "errors": [],
        "site_status": (
            "oldphonebook.com is defunct (domain parked, verified "
            "2026-12-02); historic listings reconstructed from "
            "Wayback, LOC, and archive.org directories"
        ),
    }
    if len(number10) != 10:
        outcome["errors"].append("not a 10-digit NANP number")
        return outcome

    city, state = city_hint, state_hint
    if not city:
        region = normalized.get("region") or ""
        match = re.match(r"^\s*(.+?)[, ]+([A-Za-z]{2})\s*$", region)
        if match:
            city, state = match.group(1), match.group(2).upper()

    for source_name, runner in (
        ("oldphonebook_wayback", lambda: wayback_oldphonebook(number10)),
        ("loc_telephone_directories", lambda: loc_directory_search(number10, state_code=state)),
        ("archive_org_directories", lambda: ia_directory_search(number10, city, state)),
    ):
        outcome["sources_checked"].append(source_name)
        try:
            source_result = runner()
        except Exception as exc:  # noqa: BLE001 - one bad source must not sink the run
            source_result = {"listings": [], "error": f"{source_name} failed: {exc}"}
        outcome["source_results"][source_name] = {
            "listings": len(source_result.get("listings") or []),
            "error": source_result.get("error"),
        }
        if source_result.get("error"):
            outcome["errors"].append(f"{source_name}: {source_result['error']}")
        outcome["listings"].extend(source_result.get("listings") or [])

    deduped: Dict[Any, Dict[str, Any]] = {}
    for listing in outcome["listings"]:
        key = (
            listing.get("year"),
            (listing.get("name") or "").lower(),
            (listing.get("address") or "").lower(),
        )
        deduped.setdefault(key, listing)
    # 7-digit-only OCR matches (pre-1960s directories print no
    # area code) collide across area codes: keep them only when
    # the directory's state matches the number's rate-center
    # state, or when the line itself carries the area code.
    rate_state = state or ""
    kept: List[Dict[str, Any]] = []
    for listing in deduped.values():
        raw_digits = re.sub(r"\D", "", listing.get("raw_line") or "")
        if number10 in raw_digits:
            kept.append(listing)
            continue
        listing_state = _state_code(str(listing.get("state") or ""))
        if rate_state and listing_state and listing_state != rate_state.upper():
            outcome["errors"].append(
                f"dropped 7-digit-only listing from {listing_state} "
                f"directory (rate-center state {rate_state}): "
                f"{listing.get('name')} ({listing.get('year')})"
            )
            continue
        kept.append(listing)
    outcome["listings"] = sorted(
        kept,
        key=lambda item: (item.get("year") or 0),
        reverse=True,
    )
    return outcome
