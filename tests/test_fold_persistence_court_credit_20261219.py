"""Regression tests: fold persistence + court-address credit.

Scott Stevens sketch, 2026-12-19, two follow-up defects:

1. FTN rerun wrote observation birth_date=1963-11 on the seed
   but the node stayed "1963": the precision extension was
   reverted somewhere in the write path (stale subject copy /
   full-props snapshot update / batch flush order), despite
   the seed guard exempting strict extensions. Precision is
   now monotonic at every graph write boundary.

2. Address verdict inflated to A2/75: indiana_mycase counted
   as a tier-1 unit for 1911 Spang Ave with a null reported
   date (subject-copy observation stamped with the enricher
   source) next to an aggregator unit. Court evidence now
   counts only when identity-attributed, subject-party, and
   filing-dated; the shape scores aggregator-only (~D3/60).
"""

import importlib.util
import json

import pytest
from datetime import date
from pathlib import Path

from flowsint_core.core.graph.service import GraphService
from flowsint_core.core.services.address_verdict import (
    address_verdict_for_person,
    score_address_evidence,
)
from flowsint_types import CourtCase, Individual

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 19)
SKETCH = "sketch-fold"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_inmem = _load(
    "in_memory_graph_repository_fold",
    ROOT / "flowsint-core/tests/core/graph/in_memory_graph_repository.py",
)


def _service(batching: bool = False):
    repo = _inmem.InMemoryGraphRepository()
    service = GraphService(
        sketch_id=SKETCH, repository=repo, enable_batching=batching
    )
    service.record_observations = False
    return repo, service


def _seed(repo, birth_date="1963", **props):
    flat = {
        "nodeType": "individual",
        "nodeLabel": "Scott Stevens",
        "uuid": "seed-uuid",
        "nodeProperties.full_name": "Scott Stevens",
        "nodeProperties.investigation_role": "primary_subject",
        "nodeProperties.enrichment_allowed": True,
        "nodeProperties.sources": ["investigator_seed"],
        "nodeProperties.source": "investigator_seed",
        "nodeProperties.birth_date": birth_date,
    }
    for key, value in props.items():
        flat[f"nodeProperties.{key}"] = value
    return repo.create_node(flat, SKETCH)


def _copy(birth_date, source="familytreenow", **props):
    return Individual(
        full_name="Scott Stevens",
        uuid="seed-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        birth_date=birth_date,
        source=source,
        **props,
    )


def _stored(repo, seed_id):
    return repo._nodes[seed_id]


# --- FIX 1: fold persistence at the write path -------------------------


def test_extension_persists_through_write_and_readback():
    repo, service = _service()
    seed_id = _seed(repo)
    service.create_node_from_flowsint_type(_copy("1963-11"))
    assert _stored(repo, seed_id)["nodeProperties.birth_date"] == "1963-11"
    service.create_node_from_flowsint_type(
        _copy("1963-11-15", source="indiana_mycase")
    )
    assert (
        _stored(repo, seed_id)["nodeProperties.birth_date"]
        == "1963-11-15"
    )


def test_batched_stale_copy_after_extension_cannot_downgrade():
    repo, service = _service(batching=True)
    seed_id = _seed(repo)
    # FTN fold queued first, stale subject copy (seed
    # precision) queued after it in the same batch.
    service.create_node_from_flowsint_type(_copy("1963-11"))
    service.create_node_from_flowsint_type(_copy("1963"))
    service.flush()
    assert _stored(repo, seed_id)["nodeProperties.birth_date"] == "1963-11"


def test_batched_extension_after_stale_copy_persists():
    repo, service = _service(batching=True)
    seed_id = _seed(repo)
    service.create_node_from_flowsint_type(_copy("1963"))
    service.create_node_from_flowsint_type(_copy("1963-11"))
    service.flush()
    assert _stored(repo, seed_id)["nodeProperties.birth_date"] == "1963-11"


def test_snapshot_update_downgrade_and_null_never_erase():
    repo, service = _service()
    seed_id = _seed(repo, birth_date="1963-11")
    # property_sync / reconciliation / review shape: full
    # props snapshot taken before the extension landed.
    service.update_node(
        seed_id,
        {"nodeProperties": {
            "full_name": "Scott Stevens",
            "birth_date": "1963",
            "phones": ["8125550100"],
            "source": "property_sync",
        }},
    )
    stored = _stored(repo, seed_id)
    assert stored["nodeProperties.birth_date"] == "1963-11"
    assert stored["nodeProperties.phones"] == ["8125550100"]
    # Null in a SET += write deletes the prop in Neo4j; a copy
    # lacking the fact must not erase recorded precision.
    service.update_node(
        seed_id,
        {"nodeProperties": {"birth_date": None, "source": "familytreenow"}},
    )
    assert _stored(repo, seed_id)["nodeProperties.birth_date"] == "1963-11"


def test_conflict_replacement_blocked_into_seed_conflicts():
    repo, service = _service()
    seed_id = _seed(repo)
    service.create_node_from_flowsint_type(
        _copy("1964-01-01", source="indiana_mycase")
    )
    stored = _stored(repo, seed_id)
    assert stored["nodeProperties.birth_date"] == "1963"
    conflicts = json.loads(stored["nodeProperties.seed_conflicts"])
    assert any(
        c["field"] == "birth_date"
        and c["incoming_value"] == "1964-01-01"
        for c in conflicts
    )
    # Same through the update path on a seeded node.
    service.update_node(
        seed_id,
        {"nodeProperties": {
            "birth_date": "1964-12-01", "source": "property_sync",
        }},
    )
    stored = _stored(repo, seed_id)
    assert stored["nodeProperties.birth_date"] == "1963"
    conflicts = json.loads(stored["nodeProperties.seed_conflicts"])
    assert any(c["incoming_value"] == "1964-12-01" for c in conflicts)


def test_batch_create_nodes_extension_wins_over_stale_in_batch():
    repo, service = _service()
    seed_id = _seed(repo)

    def flat(birth_date, source):
        return {
            "nodeType": "individual",
            "nodeLabel": "Scott Stevens",
            "uuid": "seed-uuid",
            "nodeProperties.full_name": "Scott Stevens",
            "nodeProperties.birth_date": birth_date,
            "nodeProperties.source": source,
        }

    service.batch_create_nodes(
        [flat("1963-11", "familytreenow"), flat("1963", "thatsthem")]
    )
    assert _stored(repo, seed_id)["nodeProperties.birth_date"] == "1963-11"
    # Batch import conflict is blocked too (it previously
    # bypassed seed protection entirely).
    service.batch_create_nodes([flat("1964-01-01", "indiana_mycase")])
    stored = _stored(repo, seed_id)
    assert stored["nodeProperties.birth_date"] == "1963-11"
    assert "1964-01-01" in stored["nodeProperties.seed_conflicts"]


def test_non_iso_shapes_normalize_instead_of_conflicting():
    repo, service = _service()
    seed_id = _seed(repo, birth_date=1963)
    service.create_node_from_flowsint_type(_copy("Nov 1963"))
    assert _stored(repo, seed_id)["nodeProperties.birth_date"] == "1963-11"
    assert "nodeProperties.seed_conflicts" not in _stored(repo, seed_id)


def test_death_date_precision_also_monotonic():
    repo, service = _service()
    seed_id = _seed(repo, death_date="2020-05")
    service.create_node_from_flowsint_type(
        _copy("1963", death_date="2020")
    )
    assert _stored(repo, seed_id)["nodeProperties.death_date"] == "2020-05"


def test_investigator_seed_correction_still_allowed():
    repo, service = _service()
    seed_id = _seed(repo, birth_date="1963-11")
    service.create_node_from_flowsint_type(
        _copy("1964-01-01", source="investigator_seed")
    )
    assert (
        _stored(repo, seed_id)["nodeProperties.birth_date"]
        == "1964-01-01"
    )


def test_no_fabricated_precision():
    repo, service = _service()
    seed_id = _seed(repo)
    service.create_node_from_flowsint_type(_copy("1963-13-01"))
    stored = _stored(repo, seed_id)
    assert stored["nodeProperties.birth_date"] == "1963"
    assert "1963-13-01" in stored["nodeProperties.seed_conflicts"]


# --- FIX 2: court-address credit gate ----------------------------------

SPANG = "1911 Spang Ave, Terre Haute, IN 47805"
COURT = {
    "case_identity_attributed": True,
    "address_party": "subject",
}


def test_null_date_mycase_spang_shape_scores_aggregator_only():
    """The live A2/75 shape now scores ~D3/60 aggregator-only."""
    result = score_address_evidence(
        [
            {"address": SPANG, "source": "familytreenow",
             "reported_date": "2026-09-09", "is_current": True},
            {"address": SPANG, "source": "indiana_mycase",
             "reported_date": None},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "latest_reported"
    assert result["verdict"]["confidence_admiralty"] == "D3"
    assert result["verdict"]["score"] == 60
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]
    assert len(top["context_sources"]) == 1
    assert top["context_sources"][0]["source"] == "indiana_mycase"


def test_null_date_mycase_observation_shape_gather():
    """Subject-copy observation stamped indiana_mycase = context."""
    person = {
        "uuid": "p1", "label": "Scott Stevens", "type": "Individual",
        "props": {
            "full_name": "Scott Stevens",
            "investigation_role": "primary_subject",
        },
    }
    location = {
        "uuid": "l1", "label": SPANG, "type": "Location",
        "props": {
            "address": "1911 Spang Ave", "city": "Terre Haute",
            "state": "IN", "zip": "47805",
            "sources": ["familytreenow"],
        },
    }
    edges = [{
        "source": "p1", "target": "l1", "label": "LIVES_AT",
        "props": {
            "source": "familytreenow",
            "last_reported": "2026-09-09", "is_current": True,
        },
    }]
    observations = [{
        "node_uuid": "p1",
        "property_name": "current_address",
        "value_json": {
            "address": "1911 Spang Ave", "city": "Terre Haute",
            "state": "IN", "zip": "47805",
        },
        "value_text": None,
        "source": "indiana_mycase",
        "source_reported_at": None,
        "collected_at": "2026-12-19",
    }]
    result = address_verdict_for_person(
        [person, location], edges,
        observations=observations, today=TODAY,
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] == "latest_reported"
    assert result["verdict"]["confidence_admiralty"] == "D3"
    assert top["independent_sources"] == 1
    assert top["source_tiers"] == [3]


def test_historical_attributed_party_address_counts_at_filing_date():
    addr = "1818 Spang Ave, Terre Haute, IN 47805"
    result = score_address_evidence(
        [
            {"address": addr, "source": "indiana_mycase",
             "reported_date": "2018-10-05",
             "case_number": "84D04-1810-F6-000001", **COURT},
            {"address": addr, "source": "judyrecords",
             "reported_date": "2020-02-11",
             "case_number": "84D04-2002-CM-000749", **COURT},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    top = result["candidates"][0]
    # Historical tier-1 at its date; MyCase+Judy = one court
    # unit; never current, never verified.
    assert top["source_tiers"] == [1]
    assert top["independent_sources"] == 1
    assert top["latest_reported_date"] == "2020-02-11"
    assert top["is_current_flag"] is False
    assert result["verdict"]["category"] in ("stale", "latest_reported")


def test_wrong_person_and_other_party_court_addresses_zero():
    for item in (
        # Dated but unattributed / wrong-person case.
        {"address": SPANG, "source": "indiana_mycase",
         "reported_date": "2026-11-01"},
        {"address": SPANG, "source": "indiana_mycase",
         "reported_date": "2026-11-01",
         "case_identity_attributed": False,
         "address_party": "subject"},
        # Attributed case, someone else's party address.
        {"address": SPANG, "source": "indiana_mycase",
         "reported_date": "2026-11-01",
         "case_identity_attributed": True,
         "address_party": "other_party"},
        {"address": SPANG, "source": "judyrecords",
         "reported_date": "2026-11-01",
         "case_identity_attributed": True,
         "address_party": "attorney"},
        # Attributed subject party but undated.
        {"address": SPANG, "source": "indiana_mycase",
         "case_number": "84D04-2002-CM-000749", **COURT},
    ):
        result = score_address_evidence(
            [item], today=TODAY, subject_names=["Scott Lee Stevens"]
        )
        top = result["candidates"][0]
        assert top["independent_sources"] == 0, item
        assert top["source_tiers"] == [], item
        assert len(top["context_sources"]) == 1, item
        assert result["verdict"]["category"] != "verified_current"


def test_aggregator_plus_historical_court_never_verifies():
    result = score_address_evidence(
        [
            {"address": SPANG, "source": "familytreenow",
             "reported_date": "2026-09-09", "is_current": True},
            {"address": SPANG, "source": "indiana_mycase",
             "reported_date": "2020-02-11",
             "case_number": "84D04-2002-CM-000749", **COURT},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    top = result["candidates"][0]
    assert top["independent_sources"] == 2
    assert top["source_tiers"] == [1, 3]
    assert result["verdict"]["category"] == "latest_reported"


def test_recent_attributed_court_plus_aggregator_verifies():
    result = score_address_evidence(
        [
            {"address": SPANG, "source": "familytreenow",
             "is_current": True},
            {"address": SPANG, "source": "indiana_mycase",
             "reported_date": "2026-11-01",
             "case_number": "84D04-2611-CM-000001", **COURT},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    assert result["verdict"]["category"] == "verified_current"


def test_mycase_enricher_writes_only_gated_party_address():
    """Attributed subject party address lands; ungated writes none."""
    from flowsint_enrichers.individual import (
        individual_to_mycase as mycase_module,
    )
    from flowsint_enrichers.individual.individual_to_mycase import (
        IndividualToMyCaseEnricher,
    )

    if "enricher_harness" in (
        IndividualToMyCaseEnricher.__bases__[0].__module__
    ):
        # Another suite installed enricher_harness stubs at
        # collection time (pre-existing pollution class);
        # this test needs the real enricher base.
        pytest.skip("enricher_harness stubs installed")

    # Logger writes to Redis/Postgres in production; silence
    # it so the test stays hermetic.
    class _SilentLogger:
        @staticmethod
        def info(*_args, **_kwargs):
            pass

        error = info
        warn = info
        warning = info

    mycase_module.Logger = _SilentLogger

    def run(party, filing_date="2020-02-11"):
        repo, service = _service()
        _seed(repo)
        enricher = object.__new__(IndividualToMyCaseEnricher)
        enricher.sketch_id = SKETCH
        enricher._graph_service = service
        enricher._job_outcome = None
        ind = _copy("1963")
        ind.place_of_residence = "Terre Haute, IN"
        case = CourtCase(
            case_number="84D04-2002-CM-000749",
            filing_date=filing_date,
        )
        enricher._extracted_data = [{
            "individual": ind,
            "case": case,
            "case_data": {
                "case_number": "84D04-2002-CM-000749",
                "case_type": "Criminal Misdemeanor",
                "court": "Vigo Superior Court 4",
                "filing_date": filing_date,
                "party_details": [party],
                "detail_url": "https://mycase.example/case/1",
            },
        }]
        enricher.postprocess([], [ind])
        locations = [
            d for d in repo._nodes.values()
            if d.get("nodeType") == "location"
        ]
        edges = [
            e for e in repo._edges.values()
            if e.get("type") in ("LIVED_AT", "LIVES_AT")
        ]
        return locations, edges

    # True Vigo shape: subject party, DOB-prefix anchor,
    # dated filing -> LIVED_AT with court attribution.
    locations, edges = run({
        "name": "STEVENS, SCOTT L", "role": "Defendant",
        "dob": "11/15/1963",
        "address": "1818 Spang Ave, Terre Haute, IN 47805",
    })
    assert len(locations) == 1
    assert len(edges) == 1
    assert edges[0]["type"] == "LIVED_AT"
    props = edges[0]
    assert props.get("case_identity_attributed") is True
    assert props.get("address_party") == "subject"
    assert props.get("reported_date") == "2020-02-11"

    # Wrong-person shape: same name, conflicting DOB, other
    # city, no anchor -> no address write at all.
    locations, edges = run({
        "name": "STEVENS, SCOTT A", "role": "Defendant",
        "dob": "03/04/1985",
        "address": "1 Main St, Elkhart, IN 46516",
    })
    assert locations == []
    assert edges == []

    # Undated filing -> no write (undated court evidence
    # must never create a tier-1 unit).
    locations, edges = run(
        {
            "name": "STEVENS, SCOTT L", "role": "Defendant",
            "dob": "11/15/1963",
            "address": "1818 Spang Ave, Terre Haute, IN 47805",
        },
        filing_date="",
    )
    assert locations == []
    assert edges == []
