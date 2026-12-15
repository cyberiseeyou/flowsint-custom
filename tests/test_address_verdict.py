"""Unit tests for the deterministic address-verdict service."""

from datetime import date

from flowsint_core.core.services.address_verdict import (
    address_verdict_for_person,
    classify_source_tier,
    normalize_address,
    score_address_evidence,
)

TODAY = date(2026, 12, 15)
ADDR = "123 Main Street, Terre Haute, IN 47805"
ADDR2 = "456 Oak Avenue, Terre Haute, IN 47803"


def test_circular_aggregators_never_verify() -> None:
    """Three aggregators recycling each other = one unit, no verify."""
    result = score_address_evidence(
        [
            {"address": ADDR, "source": "TruePeopleSearch",
             "reported_date": "2026-10-01", "is_current": True},
            {"address": ADDR, "source": "FastPeopleSearch",
             "reported_date": "2026-11-01", "is_current": True},
            {"address": "123 Main St, Terre Haute, IN 47805",
             "source": "ThatsThem", "is_current": True},
        ],
        today=TODAY,
    )
    assert result["verdict"]["category"] != "verified_current"
    top = result["candidates"][0]
    assert top["independent_sources"] == 1
    assert len(result["candidates"]) == 1  # St/Street grouped


def test_dated_court_plus_aggregator_verifies() -> None:
    """Tier-1 dated + aggregator = 2 independent units, verified."""
    result = score_address_evidence(
        [
            {"address": ADDR, "source": "MyCase",
             "reported_date": "2026-09-01"},
            {"address": ADDR, "source": "TruePeopleSearch",
             "is_current": True},
        ],
        today=TODAY,
    )
    assert result["verdict"]["category"] == "verified_current"
    assert result["verdict"]["address"] == ADDR
    assert result["verdict"]["confidence_admiralty"][0] in "AB"


def test_undated_aggregator_only_is_unverified_lead() -> None:
    """Single undated aggregator claim stays a lead."""
    result = score_address_evidence(
        [{"address": ADDR, "source": "AnyWho", "is_current": True}],
        today=TODAY,
    )
    assert result["verdict"]["category"] == "unverified_lead"
    assert result["verdict"]["what_would_confirm"]


def test_conflict_two_recent_dated_addresses() -> None:
    """Two different recently-dated addresses = conflict verdict."""
    result = score_address_evidence(
        [
            {"address": ADDR, "source": "MyCase",
             "reported_date": "2026-10-01"},
            {"address": ADDR, "source": "Beacon",
             "reported_date": "2026-08-01"},
            {"address": ADDR2, "source": "MyCase",
             "reported_date": "2026-11-01"},
            {"address": ADDR2, "source": "Beacon",
             "reported_date": "2026-09-15"},
        ],
        today=TODAY,
    )
    assert result["verdict"]["category"] == "conflict"
    assert len(result["candidates"]) == 2


def test_stale_supersede_annotates_is_current() -> None:
    """Older is_current address superseded by newer dated address."""
    result = score_address_evidence(
        [
            {"address": ADDR, "source": "TruePeopleSearch",
             "reported_date": "2021-05-01", "is_current": True},
            {"address": ADDR2, "source": "MyCase",
             "reported_date": "2026-10-01"},
            {"address": ADDR2, "source": "Beacon",
             "reported_date": "2026-06-01"},
        ],
        today=TODAY,
    )
    assert result["verdict"]["category"] == "verified_current"
    assert result["verdict"]["address"] == ADDR2
    old = [c for c in result["candidates"] if c["address"] == ADDR][0]
    assert old["stale_flag"] is True
    assert old["category"] == "stale"


def test_old_only_evidence_is_stale_verdict() -> None:
    """Only old dated evidence yields stale, not verified."""
    result = score_address_evidence(
        [
            {"address": ADDR, "source": "MyCase",
             "reported_date": "2020-01-01"},
            {"address": ADDR, "source": "Beacon",
             "reported_date": "2020-06-01"},
        ],
        today=TODAY,
    )
    assert result["verdict"]["category"] == "stale"


def test_collected_at_is_not_recency() -> None:
    """Fetch time never counts as a reported date."""
    result = score_address_evidence(
        [
            {"address": ADDR, "source": "MyCase",
             "collected_at": "2026-12-01"},
            {"address": ADDR, "source": "Beacon",
             "collected_at": "2026-12-02"},
        ],
        today=TODAY,
    )
    assert result["verdict"]["category"] != "verified_current"
    assert result["candidates"][0]["latest_reported_date"] is None


def test_no_data() -> None:
    """Empty evidence yields no_data with next steps."""
    result = score_address_evidence([], today=TODAY)
    assert result["verdict"]["category"] == "no_data"
    assert result["candidates"] == []


def test_tiers_and_normalize() -> None:
    """Tier classification and suffix normalization."""
    assert classify_source_tier("MyCase") == 1
    assert classify_source_tier("Beacon Schneider") == 1
    assert classify_source_tier("TruePeopleSearch") == 3
    assert classify_source_tier("investigator seed") == 2
    assert normalize_address("123 Main Street, Terre Haute, IN 47805-1234") == (
        "123 main st terre haute in 47805"
    )


def test_graph_gather_primary_subject() -> None:
    """Verdict from normalized graph picks primary_subject."""
    nodes = [
        {"uuid": "p1", "label": "Jane Doe", "type": "Individual",
         "props": {"investigation_role": "primary_subject"}},
        {"uuid": "l1", "label": ADDR, "type": "Location",
         "props": {"address": "123 Main Street", "city": "Terre Haute",
                   "state": "IN", "zip": "47805",
                   "sources": ["MyCase", "TruePeopleSearch"]}},
    ]
    edges = [
        {"source": "p1", "target": "l1", "label": "LIVES_AT",
         "props": {"valid_from": "2026-09-01", "is_current": True}},
    ]
    result = address_verdict_for_person(nodes, edges, today=TODAY)
    assert result["person_uuid"] == "p1"
    assert result["verdict"]["category"] == "verified_current"


def test_parcel_edge_source_reported_at_feeds_verdict() -> None:
    """Parcel/assessor OWNS edge dates count as tier-1 recency."""
    assert classify_source_tier("indiana_parcel_assessor_igio") == 1
    assert classify_source_tier("indiana_assessor_dlgf") == 1
    nodes = [
        {"uuid": "p1", "label": "Jane Doe", "type": "Individual",
         "props": {"investigation_role": "primary_subject"}},
        {"uuid": "l1", "label": ADDR, "type": "Location",
         "props": {"address": "123 Main Street", "city": "Terre Haute",
                   "state": "IN", "zip": "47805",
                   "source": "indiana_parcel_assessor_igio",
                   "source_reported_at": "2026-09-09"}},
    ]
    edges = [
        {"source": "p1", "target": "l1", "label": "OWNS",
         "props": {"source": "indiana_assessor_dlgf",
                   "source_reported_at": "2026-09-09"}},
    ]
    result = address_verdict_for_person(nodes, edges, today=TODAY)
    top = result["candidates"][0]
    assert top["best_tier"] == 1
    assert top["latest_reported_date"] == "2026-09-09"
