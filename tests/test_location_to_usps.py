"""Tests for the USPS address-validation enricher (location_to_usps).

Covers deterministic local standardization, the registration
gate (no credentials -> local standardization + incomplete
``usps_registration_required``), the config-gated USPS Addresses
v3 client against the documented response shape (fixture from
USPS api-examples), fail-closed auth/rate-limit/DPV paths, and
the address-verdict guarantee that deliverability evidence never
counts as residency corroboration. Network is mocked at the
requests/session boundary; no USPS registration or live call.
"""
from __future__ import annotations

import asyncio
import os

# Enricher base builds a (lazy) Neo4j graph service; dummy
# credentials keep construction offline in unit tests.
os.environ.setdefault("NEO4J_URI_BOLT", "bolt://localhost:7687")
os.environ.setdefault("NEO4J_USERNAME", "neo4j")
os.environ.setdefault("NEO4J_PASSWORD", "test")
import json
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

# flowsint_core first: importing flowsint_enrichers first hits
# the core<->enrichers circular import (registry via celery).
import flowsint_core  # noqa: F401
from flowsint_enrichers import usps_address as usps
from flowsint_enrichers.location.location_to_usps import (
    LocationToUspsEnricher,
)
from flowsint_types import Location

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _fixture_payload() -> Dict[str, Any]:
    """Documented USPS v3 example response (see fixture note)."""
    payload = json.loads(
        (FIXTURES / "usps_address_v3_response.json").read_text()
    )
    payload.pop("_provenance", None)
    return payload


def _location(**overrides: Any) -> Location:
    """A Terre Haute Location node for enricher tests."""
    fields: Dict[str, Any] = {
        "address": "100 South 7th Street, Apartment 4B",
        "city": "Terre Haute",
        "state": "Indiana",
        "zip": "47807",
        "country": "US",
    }
    fields.update(overrides)
    return Location(**fields)


class _FakeResponse:
    """Minimal requests.Response double."""

    def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Dict[str, Any]:
        """Decoded JSON body."""
        return self._payload


class _FakeSession:
    """Records calls; returns queued responses in order."""

    def __init__(self, responses: List[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        """Record a POST and return the next queued response."""
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self._responses.pop(0)

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        """Record a GET and return the next queued response."""
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self._responses.pop(0)


# --- Local standardization -------------------------------------------


def test_local_standardization_suffix_directional_unit_state() -> None:
    """Pub 28 abbreviations, unit split, state name -> code."""
    result = usps.standardize_local(
        "100 South 7th Street, Apartment 4B",
        city="Terre Haute",
        state="Indiana",
        zip_code="47807",
        country="US",
    )
    assert result["street_address"] == "100 S 7TH ST"
    assert result["secondary_address"] == "APT 4B"
    assert result["city"] == "TERRE HAUTE"
    assert result["state"] == "IN"
    assert result["zip5"] == "47807"
    assert result["zip_plus4"] == ""
    assert result["one_line"] == "100 S 7TH ST APT 4B, TERRE HAUTE IN 47807"
    assert result["has_house_number"] is True
    assert result["warnings"] == []


def test_local_standardization_never_invents_zip_plus4() -> None:
    """Input ZIP+4 is carried unverified; absent stays absent."""
    with_plus4 = usps.standardize_local(
        "3120 M St NW", city="Washington", state="DC",
        zip_code="20007-3704",
    )
    assert with_plus4["zip_plus4"] == "3704"
    assert with_plus4["zip_plus4_unverified"] is True
    without = usps.standardize_local(
        "3120 M Street Northwest", city="Washington", state="DC",
        zip_code="20007",
    )
    assert without["street_address"] == "3120 M ST NW"
    assert without["zip_plus4"] == ""


def test_local_standardization_po_box_and_warnings() -> None:
    """PO Box normalization; vague input warns instead of guessing."""
    po_box = usps.standardize_local(
        "P.O. Box 123", city="Terre Haute", state="IN",
        zip_code="47808",
    )
    assert po_box["street_address"] == "PO BOX 123"
    assert po_box["is_po_box"] is True
    vague = usps.standardize_local("near the river", city="", state="")
    assert vague["has_house_number"] is False
    assert "no house number" in vague["warnings"]
    assert "no city" in vague["warnings"]


def test_is_us_country_explicit_non_us_wins() -> None:
    """A non-US country is never USPS-validated."""
    assert usps.is_us_country("US") is True
    assert usps.is_us_country("", "IN", "47807") is True
    assert usps.is_us_country("Canada", "ON", "47807") is False


# --- USPS v3 parsing / client ----------------------------------------


def test_parse_documented_usps_response() -> None:
    """Fixture parses to standardized address + DPV indicators."""
    parsed = usps.parse_usps_response(_fixture_payload())
    assert parsed["one_line"] == "3120 M ST NW, WASHINGTON DC 20007-3704"
    assert parsed["zip_plus4"] == "3704"
    assert parsed["dpv_confirmation"] == "Y"
    assert "confirmed" in parsed["dpv_meaning"]
    assert parsed["delivery_point"] == "20"
    assert parsed["carrier_route"] == "C036"
    assert parsed["business"] == "Y"
    assert parsed["vacant"] == "N"
    assert parsed["matches"][0]["code"] == "31"


def test_fetch_validation_success_and_evidence_hash() -> None:
    """Config-gated client sends bearer token; hash is stable."""
    session = _FakeSession([_FakeResponse(200, _fixture_payload())])
    local = usps.standardize_local(
        "3120 M St", city="Washington", state="DC", zip_code="20007"
    )
    outcome = usps.fetch_usps_validation(
        local, access_token="token-123", session=session
    )
    assert outcome["ok"] is True
    assert outcome["parsed"]["zip_plus4"] == "3704"
    assert outcome["evidence_sha256"] == usps.evidence_sha256(
        _fixture_payload()
    )
    call = session.calls[0]
    assert call["url"].endswith("/addresses/v3/address")
    assert call["headers"]["Authorization"] == "Bearer token-123"
    assert call["params"]["ZIPCode"] == "20007"


def test_fetch_fail_closed_causes() -> None:
    """401/429/404 map to named causes; nothing is fabricated."""
    local = usps.standardize_local(
        "100 S 7th St", city="Terre Haute", state="IN",
        zip_code="47807",
    )
    cases = [
        (401, usps.CAUSE_AUTH_FAILED),
        (403, usps.CAUSE_AUTH_FAILED),
        (429, usps.CAUSE_RATE_LIMITED),
        (404, usps.CAUSE_NO_MATCH),
        (400, usps.CAUSE_INVALID_INPUT),
        (500, usps.CAUSE_API_ERROR),
    ]
    for status, cause in cases:
        session = _FakeSession([_FakeResponse(status, {})])
        outcome = usps.fetch_usps_validation(
            local, access_token="t", session=session
        )
        assert outcome["ok"] is False
        assert outcome["cause"] == cause


def test_oauth_token_exchange_and_auth_failure() -> None:
    """Token exchange posts client credentials; 401 fails closed."""
    ok_session = _FakeSession(
        [_FakeResponse(200, {"access_token": "abc", "expires_in": 28800})]
    )
    token = usps.fetch_oauth_token("key", "secret", session=ok_session)
    assert token["ok"] is True
    assert token["access_token"] == "abc"
    assert ok_session.calls[0]["json"]["grant_type"] == (
        "client_credentials"
    )
    bad_session = _FakeSession([_FakeResponse(401, {})])
    failed = usps.fetch_oauth_token("key", "secret", session=bad_session)
    assert failed["ok"] is False
    assert failed["cause"] == usps.CAUSE_AUTH_FAILED


# --- Enricher behavior -------------------------------------------------


def test_enricher_without_credentials_registration_gate() -> None:
    """No credentials: local standardization + incomplete cause."""
    enricher = LocationToUspsEnricher(params={})
    loc = _location()
    results = asyncio.run(enricher.scan([loc]))
    assert results == [loc]
    outcome = enricher._job_outcome
    assert outcome["status"] == "incomplete"
    assert usps.CAUSE_REGISTRATION_REQUIRED in outcome["reason"]
    assert outcome["sources_unchecked"] == [usps.SOURCE_USPS]
    observation = enricher._extracted_data[0]["observation"]
    assert observation["status"] == "local_standardization_only"
    assert observation["source"] == usps.SOURCE_LOCAL
    assert observation["residency_evidence"] is False
    assert observation["standardized_address"].startswith(
        "100 S 7TH ST APT 4B"
    )
    assert observation["zip_plus4"] == ""
    assert observation["collected_at"]
    assert len(observation["evidence_sha256"]) == 64


def test_enricher_postprocess_never_stamps_residency_source() -> None:
    """Props land in usps_* only; source/sources untouched."""
    enricher = LocationToUspsEnricher(params={})
    loc = _location()
    asyncio.run(enricher.scan([loc]))
    enricher._graph_service = mock.Mock()
    written: List[Location] = []
    enricher.create_node = written.append  # type: ignore[method-assign]
    enricher.postprocess([loc], [loc])
    assert written == [loc]
    assert loc.usps_standardized_address.startswith("100 S 7TH ST")
    assert loc.usps_deliverability_status == (
        "local_standardization_only"
    )
    assert loc.usps_deliverability_source == usps.SOURCE_LOCAL
    assert getattr(loc, "source", None) is None
    assert getattr(loc, "sources", None) is None
    observation = json.loads(loc.usps_deliverability_observation)
    assert observation["kind"] == (
        "deliverability_validation_not_residency"
    )


def test_enricher_with_credentials_validates() -> None:
    """Configured credentials run the real v3 path (mocked HTTP)."""
    enricher = LocationToUspsEnricher(
        params={
            "USPS_CONSUMER_KEY": "key",
            "USPS_CONSUMER_SECRET": "secret",
        }
    )
    loc = _location(
        address="3120 M St NW", city="Washington", state="DC",
        zip="20007",
    )
    with mock.patch.object(
        usps, "fetch_oauth_token",
        return_value={"ok": True, "access_token": "tok"},
    ), mock.patch.object(
        usps, "fetch_usps_validation",
        return_value={
            "ok": True,
            "status": 200,
            "payload": _fixture_payload(),
            "parsed": usps.parse_usps_response(_fixture_payload()),
            "evidence_sha256": usps.evidence_sha256(_fixture_payload()),
        },
    ):
        asyncio.run(enricher.scan([loc]))
    assert not hasattr(enricher, "_job_outcome") or (
        enricher._job_outcome is None
    )
    observation = enricher._extracted_data[0]["observation"]
    assert observation["status"] == "usps_validated"
    assert observation["source"] == usps.SOURCE_USPS
    assert observation["zip_plus4"] == "3704"
    assert observation["zip_plus4_verified"] is True
    assert observation["dpv_confirmation"] == "Y"


def test_enricher_dpv_not_confirmed_is_incomplete() -> None:
    """DPV N is recorded but closes incomplete with named cause."""
    payload = _fixture_payload()
    payload["additionalInfo"]["DPVConfirmation"] = "N"
    enricher = LocationToUspsEnricher(
        params={
            "USPS_CONSUMER_KEY": "key",
            "USPS_CONSUMER_SECRET": "secret",
        }
    )
    with mock.patch.object(
        usps, "fetch_oauth_token",
        return_value={"ok": True, "access_token": "tok"},
    ), mock.patch.object(
        usps, "fetch_usps_validation",
        return_value={
            "ok": True,
            "status": 200,
            "payload": payload,
            "parsed": usps.parse_usps_response(payload),
            "evidence_sha256": usps.evidence_sha256(payload),
        },
    ):
        asyncio.run(enricher.scan([_location()]))
    assert enricher._job_outcome["status"] == "incomplete"
    assert usps.CAUSE_DPV_NOT_CONFIRMED in (
        enricher._job_outcome["reason"]
    )
    observation = enricher._extracted_data[0]["observation"]
    assert observation["status"] == "usps_not_confirmed"


def test_enricher_non_us_and_vague_fail_closed() -> None:
    """Non-US and house-number-less inputs get named causes."""
    enricher = LocationToUspsEnricher(params={})
    asyncio.run(
        enricher.scan(
            [
                _location(country="Canada", state="ON", zip="K1A 0B1"),
                _location(address="Wabash Avenue"),
            ]
        )
    )
    reason = enricher._job_outcome["reason"]
    assert usps.CAUSE_NON_US in reason
    assert usps.CAUSE_INPUT_TOO_VAGUE in reason


def test_guidance_and_posture_registered() -> None:
    """Guidance + posture entries exist (registry coverage)."""
    from flowsint_core.core.services.enricher_guidance import GUIDANCE
    from flowsint_core.core.services.enricher_posture import POSTURES

    assert "location_to_usps" in GUIDANCE
    purpose = GUIDANCE["location_to_usps"][0]
    assert "deliverability" in purpose
    assert "location_to_usps" in POSTURES


# --- Address verdict guardrail -----------------------------------------


def test_verdict_excludes_usps_deliverability_evidence() -> None:
    """USPS evidence alone yields no residency verdict candidate."""
    from flowsint_core.core.services.address_verdict import (
        is_non_residency_source,
        score_address_evidence,
    )

    assert is_non_residency_source(usps.SOURCE_USPS) is True
    assert is_non_residency_source(usps.SOURCE_LOCAL) is True
    assert is_non_residency_source("truepeoplesearch") is False
    result = score_address_evidence(
        [
            {
                "address": "100 S 7th St, Terre Haute, IN 47807",
                "source": usps.SOURCE_USPS,
                "reported_date": "2026-12-01",
                "is_current": True,
            }
        ]
    )
    assert result["candidates"] == []
    assert result["verdict"]["category"] == "no_data"


def test_verdict_usps_does_not_corroborate_aggregator() -> None:
    """USPS + one aggregator still counts as one source unit."""
    from datetime import date

    from flowsint_core.core.services.address_verdict import (
        score_address_evidence,
    )

    result = score_address_evidence(
        [
            {
                "address": "100 S 7th St, Terre Haute, IN 47807",
                "source": "truepeoplesearch",
                "reported_date": "2026-12-01",
            },
            {
                "address": "100 S 7th St, Terre Haute, IN 47807",
                "source": usps.SOURCE_USPS,
                "reported_date": "2026-12-01",
                "is_current": True,
            },
        ],
        today=date(2026, 12, 15),
    )
    assert len(result["candidates"]) == 1
    candidate = result["candidates"][0]
    assert candidate["independent_sources"] == 1
    assert candidate["category"] != "verified_current"
    assert [s["source"] for s in candidate["sources"]] == [
        "truepeoplesearch"
    ]
