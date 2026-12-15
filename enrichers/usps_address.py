"""USPS address standardization / deliverability validation helpers.

Access reality (verified 2026-12-15 against USPS sources):

- The public ZIP Code Lookup page (tools.usps.com) is a manual,
  one-address-at-a-time consumer tool. USPS provides the Addresses
  API as the programmatic route; automating the consumer form
  would bypass that route (and the form is CAPTCHA / rate-limit
  protected), so this module deliberately does NOT scrape or
  drive it. No Chrome/CDP automation of USPS pages exists here.
- The legacy Web Tools XML APIs were retired 2026-01-25
  (usps.com/business/web-tools-apis/documentation-updates.htm).
  The current Addresses API is ``GET /addresses/v3/address`` on
  ``apis.usps.com`` (test: ``apis-tem.usps.com``) behind OAuth 2.0
  client credentials: a registered USPS developer app supplies a
  Consumer Key / Consumer Secret, and USPS documents that a valid
  CRID and Mailer ID are needed to obtain a token
  (github.com/USPS/api-examples). Registration is therefore
  required, which Mat's cost-free / no-registration rule excludes
  as a requirement. Secondary reporting (2026) also describes a
  signed Addresses API license agreement and consumption fees
  from 2026-08-01; that could not be confirmed from a public
  USPS page and must be re-checked before any registration.
- Consequently the credentials are OPTIONAL config
  (``USPS_CONSUMER_KEY`` / ``USPS_CONSUMER_SECRET``, vault-first).
  Without them the enricher still returns deterministic local
  USPS-style standardization (Publication 28 abbreviations) and
  closes INCOMPLETE with cause ``usps_registration_required``.
  Local standardization is formatting only: it never invents a
  ZIP+4 and never claims deliverability.

Semantics guardrail: USPS validation proves an address maps to a
USPS delivery point. It does NOT prove any person lives there.
Every observation built here is named/typed as deliverability
(``usps_deliverability_validation``) so the address-verdict
service can exclude it from residency corroboration; enrichers
must not stamp it into a Location node's ``source``/``sources``.

Parsing is split from fetching so unit tests pin the documented
v3 response shape (USPS api-examples README) without network.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

#: Observation source names. Deliberately deliverability-scoped:
#: neither name may be treated as residency evidence (see
#: ``address_verdict.is_non_residency_source``).
SOURCE_USPS = "usps_deliverability_validation"
SOURCE_LOCAL = "local_usps_style_standardization"

#: Named incomplete causes (fail-closed; job settles, no rerun).
CAUSE_REGISTRATION_REQUIRED = "usps_registration_required"
CAUSE_NON_US = "usps_non_us_address"
CAUSE_INPUT_TOO_VAGUE = "usps_input_too_vague"
CAUSE_AUTH_FAILED = "usps_auth_failed"
CAUSE_RATE_LIMITED = "usps_rate_limited"
CAUSE_NO_MATCH = "usps_no_match"
CAUSE_INVALID_INPUT = "usps_invalid_input"
CAUSE_DPV_NOT_CONFIRMED = "usps_dpv_not_confirmed"
CAUSE_API_ERROR = "usps_api_error"
CAUSE_UNREACHABLE = "usps_unreachable"

API_BASE_PRODUCTION = "https://apis.usps.com"
API_BASE_TEST = "https://apis-tem.usps.com"
TOKEN_PATH = "/oauth2/v3/token"
ADDRESS_PATH = "/addresses/v3/address"
HTTP_TIMEOUT_SECONDS = 30
USER_AGENT = "flowsint-osint/1.0 (+local investigator tooling)"

#: DPVConfirmation meanings per the USPS Addresses API spec.
#: ``Y`` confirms the delivery point exists in USPS records; USPS
#: notes it does not by itself guarantee delivery, and it says
#: nothing about who resides there.
DPV_MEANINGS: Dict[str, str] = {
    "Y": "confirmed for primary and (if present) secondary number",
    "D": "confirmed for primary number only; secondary missing",
    "S": "confirmed for primary number only; secondary not confirmed",
    "N": "neither primary nor secondary number confirmed",
}

# USPS Publication 28 style abbreviations (subset covering the
# suffixes/designators seen in people-search address data).
_SUFFIX_MAP: Dict[str, str] = {
    "ALLEY": "ALY", "ANNEX": "ANX", "ARCADE": "ARC", "AVENUE": "AVE",
    "BAYOO": "BYU", "BEACH": "BCH", "BEND": "BND", "BLUFF": "BLF",
    "BOTTOM": "BTM", "BOULEVARD": "BLVD", "BRANCH": "BR",
    "BRIDGE": "BRG", "BROOK": "BRK", "BYPASS": "BYP", "CAMP": "CP",
    "CANYON": "CYN", "CAPE": "CPE", "CAUSEWAY": "CSWY",
    "CENTER": "CTR", "CIRCLE": "CIR", "CLIFF": "CLF", "CLUB": "CLB",
    "COMMON": "CMN", "CORNER": "COR", "COURSE": "CRSE",
    "COURT": "CT", "COVE": "CV", "CREEK": "CRK", "CRESCENT": "CRES",
    "CREST": "CRST", "CROSSING": "XING", "CROSSROAD": "XRD",
    "CURVE": "CURV", "DALE": "DL", "DAM": "DM", "DIVIDE": "DV",
    "DRIVE": "DR", "ESTATE": "EST", "EXPRESSWAY": "EXPY",
    "EXTENSION": "EXT", "FALL": "FALL", "FERRY": "FRY",
    "FIELD": "FLD", "FLAT": "FLT", "FORD": "FRD", "FOREST": "FRST",
    "FORGE": "FRG", "FORK": "FRK", "FORT": "FT", "FREEWAY": "FWY",
    "GARDEN": "GDN", "GATEWAY": "GTWY", "GLEN": "GLN",
    "GREEN": "GRN", "GROVE": "GRV", "HARBOR": "HBR", "HAVEN": "HVN",
    "HEIGHTS": "HTS", "HIGHWAY": "HWY", "HILL": "HL",
    "HOLLOW": "HOLW", "INLET": "INLT", "ISLAND": "IS",
    "JUNCTION": "JCT", "KEY": "KY", "KNOLL": "KNL", "LAKE": "LK",
    "LANDING": "LNDG", "LANE": "LN", "LIGHT": "LGT", "LOAF": "LF",
    "LOCK": "LCK", "LODGE": "LDG", "LOOP": "LOOP", "MALL": "MALL",
    "MANOR": "MNR", "MEADOW": "MDW", "MEWS": "MEWS", "MILL": "ML",
    "MISSION": "MSN", "MOUNT": "MT", "MOUNTAIN": "MTN",
    "NECK": "NCK", "ORCHARD": "ORCH", "OVAL": "OVAL",
    "OVERPASS": "OPAS", "PARK": "PARK", "PARKWAY": "PKWY",
    "PASS": "PASS", "PATH": "PATH", "PIKE": "PIKE", "PINE": "PNE",
    "PLACE": "PL", "PLAIN": "PLN", "PLAZA": "PLZ", "POINT": "PT",
    "PORT": "PRT", "PRAIRIE": "PR", "RAMP": "RAMP", "RANCH": "RNCH",
    "RAPID": "RPD", "REST": "RST", "RIDGE": "RDG", "RIVER": "RIV",
    "ROAD": "RD", "ROW": "ROW", "RUE": "RUE", "RUN": "RUN",
    "SHOAL": "SHL", "SHORE": "SHR", "SKYWAY": "SKWY",
    "SPRING": "SPG", "SQUARE": "SQ", "STATION": "STA",
    "STRAVENUE": "STRA", "STREAM": "STRM", "STREET": "ST",
    "SUMMIT": "SMT", "TERRACE": "TER", "THROUGHWAY": "TRWY",
    "TRACE": "TRCE", "TRACK": "TRAK", "TRAFFICWAY": "TRFY",
    "TRAIL": "TRL", "TUNNEL": "TUNL", "TURNPIKE": "TPKE",
    "UNDERPASS": "UPAS", "UNION": "UN", "VALLEY": "VLY",
    "VIA": "VIA", "VIEW": "VW", "VILLAGE": "VLG", "VILLE": "VL",
    "VISTA": "VIS", "WALK": "WALK", "WALL": "WALL", "WAY": "WAY",
    "WELL": "WL",
}
_DIRECTIONAL_MAP: Dict[str, str] = {
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
    "NORTHEAST": "NE", "NORTHWEST": "NW", "SOUTHEAST": "SE",
    "SOUTHWEST": "SW",
}
_UNIT_MAP: Dict[str, str] = {
    "APARTMENT": "APT", "APT": "APT", "BASEMENT": "BSMT",
    "BUILDING": "BLDG", "DEPARTMENT": "DEPT", "DEPT": "DEPT",
    "FLOOR": "FL", "FRONT": "FRNT", "HANGAR": "HNGR", "KEY": "KEY",
    "LOT": "LOT", "LOWER": "LOWR", "OFFICE": "OFC",
    "PENTHOUSE": "PH", "PIER": "PIER", "REAR": "REAR",
    "ROOM": "RM", "SIDE": "SIDE", "SLIP": "SLIP", "SPACE": "SPC",
    "STOP": "STOP", "SUITE": "STE", "STE": "STE", "TRAILER": "TRLR",
    "UNIT": "UNIT", "UPPER": "UPPR",
}
_STATE_MAP: Dict[str, str] = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ",
    "ARKANSAS": "AR", "CALIFORNIA": "CA", "COLORADO": "CO",
    "CONNECTICUT": "CT", "DELAWARE": "DE",
    "DISTRICT OF COLUMBIA": "DC", "FLORIDA": "FL", "GEORGIA": "GA",
    "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN",
    "IOWA": "IA", "KANSAS": "KS", "KENTUCKY": "KY",
    "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD",
    "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN",
    "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT",
    "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH",
    "NEW JERSEY": "NJ", "NEW MEXICO": "NM", "NEW YORK": "NY",
    "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH",
    "OKLAHOMA": "OK", "OREGON": "OR", "PENNSYLVANIA": "PA",
    "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX",
    "UTAH": "UT", "VERMONT": "VT", "VIRGINIA": "VA",
    "WASHINGTON": "WA", "WEST VIRGINIA": "WV", "WISCONSIN": "WI",
    "WYOMING": "WY", "AMERICAN SAMOA": "AS", "GUAM": "GU",
    "NORTHERN MARIANA ISLANDS": "MP", "PUERTO RICO": "PR",
    "VIRGIN ISLANDS": "VI", "U S VIRGIN ISLANDS": "VI",
}
_US_COUNTRY_VALUES = {"US", "USA", "UNITED STATES",
                      "UNITED STATES OF AMERICA"}
_ZIP_RE = re.compile(r"\b(\d{5})(?:-(\d{4}))?\b")
_PO_BOX_RE = re.compile(
    r"^(?:P\s*O|PO|POB|POST\s+OFFICE)\s+BOX\s+([A-Z0-9-]+)$"
)


def _text(value: Any) -> str:
    """Coerce a value to a stripped string ("" for None)."""
    return str(value or "").strip()


def now_iso() -> str:
    """Current UTC time as an ISO 8601 string (collected_at)."""
    return datetime.now(timezone.utc).isoformat()


def evidence_sha256(payload: Any) -> str:
    """SHA-256 of canonical JSON for an evidence payload.

    Args:
        payload: JSON-serializable evidence (raw USPS response
            dict, or the local standardization record).

    Returns:
        Lowercase hex digest over sorted-key, compact JSON so
        the same evidence always hashes identically.
    """
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_state(state: Any) -> str:
    """Normalize a state name/code to its USPS abbreviation.

    Args:
        state: Two-letter code or full state/territory name.

    Returns:
        Uppercase abbreviation, or the uppercased input when it
        is not recognized (never guessed).
    """
    text = re.sub(r"[^A-Z ]+", " ", _text(state).upper())
    text = " ".join(text.split())
    if len(text) == 2:
        return text
    return _STATE_MAP.get(text, text)


def is_us_country(country: Any, state: Any = "", zip_code: Any = "") -> bool:
    """Whether an address should be treated as US-domestic.

    Args:
        country: Country name/code from the Location node.
        state: State code/name, when known.
        zip_code: ZIP/postal code, when known.

    Returns:
        True for explicit US values, or (country empty) a
        5-digit ZIP / recognized state. An explicit non-US
        country always wins: USPS validation is domestic-only.
    """
    country_text = " ".join(_text(country).upper().split())
    if country_text:
        return country_text in _US_COUNTRY_VALUES
    if _ZIP_RE.search(_text(zip_code)):
        return True
    return normalize_state(state) in set(_STATE_MAP.values())


def _standardize_street(street: str) -> Tuple[str, str, List[str]]:
    """Standardize one street line; split off a secondary unit.

    Args:
        street: Raw street address text.

    Returns:
        ``(primary, secondary, warnings)`` in USPS style:
        uppercase, no punctuation, Pub 28 suffix/directional
        abbreviations, unit designator normalized (``APT 4B``).
    """
    warnings: List[str] = []
    text = _text(street).upper()
    text = text.replace("#", " # ")
    text = re.sub(r"[^A-Z0-9#\-/ ]+", " ", text)
    text = " ".join(text.split())

    po_box = _PO_BOX_RE.match(text)
    if po_box:
        return f"PO BOX {po_box.group(1)}", "", warnings

    tokens = text.split()
    secondary = ""
    # Split a trailing unit: "... APT 4B", "... STE 200", "... # 4B".
    for idx, token in enumerate(tokens):
        if token == "#" and idx + 1 < len(tokens) and idx > 0:
            secondary = " ".join(tokens[idx + 1:])
            tokens = tokens[:idx]
            break
        if token in _UNIT_MAP and idx > 0 and idx + 1 < len(tokens):
            secondary = " ".join(
                [_UNIT_MAP[token]] + tokens[idx + 1:]
            )
            tokens = tokens[:idx]
            break

    standardized: List[str] = []
    for idx, token in enumerate(tokens):
        if token in _DIRECTIONAL_MAP and (
            idx <= 1 or idx == len(tokens) - 1
        ):
            # Pre/post-directionals only; a mid-name "North"
            # (e.g. "123 Northgate North Rd" handled by suffix
            # position) is a street name, not a directional.
            standardized.append(_DIRECTIONAL_MAP[token])
        elif token in _SUFFIX_MAP and idx == len(tokens) - 1:
            standardized.append(_SUFFIX_MAP[token])
        elif token in _SUFFIX_MAP and idx == len(tokens) - 2 and (
            tokens[-1] in _DIRECTIONAL_MAP
            or tokens[-1] in {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}
        ):
            standardized.append(_SUFFIX_MAP[token])
        else:
            standardized.append(token)
    primary = " ".join(standardized)
    if primary and not re.match(r"^\d", primary):
        warnings.append("no house number")
    if not primary:
        warnings.append("empty street address")
    return primary, secondary, warnings


def standardize_local(
    address: Any,
    city: Any = "",
    state: Any = "",
    zip_code: Any = "",
    country: Any = "",
) -> Dict[str, Any]:
    """Deterministic local USPS-style standardization (no network).

    Formatting only: abbreviations, casing, unit split, state
    abbreviation, ZIP parsing. A ZIP+4 is carried through only
    when the input already had one (flagged unverified); it is
    never derived locally, and deliverability is never claimed.

    Args:
        address: Street address text.
        city: City name.
        state: State code or name.
        zip_code: ZIP or ZIP+4 text.
        country: Country name/code.

    Returns:
        Dict with ``street_address``, ``secondary_address``,
        ``city``, ``state``, ``zip5``, ``zip_plus4``,
        ``zip_plus4_unverified``, ``one_line``, ``is_po_box``,
        ``has_house_number``, and ``warnings``.
    """
    warnings: List[str] = []
    street, secondary, street_warnings = _standardize_street(
        _text(address)
    )
    warnings.extend(street_warnings)
    city_text = " ".join(
        re.sub(r"[^A-Z0-9 ]+", " ", _text(city).upper()).split()
    )
    if not city_text:
        warnings.append("no city")
    state_text = normalize_state(state)
    if not state_text:
        warnings.append("no state")

    zip5 = ""
    zip_plus4 = ""
    zip_match = _ZIP_RE.search(_text(zip_code))
    if zip_match:
        zip5 = zip_match.group(1)
        zip_plus4 = zip_match.group(2) or ""
    elif _text(zip_code):
        warnings.append(f"unparseable ZIP: {_text(zip_code)!r}")
    else:
        warnings.append("no ZIP")

    zip_display = zip5 + (f"-{zip_plus4}" if zip_plus4 else "")
    last_line = " ".join(
        part for part in (city_text, state_text, zip_display) if part
    )
    street_line = " ".join(
        part for part in (street, secondary) if part
    )
    one_line = ", ".join(
        part for part in (street_line, last_line) if part
    )
    return {
        "street_address": street,
        "secondary_address": secondary,
        "city": city_text,
        "state": state_text,
        "zip5": zip5,
        "zip_plus4": zip_plus4,
        "zip_plus4_unverified": bool(zip_plus4),
        "one_line": one_line,
        "is_po_box": street.startswith("PO BOX "),
        "has_house_number": bool(re.match(r"^\d", street)),
        "country": _text(country),
        "warnings": warnings,
    }


def parse_usps_response(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Map a USPS Addresses v3 response to observation fields.

    Args:
        payload: Decoded JSON from ``GET /addresses/v3/address``
            (shape per USPS api-examples: ``address``,
            ``additionalInfo``, ``corrections``, ``matches``).

    Returns:
        Dict with standardized components, ``zip_plus4``,
        delivery-point indicators, ``dpv_confirmation`` +
        ``dpv_meaning``, corrections/matches, and ``one_line``.
        Missing fields stay empty; nothing is inferred.
    """
    address = payload.get("address") or {}
    info = payload.get("additionalInfo") or {}
    street = _text(address.get("streetAddress"))
    secondary = _text(address.get("secondaryAddress"))
    city = _text(address.get("city"))
    state = _text(address.get("state"))
    zip5 = _text(address.get("ZIPCode"))
    zip_plus4 = _text(address.get("ZIPPlus4"))
    zip_display = zip5 + (f"-{zip_plus4}" if zip_plus4 else "")
    street_line = " ".join(p for p in (street, secondary) if p)
    last_line = " ".join(p for p in (city, state, zip_display) if p)
    dpv = _text(info.get("DPVConfirmation")).upper()
    return {
        "firm": _text(payload.get("firm")),
        "street_address": street,
        "secondary_address": secondary,
        "city": city,
        "state": state,
        "zip5": zip5,
        "zip_plus4": zip_plus4,
        "one_line": ", ".join(
            p for p in (street_line, last_line) if p
        ),
        "delivery_point": _text(info.get("deliveryPoint")),
        "carrier_route": _text(info.get("carrierRoute")),
        "dpv_confirmation": dpv,
        "dpv_meaning": DPV_MEANINGS.get(dpv, ""),
        "dpv_cmra": _text(info.get("DPVCMRA")).upper(),
        "business": _text(info.get("business")).upper(),
        "central_delivery_point": _text(
            info.get("centralDeliveryPoint")
        ).upper(),
        "vacant": _text(info.get("vacant")).upper(),
        "corrections": payload.get("corrections") or [],
        "matches": payload.get("matches") or [],
    }


def api_base_for(environment: str) -> Optional[str]:
    """USPS API base URL for an environment name.

    Args:
        environment: ``production`` or ``test`` (TEM).

    Returns:
        Base URL, or None for an unrecognized value (fail-closed:
        the caller closes incomplete instead of guessing a host).
    """
    env = _text(environment).lower() or "production"
    if env == "production":
        return API_BASE_PRODUCTION
    if env in {"test", "tem", "testing"}:
        return API_BASE_TEST
    return None


def _failure(
    cause: str, reason: str, status: int = 0
) -> Dict[str, Any]:
    """Build a fail-closed outcome dict for the fetch helpers."""
    return {
        "ok": False,
        "cause": cause,
        "reason": reason,
        "status": status,
        "payload": None,
        "evidence_sha256": "",
    }


def fetch_oauth_token(
    consumer_key: str,
    consumer_secret: str,
    *,
    base_url: str = API_BASE_PRODUCTION,
    session: Any = None,
    timeout: int = HTTP_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Exchange USPS consumer credentials for an OAuth token.

    Only called when Mat-approved credentials are configured;
    the secret is sent to USPS over TLS and never logged.

    Args:
        consumer_key: USPS Consumer Key (OAuth client_id).
        consumer_secret: USPS Consumer Secret (client_secret).
        base_url: API base (production or TEM).
        session: Requests-like session (injectable for tests).
        timeout: HTTP timeout in seconds.

    Returns:
        ``{"ok": True, "access_token": str, "expires_in": ...}``
        or a fail-closed ``{"ok": False, "cause", "reason"}``.
    """
    http = session or requests
    try:
        response = http.post(
            f"{base_url}{TOKEN_PATH}",
            json={
                "client_id": consumer_key,
                "client_secret": consumer_secret,
                "grant_type": "client_credentials",
            },
            headers={
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - named cause, no retry
        return _failure(
            CAUSE_UNREACHABLE, f"USPS token request failed: {exc}"
        )
    status = int(getattr(response, "status_code", 0) or 0)
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        payload = {}
    if status == 200 and payload.get("access_token"):
        return {
            "ok": True,
            "access_token": str(payload["access_token"]),
            "expires_in": payload.get("expires_in"),
            "status": status,
        }
    if status in {401, 403}:
        return _failure(
            CAUSE_AUTH_FAILED,
            "USPS rejected the consumer credentials "
            f"(HTTP {status}); check the app registration, "
            "CRID/MID claims, and Addresses API license status",
            status,
        )
    if status == 429:
        return _failure(
            CAUSE_RATE_LIMITED,
            "USPS token endpoint rate limit (HTTP 429); not retried",
            status,
        )
    return _failure(
        CAUSE_API_ERROR,
        f"USPS token request failed (HTTP {status})",
        status,
    )


def fetch_usps_validation(
    standardized: Dict[str, Any],
    *,
    access_token: str,
    base_url: str = API_BASE_PRODUCTION,
    session: Any = None,
    timeout: int = HTTP_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """One USPS Addresses v3 validation call (no retry loop).

    Args:
        standardized: Output of :func:`standardize_local` (the
            street/city/state/ZIP sent to USPS).
        access_token: OAuth bearer token from
            :func:`fetch_oauth_token`.
        base_url: API base (production or TEM).
        session: Requests-like session (injectable for tests).
        timeout: HTTP timeout in seconds.

    Returns:
        ``{"ok": True, "payload", "parsed", "evidence_sha256"}``
        or a fail-closed failure dict with a named cause. A 429
        is a hard stop for the batch (caller must not continue).
    """
    params: Dict[str, str] = {
        "streetAddress": standardized.get("street_address") or ""
    }
    if standardized.get("secondary_address"):
        params["secondaryAddress"] = standardized["secondary_address"]
    if standardized.get("city"):
        params["city"] = standardized["city"]
    if standardized.get("state"):
        params["state"] = standardized["state"]
    if standardized.get("zip5"):
        params["ZIPCode"] = standardized["zip5"]

    http = session or requests
    try:
        response = http.get(
            f"{base_url}{ADDRESS_PATH}",
            params=params,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {access_token}",
                "User-Agent": USER_AGENT,
            },
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - named cause, no retry
        return _failure(
            CAUSE_UNREACHABLE, f"USPS address request failed: {exc}"
        )
    status = int(getattr(response, "status_code", 0) or 0)
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        payload = {}
    if status == 200 and isinstance(payload, dict) and payload.get(
        "address"
    ):
        return {
            "ok": True,
            "status": status,
            "payload": payload,
            "parsed": parse_usps_response(payload),
            "evidence_sha256": evidence_sha256(payload),
        }
    if status in {401, 403}:
        return _failure(
            CAUSE_AUTH_FAILED,
            "USPS Addresses API rejected the token "
            f"(HTTP {status}); the app may lack the Addresses "
            "product, CRID/MID claims, or a signed license",
            status,
        )
    if status == 429:
        return _failure(
            CAUSE_RATE_LIMITED,
            "USPS Addresses API rate limit (HTTP 429); not retried",
            status,
        )
    if status == 404:
        return _failure(
            CAUSE_NO_MATCH,
            "USPS found no matching delivery point (HTTP 404)",
            status,
        )
    if status == 400:
        return _failure(
            CAUSE_INVALID_INPUT,
            "USPS rejected the address input (HTTP 400); street "
            "plus city/state or ZIP are required",
            status,
        )
    return _failure(
        CAUSE_API_ERROR,
        f"USPS Addresses API error (HTTP {status})",
        status,
    )


def build_observation(
    *,
    input_address: Dict[str, Any],
    local: Dict[str, Any],
    status: str,
    cause: str = "",
    usps: Optional[Dict[str, Any]] = None,
    evidence_hash: str = "",
    collected_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the standardized-address observation record.

    The observation is deliverability-scoped by construction:
    ``kind`` and ``source`` say so explicitly, and
    ``residency_evidence`` is False so no downstream consumer
    can mistake a delivery point for proof of residence.

    Args:
        input_address: Raw Location fields as received.
        local: :func:`standardize_local` output.
        status: ``usps_validated`` / ``usps_not_confirmed`` /
            ``local_standardization_only`` / ``not_checked``.
        cause: Named incomplete cause, when applicable.
        usps: :func:`parse_usps_response` output, when USPS ran.
        evidence_hash: SHA-256 of the evidence payload; derived
            from the local record when not supplied.
        collected_at: ISO timestamp (injectable for tests).

    Returns:
        JSON-safe observation dict for node props / evidence.
    """
    standardized = usps if usps else local
    if not evidence_hash:
        evidence_hash = evidence_sha256(
            {"input": input_address, "local": local, "status": status}
        )
    return {
        "kind": "deliverability_validation_not_residency",
        "source": SOURCE_USPS if usps else SOURCE_LOCAL,
        "residency_evidence": False,
        "status": status,
        "cause": cause,
        "collected_at": collected_at or now_iso(),
        "input": input_address,
        "standardized_address": standardized.get("one_line") or "",
        "street_address": standardized.get("street_address") or "",
        "secondary_address": standardized.get("secondary_address")
        or "",
        "city": standardized.get("city") or "",
        "state": standardized.get("state") or "",
        "zip5": standardized.get("zip5") or "",
        "zip_plus4": standardized.get("zip_plus4") or "",
        "zip_plus4_verified": bool(usps and usps.get("zip_plus4")),
        "dpv_confirmation": (usps or {}).get("dpv_confirmation") or "",
        "dpv_meaning": (usps or {}).get("dpv_meaning") or "",
        "delivery_point": (usps or {}).get("delivery_point") or "",
        "carrier_route": (usps or {}).get("carrier_route") or "",
        "dpv_cmra": (usps or {}).get("dpv_cmra") or "",
        "business": (usps or {}).get("business") or "",
        "vacant": (usps or {}).get("vacant") or "",
        "central_delivery_point": (usps or {}).get(
            "central_delivery_point"
        )
        or "",
        "corrections": (usps or {}).get("corrections") or [],
        "matches": (usps or {}).get("matches") or [],
        "local_warnings": local.get("warnings") or [],
        "evidence_sha256": evidence_hash,
        "note": (
            "USPS validation proves a delivery point exists; it "
            "does not prove any person resides at this address."
        ),
    }
