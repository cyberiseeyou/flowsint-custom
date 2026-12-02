"""Address geocoding: US Census primary, Nominatim fallback.

Shared by the ``location_to_geocode`` enricher and the
``location_to_imagery`` enricher (which auto-geocodes when a
Location has no coordinates yet). Both providers are free and
keyless:

- US Census Geocoder (Public_AR_Current benchmark): address-range
  interpolation against TIGER/Line, so matches are
  ``interpolated`` precision, never rooftop.
- Nominatim (OpenStreetMap): worldwide; precision derives from
  the matched feature class (building → rooftop, road →
  interpolated, postcode → zip, place → city). The public
  instance allows one request per second and requires a real
  User-Agent; both are honored here.

Parsing is split from fetching so unit tests can pin the
provider response shapes without network access.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_USER_AGENT = (
    "Flowsint-OSINT/1.0 (local investigator geocoding; "
    "contact: mathewconder3@gmail.com)"
)
HTTP_TIMEOUT_SECONDS = 20

#: Precision tiers, best first. Census range matches are
#: interpolated; only a building-level Nominatim match is rooftop.
PRECISION_ROOFTOP = "rooftop"
PRECISION_INTERPOLATED = "interpolated"
PRECISION_ZIP = "zip"
PRECISION_CITY = "city"

_US_COUNTRY_VALUES = {"us", "usa", "united states", "united states of america"}
_ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")
_STREET_SUFFIX_RE = re.compile(
    r"\b(st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|boulevard|"
    r"ct|court|pl|place|hwy|highway|trl|trail|pkwy|parkway|way|cir|"
    r"circle|ter|terrace|sq|square|aly|alley|fwy|freeway|expy|"
    r"expressway|xing|crossing|row|walk|path|pass|pt|point|trl)\b",
    re.IGNORECASE,
)

_NOMINATIM_LOCK = threading.Lock()
_NOMINATIM_LAST_CALL = 0.0


def _text(value: Any) -> str:
    """Coerce a value to a stripped string ("" for None)."""
    return str(value or "").strip()


def build_address_query(
    address: Any,
    city: Any = "",
    state: Any = "",
    zip_code: Any = "",
    country: Any = "",
) -> str:
    """Build a one-line geocoder query from Location fields.

    Args:
        address: Street address text.
        city: City name.
        state: State code or name (extra prop on Location nodes).
        zip_code: ZIP/postal code.
        country: Country name/code.

    Returns:
        Comma-joined one-line address, empty parts skipped.
    """
    city_state_zip = " ".join(
        part for part in (_text(state), _text(zip_code)) if part
    )
    parts = [_text(address), _text(city), city_state_zip, _text(country)]
    return ", ".join(part for part in parts if part)


def is_us_address(
    state: Any = "", zip_code: Any = "", country: Any = ""
) -> bool:
    """Whether an address looks US (Census-eligible).

    Args:
        state: State code/name, when known.
        zip_code: ZIP/postal code, when known.
        country: Country name/code, when known.

    Returns:
        True for explicit US country values, a 5-digit ZIP, or a
        two-letter state code with no contradicting country.
    """
    country_text = _text(country).lower()
    if country_text in _US_COUNTRY_VALUES:
        return True
    if country_text:
        return False
    if _ZIP_RE.match(_text(zip_code)):
        return True
    return bool(re.fullmatch(r"[A-Za-z]{2}", _text(state)))


def address_too_vague(address: Any) -> bool:
    """Whether a street address is too vague to geocode usefully.

    A geocodable street address carries a house number or at
    least a named street with a suffix ("W Logan St"). Bare
    locality text ("Brazil", "near the river") would resolve to
    a city centroid and silently misplace the property.

    Args:
        address: Street address text.

    Returns:
        True when no street-level geocode should be attempted.
    """
    text = _text(address)
    if not text:
        return True
    if re.search(r"\d", text):
        return False
    return not _STREET_SUFFIX_RE.search(text)


def parse_census_response(payload: Any) -> Optional[Dict[str, Any]]:
    """Parse a Census onelineaddress response into a geocode result.

    Args:
        payload: Decoded JSON from the Census geocoder.

    Returns:
        Result dict (latitude, longitude, precision, source,
        matched_address, components) or None when there is no
        usable match.
    """
    if not isinstance(payload, dict):
        return None
    result = payload.get("result") or {}
    matches = result.get("addressMatches") or []
    if not matches:
        return None
    match = matches[0]
    coords = match.get("coordinates") or {}
    try:
        longitude = float(coords["x"])
        latitude = float(coords["y"])
    except (KeyError, TypeError, ValueError):
        return None
    components = match.get("addressComponents") or {}
    return {
        "latitude": latitude,
        "longitude": longitude,
        "precision": PRECISION_INTERPOLATED,
        "source": "us_census",
        "matched_address": _text(match.get("matchedAddress")),
        "components": {
            "city": _text(components.get("city")).title(),
            "state": _text(components.get("state")).upper(),
            "zip": _text(components.get("zip")),
            "from_address": _text(components.get("fromAddress")),
            "to_address": _text(components.get("toAddress")),
        },
    }


_NOMINATIM_ROOFTOP_TYPES = {
    "building", "house", "house_number", "residential", "apartments",
    "detached", "terrace", "yes",
}
_NOMINATIM_ZIP_TYPES = {"postcode"}
_NOMINATIM_CITY_TYPES = {
    "city", "town", "village", "hamlet", "suburb", "neighbourhood",
    "county", "state", "municipality", "borough", "district",
}


def _nominatim_precision(entry: Dict[str, Any]) -> str:
    """Map a Nominatim result's class/type to a precision tier."""
    addresstype = _text(entry.get("addresstype")).lower()
    osm_type = _text(entry.get("type")).lower()
    osm_class = _text(entry.get("class")).lower()
    for candidate in (addresstype, osm_type):
        if candidate in _NOMINATIM_ROOFTOP_TYPES:
            return PRECISION_ROOFTOP
        if candidate in _NOMINATIM_ZIP_TYPES:
            return PRECISION_ZIP
        if candidate in _NOMINATIM_CITY_TYPES:
            return PRECISION_CITY
    if osm_class == "building":
        return PRECISION_ROOFTOP
    if osm_class in ("highway", "place"):
        return PRECISION_INTERPOLATED
    return PRECISION_INTERPOLATED


def parse_nominatim_response(payload: Any) -> Optional[Dict[str, Any]]:
    """Parse a Nominatim search response into a geocode result.

    Args:
        payload: Decoded JSON list from Nominatim search.

    Returns:
        Result dict (latitude, longitude, precision, source,
        matched_address, components) or None when empty/invalid.
    """
    if not isinstance(payload, list) or not payload:
        return None
    entry = payload[0]
    if not isinstance(entry, dict):
        return None
    try:
        latitude = float(entry["lat"])
        longitude = float(entry["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    address = entry.get("address") or {}
    return {
        "latitude": latitude,
        "longitude": longitude,
        "precision": _nominatim_precision(entry),
        "source": "nominatim",
        "matched_address": _text(entry.get("display_name")),
        "components": {
            "city": _text(
                address.get("city") or address.get("town")
                or address.get("village")
            ),
            "state": _text(address.get("state")),
            "zip": _text(address.get("postcode")),
        },
    }


def _http_get_json(url: str, params: Dict[str, str],
                   headers: Optional[Dict[str, str]] = None) -> Any:
    """GET JSON with a bounded timeout; None on any failure."""
    import httpx

    try:
        response = httpx.get(
            url, params=params, headers=headers or {},
            timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=True,
        )
    except Exception as exc:  # noqa: BLE001 - caller falls through
        logger.warning("geocode request failed %s: %s", url, exc)
        return None
    if response.status_code != 200:
        logger.warning(
            "geocode request %s -> HTTP %s", url, response.status_code
        )
        return None
    try:
        return response.json()
    except ValueError:
        logger.warning("geocode request %s returned non-JSON", url)
        return None


def fetch_census(query: str) -> Optional[Dict[str, Any]]:
    """Geocode one US address via the Census geocoder."""
    payload = _http_get_json(CENSUS_URL, {
        "address": query,
        "benchmark": "Public_AR_Current",
        "format": "json",
    })
    return parse_census_response(payload)


def fetch_nominatim(query: str) -> Optional[Dict[str, Any]]:
    """Geocode one address via Nominatim (1 req/s, real UA)."""
    global _NOMINATIM_LAST_CALL
    with _NOMINATIM_LOCK:
        wait = 1.0 - (time.monotonic() - _NOMINATIM_LAST_CALL)
        if wait > 0:
            time.sleep(wait)
        _NOMINATIM_LAST_CALL = time.monotonic()
    payload = _http_get_json(NOMINATIM_URL, {
        "q": query,
        "format": "jsonv2",
        "limit": "1",
        "addressdetails": "1",
    }, headers={"User-Agent": NOMINATIM_USER_AGENT})
    return parse_nominatim_response(payload)


def geocode_address(
    address: Any,
    city: Any = "",
    state: Any = "",
    zip_code: Any = "",
    country: Any = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Resolve one address to coordinates.

    US addresses try the Census geocoder first and fall back to
    Nominatim; non-US addresses go straight to Nominatim. An
    address too vague for street-level placement is refused up
    front so a city centroid never masquerades as a property
    location.

    Args:
        address: Street address text.
        city: City name.
        state: State code/name.
        zip_code: ZIP/postal code.
        country: Country name/code.

    Returns:
        (result, None) on success; (None, reason) otherwise.
        The result carries latitude, longitude, precision,
        source, matched_address, components, and query.
    """
    if address_too_vague(address):
        return None, (
            "address too vague to geocode (no street address): "
            f"{_text(address) or '(empty)'}"
        )
    query = build_address_query(address, city, state, zip_code, country)
    if not query:
        return None, "address too vague to geocode (empty address)"
    if is_us_address(state, zip_code, country):
        result = fetch_census(query)
        if result is not None:
            result["query"] = query
            return result, None
    result = fetch_nominatim(query)
    if result is not None:
        result["query"] = query
        return result, None
    return None, f"no geocode match for: {query}"
