"""Tests for the Indiana voter-registration enricher slice.

Fixture-only: no live portal queries. Covers the seed gate
(full DOB + county, never guessed), deterministic result
parsing, wrong-person rejection, DOB redaction, evidence
hashing, tier-1 address-verdict classification, guidance/
posture registration, and the host-API endpoint contract.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "host-api"))

import indiana_voter as voter  # noqa: E402

FOUND_TEXT = """Voter Registration Record
Voter Name: JANE Q PUBLIC
Registration Status: Active
Registration Date: 03/14/2019
County: VIGO
Precinct: Harrison 12
Township: Harrison
Congressional District: 8
State Senate District: 38
State House District: 43
Residence Address: 123 Main St, Terre Haute, IN 47805
Mailing Address: PO Box 9, Terre Haute, IN 47808
Date of Birth: 01/02/1980
Polling Place: Vigo County Annex
"""

NOT_FOUND_TEXT = """Tell us about yourself.
No record found matching the information provided.
"""

BLOCKED_TEXT = "Please complete the CAPTCHA to continue."


def test_county_normalization() -> None:
    """92 counties; portal upper-case and variants fold."""
    assert len(voter.INDIANA_COUNTIES) == 92
    assert voter.normalize_county("VIGO") == "Vigo"
    assert voter.normalize_county("Vigo County") == "Vigo"
    assert voter.normalize_county("ST. JOSEPH") == "St. Joseph"
    assert voter.normalize_county("LAPORTE") == "LaPorte"
    assert voter.normalize_county("Cook") is None
    assert voter.normalize_county("") is None
    assert voter.normalize_county(None) is None


def test_full_dob_gate() -> None:
    """Partial birth data never qualifies; nothing is guessed."""
    assert voter.parse_dob("1980-01-02") is not None
    assert voter.parse_dob("01/02/1980") is not None
    assert voter.parse_dob("1980") is None
    assert voter.parse_dob("1980-01") is None
    assert voter.parse_dob("01/1980") is None
    assert voter.parse_dob("") is None
    assert voter.parse_dob("2999-01-01") is None


def test_lookup_seed_gate_before_any_submission() -> None:
    """Missing DOB/county/name raises named cause, no browser."""
    for args, cause in (
        (("Jane", "Public", "1980", "Vigo"), "missing_full_dob"),
        (("Jane", "Public", None, "Vigo"), "missing_full_dob"),
        (("Jane", "Public", "1980-01-02", ""), "missing_county"),
        (("Jane", "Public", "1980-01-02", "Cook"), "missing_county"),
        (("", "Public", "1980-01-02", "Vigo"), "missing_name"),
    ):
        try:
            voter.lookup_voter(*args)
        except voter.IndianaVoterError as exc:
            assert exc.cause == cause, (args, exc.cause)
        else:  # pragma: no cover - gate must raise
            raise AssertionError(f"gate did not raise for {args}")


def test_parse_found_record() -> None:
    """Label/value parsing; DOB label dropped, dates normalized."""
    parsed = voter.parse_result_text(FOUND_TEXT)
    assert parsed["found"] is True
    record = parsed["record"]
    assert record["registration_status"] == "Active"
    assert record["registration_date"] == "2019-03-14"
    assert record["county"] == "Vigo"
    assert record["precinct"] == "Harrison 12"
    assert record["residence_address"].startswith("123 Main St")
    assert "1980" not in str(record)
    assert "birth" not in str(record).lower()


def test_parse_table_tab_rows() -> None:
    """Table rows render as tab-separated label/value lines."""
    text = (
        "Registration Status\tInactive\n"
        "County\tMARION\n"
        "Residence Address\t9 Elm St, Indianapolis, IN 46204\n"
    )
    parsed = voter.parse_result_text(text)
    assert parsed["found"] is True
    assert parsed["record"]["registration_status"] == "Inactive"
    assert parsed["record"]["county"] == "Marion"


def test_parse_not_found_and_blocked() -> None:
    """No-match and challenge pages are named outcomes."""
    assert voter.parse_result_text(NOT_FOUND_TEXT)["found"] is False
    blocked = voter.parse_result_text(BLOCKED_TEXT)
    assert blocked["blocked"] is True
    assert blocked["found"] is False


def test_verify_record_wrong_person_guard() -> None:
    """Name/county disagreement rejects; agreement verifies."""
    record = voter.parse_result_text(FOUND_TEXT)["record"]
    ok = voter.verify_record(record, "Jane", "Public", "Vigo")
    assert ok["verified"] is True
    bad_name = voter.verify_record(record, "John", "Public", "Vigo")
    assert bad_name["verified"] is False
    bad_county = voter.verify_record(record, "Jane", "Public", "Clay")
    assert bad_county["verified"] is False


def test_redact_dob_and_evidence_hash() -> None:
    """Captured text and hashes never carry the birth date."""
    from datetime import date

    redacted = voter.redact_dob(
        "DOB 01/02/1980 and 1980-01-02", date(1980, 1, 2)
    )
    assert "1980" not in redacted
    record = voter.parse_result_text(FOUND_TEXT)["record"]
    digest = voter.evidence_sha256(record)
    assert len(digest) == 64
    assert digest == voter.evidence_sha256(dict(record))


def test_split_address() -> None:
    """Residence address splits for the Location node."""
    parts = voter.split_address(
        "123 Main St, Terre Haute, IN 47805-1234"
    )
    assert parts == {
        "street": "123 Main St",
        "city": "Terre Haute",
        "state": "IN",
        "zip": "47805",
    }
    assert voter.split_address("")["street"] == ""


def test_source_classifies_tier1_for_address_verdict() -> None:
    """indiana_voter_registration is tier-1 official evidence."""
    services = (
        ROOT / "flowsint-core" / "src" / "flowsint_core"
        / "core" / "services"
    )
    spec = importlib.util.spec_from_file_location(
        "address_verdict_under_test", services / "address_verdict.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.classify_source_tier(voter.SOURCE) == 1
    # Active voter record (tier-1, dated at collection) plus one
    # aggregator listing verifies current; voter alone does not.
    evidence = [
        {
            "address": "123 Main St, Terre Haute, IN 47805",
            "source": voter.SOURCE,
            "valid_from": "2019-03-14",
            "last_reported": "2026-12-15",
            "is_current": True,
        },
        {
            "address": "123 Main Street, Terre Haute, IN 47805",
            "source": "TruePeopleSearch",
            "is_current": True,
        },
    ]
    from datetime import date

    result = module.score_address_evidence(
        evidence, today=date(2026, 12, 15)
    )
    assert result["verdict"]["category"] == "verified_current"
    alone = module.score_address_evidence(
        evidence[:1], today=date(2026, 12, 15)
    )
    assert alone["verdict"]["category"] != "verified_current"


def test_guidance_and_posture_registered() -> None:
    """Guidance + posture carry the new enricher (120 total merged)."""
    services = (
        ROOT / "flowsint-core" / "src" / "flowsint_core"
        / "core" / "services"
    )
    for pkg in (
        "flowsint_core", "flowsint_core.core",
        "flowsint_core.core.services",
    ):
        module = types.ModuleType(pkg)
        module.__path__ = []  # type: ignore[attr-defined]
        sys.modules.setdefault(pkg, module)

    def load(name: str, filename: str) -> types.ModuleType:
        spec = importlib.util.spec_from_file_location(
            name, services / filename
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    posture = load(
        "flowsint_core.core.services.enricher_posture",
        "enricher_posture.py",
    )
    guidance = load(
        "flowsint_core.core.services.enricher_guidance",
        "enricher_guidance.py",
    )
    assert "individual_to_indiana_voter" in guidance.GUIDANCE
    assert "individual_to_indiana_voter" in posture.POSTURES
    assert len(guidance.GUIDANCE) == len(posture.POSTURES) == 120
    entry = guidance.GUIDANCE["individual_to_indiana_voter"]
    blob = " ".join(entry[1] + entry[4]).lower()
    assert "date of birth" in blob or "dob" in blob


def test_host_endpoint_contract() -> None:
    """Host handler validates, never echoes DOB, shapes errors."""
    import tps_host_api as host_api

    assert "/trigger-indiana-voter" in host_api.HANDLERS
    assert "/trigger-indiana-voter" in host_api._ERROR_SHAPES
    import locks as host_locks

    assert (
        host_locks.lock_for_endpoint("/trigger-indiana-voter")
        == "chrome_cdp"
    )
    fake_result = {
        "status": "found",
        "record": {
            "registration_status": "Active",
            "county": "Vigo",
            "residence_address": "123 Main St, Terre Haute, IN 47805",
        },
        "extra_fields": {},
        "verification": {"verified": True, "reasons": [], "rejects": []},
        "evidence_sha256": "a" * 64,
        "searched": {
            "first_name": "Jane", "last_name": "Public",
            "county": "Vigo",
        },
        "source": voter.SOURCE,
        "source_url": voter.PORTAL_URL,
        "collected_at": "2026-12-15T00:00:00+00:00",
    }
    def fake_lookup(first, last, dob, county):
        if not dob:
            raise voter.IndianaVoterError(
                "missing_full_dob", "full DOB required"
            )
        return fake_result

    fake_module = types.SimpleNamespace(
        lookup_voter=mock.Mock(side_effect=fake_lookup),
        split_address=voter.split_address,
        IndianaVoterError=voter.IndianaVoterError,
    )
    with mock.patch.object(
        host_api, "_import_scraper", return_value=fake_module
    ):
        status, payload = host_api.dispatch(
            "/trigger-indiana-voter",
            {
                "first": "Jane",
                "last": "Public",
                "date_of_birth": "1980-01-02",
                "county": "Vigo",
            },
        )
    assert status == 200
    assert payload["status"] == "found"
    assert payload["address_parts"]["city"] == "Terre Haute"
    assert "1980" not in str(payload)
    # Missing DOB is a validation-shaped incomplete, not a crash.
    with mock.patch.object(
        host_api, "_import_scraper", return_value=fake_module
    ):
        status, payload = host_api.dispatch(
            "/trigger-indiana-voter",
            {"first": "Jane", "last": "Public", "county": "Vigo"},
        )
    assert payload["status"] == "incomplete"
    assert payload["cause"] == "missing_full_dob"


MYHOME_TEXT = """Welcome JANE Q PUBLIC!
You are registered to vote in VIGO County at 123 Main St, Terre Haute, IN 47805-1234.
Voting Status : Active
Township : Harrison
Precinct : HARRISON-A
Election Districts
STATEWIDE:\tINDIANA
CONGRESSIONAL:\t8
STATE SENATE:\t38
STATE HOUSE:\t43
COUNTY:\tVIGO
PRECINCT:\tHARRISON-A
"""

PORTAL_NOT_FOUND_TEXT = """Search Results
error_outlineWe could not find voter registration from the information you entered.
Information Entered
JANE
PUBLIC
VIGO
"""


def test_parse_myhome_record_page() -> None:
    """MyHome layout (live 2026-12-26) parses as found."""
    parsed = voter.parse_result_text(MYHOME_TEXT)
    assert parsed["found"] is True
    record = parsed["record"]
    assert record["voter_name"] == "JANE Q PUBLIC"
    assert record["registration_status"] == "Active"
    assert record["county"] == "Vigo"
    assert record["residence_address"].startswith("123 Main St")
    assert record["precinct"] == "HARRISON-A"
    assert record["congressional_district"] == "8"
    assert record["state_senate_district"] == "38"
    assert record["state_house_district"] == "43"


def test_parse_portal_not_found_wording() -> None:
    """Portal no-match wording is not_found, never found."""
    parsed = voter.parse_result_text(PORTAL_NOT_FOUND_TEXT)
    assert parsed["found"] is False
    assert parsed["not_found"] is True
