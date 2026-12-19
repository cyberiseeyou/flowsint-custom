"""Regression tests: parcel-credit gate on every verdict gather path.

Phase C verification (2026-12-19) found the location-edge parcel
gate working (1818 Spang IGIO context-only) while the seed
verdict still read verified_current A1/85 for 1911 Spang Ave:
inline ``current_address`` gather attributed the address to
every person-level source with empty owner text, and
DLGF-sourced current_address observations on the seed node
bypassed the owner gate. Parcel/assessor evidence must count
as subject residency ONLY on a documented owner/mailing/
occupant name match (or graph OWNS assertion), on every path;
other-owner and empty-owner parcel sources are context only,
never a corroborating unit, never a date source.
"""

from datetime import date
from typing import Any, Dict, List

from flowsint_core.core.services.address_verdict import (
    address_verdict_for_person,
    score_address_evidence,
    verdict_from_dossier_addresses,
)

TODAY = date(2026, 12, 19)
SPANG = "1911 Spang Ave, Terre Haute, IN 47805"
BERTRAND = "3930 Bertrand Rd, Indianapolis, IN 46222"
OTHER_OWNER = "Conder Malcolm L Jr & Rhonda L"
NOAH_OWNER = "STEVENS, NOAH L"
SUBJECT_OWNER = "STEVENS, SCOTT L"


def _person(props: Dict[str, Any]) -> Dict[str, Any]:
    """Seed Scott person node with the given extra props."""
    base: Dict[str, Any] = {
        "full_name": "Scott Lee Stevens",
        "first_name": "Scott",
        "middle_name": "Lee",
        "last_name": "Stevens",
        "investigation_role": "primary_subject",
    }
    base.update(props)
    return {
        "uuid": "p1",
        "label": "Scott Lee Stevens",
        "type": "Individual",
        "props": base,
    }


def _location(
    uuid: str,
    address: str,
    city: str,
    zip_code: str,
    props: Dict[str, Any],
) -> Dict[str, Any]:
    """Location node for a street address with extra props."""
    base: Dict[str, Any] = {
        "address": address,
        "city": city,
        "state": "IN",
        "zip": zip_code,
    }
    base.update(props)
    return {"uuid": uuid, "label": address, "type": "Location", "props": base}


def _spang_location(props: Dict[str, Any]) -> Dict[str, Any]:
    """1911 Spang Ave location node."""
    return _location("l-spang", "1911 Spang Ave", "Terre Haute", "47805", props)


def _aggregator_edge(target: str = "l-spang") -> Dict[str, Any]:
    """FTN LIVES_AT edge, current through Nov 2026."""
    return {
        "source": "p1",
        "target": target,
        "label": "LIVES_AT",
        "props": {
            "source": "familytreenow",
            "valid_from": "2012-11",
            "valid_until": "2026-11",
            "is_current": True,
        },
    }


def test_inline_current_address_dlgf_other_owner_no_corroborate() -> None:
    """Inline DLGF current_address naming other owners = context."""
    person = _person(
        {
            # Person-level sources must not be inherited by the
            # inline address entry.
            "sources": [
                "indiana_assessor_dlgf",
                "indiana_marriage_licenses",
                "familytreenow",
            ],
            "current_address": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
                "sources": ["indiana_assessor_dlgf"],
                "owner_name": OTHER_OWNER,
                "reported_date": "2025-09-09",
            },
        }
    )
    nodes = [
        person,
        _spang_location(
            {
                "owner_name": OTHER_OWNER,
                "sources": ["indiana_parcel_assessor_igio"],
                "reported_date": "2025-09-09",
            }
        ),
    ]
    result = address_verdict_for_person(
        nodes, [_aggregator_edge()], today=TODAY
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "latest_reported"
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    assert top["latest_reported_date"] == "2026-11-30"
    context = {c["source"] for c in top["context_sources"]}
    assert context == {
        "indiana_assessor_dlgf",
        "indiana_parcel_assessor_igio",
    }


def test_inline_current_address_dlgf_empty_owner_no_corroborate() -> None:
    """Inline DLGF entry with no owner text fails closed."""
    person = _person(
        {
            "sources": ["indiana_assessor_dlgf", "familytreenow"],
            "current_address": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
                "source": "indiana_assessor_dlgf",
                "reported_date": "2026-12-01",
            },
        }
    )
    nodes = [person, _spang_location({})]
    result = address_verdict_for_person(
        nodes, [_aggregator_edge()], today=TODAY
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] != "verified_current"
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    # The DLGF date must not lend recency to the aggregator claim.
    assert top["latest_reported_date"] == "2026-11-30"
    assert len(top["context_sources"]) == 1
    assert top["context_sources"][0]["owner_name"] == ""


def test_dlgf_observation_other_owner_no_corroborate_or_date() -> None:
    """DLGF observation on the subject naming other owners = context."""
    person = _person({"sources": ["familytreenow"]})
    nodes = [person, _spang_location({})]
    edges = [
        {
            "source": "p1",
            "target": "l-spang",
            "label": "LIVES_AT",
            "props": {
                "source": "thatsthem",
                "valid_until": "2024-09-30",
                "is_current": True,
            },
        }
    ]
    observations: List[Dict[str, Any]] = [
        {
            "node_uuid": "p1",
            "property_name": "current_address",
            "value_json": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
                "owner_name": OTHER_OWNER,
            },
            "value_text": None,
            "source": "indiana_assessor_dlgf",
            "source_reported_at": "2026-12-01",
            "collected_at": "2026-12-19",
        },
        {
            # String payload, no owner text at all: fail closed.
            "node_uuid": "p1",
            "property_name": "current_address",
            "value_json": None,
            "value_text": SPANG,
            "source": "indiana_parcel_assessor_igio",
            "source_reported_at": "2026-12-05",
            "collected_at": "2026-12-19",
        },
    ]
    result = address_verdict_for_person(
        nodes, edges, observations=observations, today=TODAY
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] != "verified_current"
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    # Neither parcel observation date is inherited.
    assert top["latest_reported_date"] == "2024-09-30"
    assert len(top["context_sources"]) == 2


def test_empty_owner_parcel_source_never_tier1_unit() -> None:
    """Score-level: empty-owner parcel evidence is context only."""
    result = score_address_evidence(
        [
            {
                "address": SPANG,
                "source": "indiana_assessor_dlgf",
                "reported_date": "2026-12-01",
            },
            {
                "address": SPANG,
                "source": "beacon_schneider",
                "reported_date": "2026-11-15",
                "owner_name": "",
            },
            {
                "address": SPANG,
                "source": "familytreenow",
                "reported_period": "Nov 2012 - Nov 2026",
                "is_current": True,
            },
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "latest_reported"
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    assert top["latest_reported_date"] == "2026-11-30"
    assert len(top["context_sources"]) == 2
    assert any(
        "no documented owner-name match" in r
        for r in result["verdict"]["rationale"]
    )


def test_subject_owner_inline_parcel_still_counts() -> None:
    """Inline parcel entry naming the subject as owner verifies."""
    person = _person(
        {
            "sources": ["familytreenow"],
            "current_address": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
                "sources": ["indiana_assessor_dlgf"],
                "owner_name": SUBJECT_OWNER,
                "reported_date": "2026-09-09",
            },
        }
    )
    nodes = [person, _spang_location({})]
    result = address_verdict_for_person(
        nodes, [_aggregator_edge()], today=TODAY
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "verified_current"
    assert top["independent_sources"] == 2
    assert top["source_tiers"] == [1, 3]
    assert top["context_sources"] == []


def test_subject_owner_observation_parcel_still_counts() -> None:
    """Observation parcel payload naming the subject verifies."""
    person = _person({"sources": ["familytreenow"]})
    nodes = [person, _spang_location({})]
    observations: List[Dict[str, Any]] = [
        {
            "node_uuid": "p1",
            "property_name": "current_address",
            "value_json": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
                "owner_name": "Scott L Stevens",
            },
            "value_text": None,
            "source": "indiana_assessor_dlgf",
            "source_reported_at": "2026-09-09",
            "collected_at": "2026-12-19",
        }
    ]
    result = address_verdict_for_person(
        nodes,
        [_aggregator_edge()],
        observations=observations,
        today=TODAY,
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "verified_current"
    assert top["independent_sources"] == 2
    assert top["source_tiers"] == [1, 3]


def test_inline_address_never_inherits_person_sources() -> None:
    """Unattributed inline address = seed provenance, zero units."""
    person = _person(
        {
            "sources": [
                "indiana_mycase",
                "judyrecords",
                "indiana_assessor_dlgf",
                "familytreenow",
            ],
            "current_address": SPANG,
            "previous_addresses": [
                {
                    "address": "3930 Bertrand Rd",
                    "city": "Indianapolis",
                    "state": "IN",
                    "zip": "46222",
                }
            ],
        }
    )
    result = address_verdict_for_person([person], [], today=TODAY)
    assert result["verdict"]["category"] != "verified_current"
    for cand in result["candidates"]:
        assert cand["independent_sources"] == 0
        # Seed provenance only: excluded from scoring tiers.
        assert cand["source_tiers"] == []
        assert all(src["seed"] for src in cand["sources"])


def test_previous_address_other_owner_parcel_no_corroborate() -> None:
    """Previous-address parcel entry naming other owners = context."""
    person = _person(
        {
            "sources": ["familytreenow"],
            "previous_addresses": [
                {
                    "address": "1911 Spang Ave",
                    "city": "Terre Haute",
                    "state": "IN",
                    "zip": "47805",
                    "sources": ["indiana_parcel_assessor_igio"],
                    "owner_name": OTHER_OWNER,
                    "reported_date": "2026-12-01",
                }
            ],
        }
    )
    nodes = [person, _spang_location({})]
    result = address_verdict_for_person(
        nodes, [_aggregator_edge()], today=TODAY
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] != "verified_current"
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    assert len(top["context_sources"]) == 1


def test_dossier_parcel_gate_other_and_empty_owner() -> None:
    """Dossier path: other-owner and empty-owner parcel = context."""
    for owner in (OTHER_OWNER, ""):
        result = verdict_from_dossier_addresses(
            [
                {
                    "full_address": SPANG,
                    "sources": [
                        "indiana_assessor_dlgf",
                        "familytreenow",
                    ],
                    "owner_name": owner,
                    "valid_until": "2026-11",
                    "is_current": True,
                }
            ],
            today=TODAY,
            subject_names=["Scott Lee Stevens"],
        )
        top = result["candidates"][0]
        assert result["verdict"]["category"] != "verified_current"
        assert top["independent_sources"] == 1
        assert top["source_tiers"] == [3]
        assert len(top["context_sources"]) == 1


def test_scott_shape_latest_reported_one_aggregator_unit() -> None:
    """Scott shape: aggregator Spang + other-owner parcels.

    Aggregator claims Spang current through Nov 2026; the
    parcel record names Rhonda/Malcolm Conder; Bertrand is
    aggregator-reported and owned by Noah L Stevens. Inline
    and observation DLGF copies on the seed must not upgrade
    this to verified_current: latest_reported, one tier-3 unit.
    """
    person = _person(
        {
            "sources": [
                "familytreenow",
                "thatsthem",
                "indiana_assessor_dlgf",
                "indiana_marriage_licenses",
            ],
            "current_address": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
            },
        }
    )
    bertrand = _location(
        "l-bertrand",
        "3930 Bertrand Rd",
        "Indianapolis",
        "46222",
        {
            "owner_name": NOAH_OWNER,
            "sources": ["indiana_parcel_assessor_igio"],
            "reported_date": "2024-09-30",
        },
    )
    nodes = [
        person,
        _spang_location(
            {
                "owner_name": OTHER_OWNER,
                "sources": [
                    "indiana_parcel_assessor_igio",
                    "indiana_assessor_dlgf",
                ],
                "reported_date": "2025-09-09",
            }
        ),
        bertrand,
    ]
    edges = [
        _aggregator_edge(),
        {
            "source": "p1",
            "target": "l-spang",
            "label": "LIVES_AT",
            "props": {
                "source": "thatsthem",
                "valid_until": "2025-09-09",
                "is_current": True,
            },
        },
        {
            "source": "p1",
            "target": "l-bertrand",
            "label": "LIVED_AT",
            "props": {
                "source": "familytreenow",
                "valid_from": "2024-07",
                "valid_until": "2025-08-24",
            },
        },
    ]
    observations: List[Dict[str, Any]] = [
        {
            "node_uuid": "p1",
            "property_name": "current_address",
            "value_json": {
                "address": "1911 Spang Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
            },
            "value_text": None,
            "source": "indiana_assessor_dlgf",
            "source_reported_at": "2026-11-30",
            "collected_at": "2026-12-19",
        }
    ]
    result = address_verdict_for_person(
        nodes, edges, observations=observations, today=TODAY
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "latest_reported"
    assert "1911 Spang" in str(result["verdict"]["address"])
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    assert top["latest_reported_date"] == "2026-11-30"
    bertrand_cand = [
        c for c in result["candidates"] if "Bertrand" in c["address"]
    ][0]
    assert bertrand_cand["independent_sources"] == 1
    assert bertrand_cand["source_tiers"] == [3]
    assert len(bertrand_cand["context_sources"]) == 1
