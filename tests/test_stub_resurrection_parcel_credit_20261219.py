"""Regression tests: stub/resurrection + parcel-credit defects.

Scott Stevens sketch, 2026-12-19: parcel enricher forked a
subject stub by name copy, the merged stub resurfaced for
Beacon/IMLL/Judy/ThatsThem/AnyWho, TPS fan-out resurrected
merged duplicates, parcel fan-out downgraded family members
and flipped a relative to primary_subject, and the address
verdict credited other owners' parcel records (and their
dates) to the subject.
"""

import importlib.util
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowsint_core.core.graph.service import GraphService
from flowsint_core.core.services.address_verdict import (
    address_verdict_for_person,
    owner_matches_subject,
    score_address_evidence,
)
from flowsint_core.core.services.merge_execution_service import (
    pick_canonical_node,
)
from flowsint_types import Document, Individual

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 19)
SKETCH = "sketch-scott"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_inmem = _load(
    "in_memory_graph_repository_stub_fix",
    ROOT / "flowsint-core/tests/core/graph/in_memory_graph_repository.py",
)
ER = _load(
    "entity_resolution_stub_fix", ROOT / "scrapers/entity_resolution.py"
)


def _service():
    repo = _inmem.InMemoryGraphRepository()
    service = GraphService(
        sketch_id=SKETCH, repository=repo, enable_batching=False
    )
    service.record_observations = False
    return repo, service


def _seed_person(repo, label, uuid, **props):
    flat = {
        "nodeType": "individual",
        "nodeLabel": label,
        "uuid": uuid,
        "nodeProperties.full_name": props.pop("full_name", label),
    }
    for key, value in props.items():
        flat[f"nodeProperties.{key}"] = value
    return repo.create_node(flat, SKETCH)


def _live_people(repo):
    return [
        data for data in repo._nodes.values()
        if data.get("nodeType") == "individual"
        and data.get("deleted_at") is None
    ]


# --- 1. subject-copy stub creation -------------------------------------


def test_subject_write_by_uuid_attaches_to_seed_no_stub():
    repo, service = _service()
    seed_id = _seed_person(
        repo, "Scott Lee Stevens", "seed-uuid",
        full_name="Scott Stevens",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        sources=["investigator_seed"],
    )
    # Parcel-style subject copy: full_name form differs from
    # the stored label, identity carried by uuid.
    copy = Individual(
        full_name="Scott Stevens",
        uuid="seed-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        source="indiana_assessor_dlgf",
    )
    assert copy.nodeLabel == "Scott Stevens"
    element_id = service.create_node_from_flowsint_type(copy)
    assert element_id == seed_id
    people = _live_people(repo)
    assert len(people) == 1
    assert people[0]["nodeLabel"] == "Scott Lee Stevens"
    assert people[0]["uuid"] == "seed-uuid"


def test_subject_write_by_alias_label_attaches_to_seed():
    repo, service = _service()
    _seed_person(
        repo, "Scott Lee Stevens", "seed-uuid",
        full_name="Scott Lee Stevens",
        aliases=["Scott Stevens"],
        investigation_role="primary_subject",
        enrichment_allowed=True,
    )
    copy = Individual(
        full_name="Scott Stevens",
        investigation_role="primary_subject",
        enrichment_allowed=True,
    )
    service.create_node_from_flowsint_type(copy)
    people = _live_people(repo)
    assert len(people) == 1
    assert people[0]["uuid"] == "seed-uuid"


# --- 2. resurrection / merged-duplicate redirect -----------------------


def test_merged_stub_write_redirects_and_stays_deleted():
    repo, service = _service()
    seed_id = _seed_person(
        repo, "Scott Lee Stevens", "seed-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        merged_from=json.dumps([{
            "uuid": "stub-uuid", "label": "Scott Stevens",
            "merged_at": "2026-12-19T19:00:00+00:00",
            "merge_operation_id": "merge-test",
        }]),
    )
    stub_id = _seed_person(
        repo, "Scott Stevens", "stub-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
    )
    # Merge stamps merged_into, then soft-deletes.
    service.update_node(
        stub_id,
        {"nodeProperties": {
            "merged_into": "seed-uuid", "status": "merged",
        }},
        allow_identity_markers=True,
    )
    repo.delete_nodes([stub_id], SKETCH)

    # Beacon-style write addressed to the stub by uuid+label.
    copy = Individual(
        full_name="Scott Stevens",
        uuid="stub-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        source="beacon",
    )
    element_id = service.create_node_from_flowsint_type(copy)
    assert element_id == seed_id
    assert repo._nodes[stub_id]["deleted_at"] is not None
    assert repo._nodes[stub_id]["nodeProperties.merged_into"] == "seed-uuid"
    assert len(_live_people(repo)) == 1

    # Edge addressed to the stub lands on the seed.
    doc = Document(title="Beacon evidence")
    service.create_node_from_flowsint_type(doc)
    service.create_relationship(copy, doc, "OWNS")
    edges = [
        e for e in repo._edges.values() if e.get("deleted_at") is None
    ]
    assert len(edges) == 1
    assert edges[0]["source"] == seed_id


def test_fanout_relative_resurrects_nothing_legacy_merged_from():
    """Pre-stamp merges: merged_from alone redirects fan-out."""
    repo, service = _service()
    _seed_person(
        repo, "Scott Lee Stevens", "seed-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        merged_from=json.dumps([{
            "uuid": "ftn-uuid", "label": "Scott L Stevens",
        }]),
    )
    dup_id = _seed_person(
        repo, "Scott L Stevens", "ftn-uuid",
        investigation_role="related_person",
        enrichment_allowed=False,
    )
    repo.delete_nodes([dup_id], SKETCH)

    relative = Individual(
        full_name="Scott L Stevens",
        investigation_role="related_person",
        enrichment_allowed=False,
        source="truepeoplesearch",
    )
    service.create_node_from_flowsint_type(relative)
    assert repo._nodes[dup_id]["deleted_at"] is not None
    people = _live_people(repo)
    assert len(people) == 1
    assert people[0]["uuid"] == "seed-uuid"
    # Redirected fan-out never downgrades the survivor.
    assert people[0]["nodeProperties.investigation_role"] == (
        "primary_subject"
    )
    assert people[0]["nodeProperties.enrichment_allowed"] is True


def test_deleted_without_survivor_stays_deleted():
    repo, service = _service()
    dup_id = _seed_person(
        repo, "Excluded Person", "excluded-uuid",
        investigation_role="related_person",
        enrichment_allowed=False,
    )
    repo.delete_nodes([dup_id], SKETCH)
    result = service.create_node_from_flowsint_type(
        Individual(full_name="Excluded Person", source="anywho")
    )
    assert result is None
    assert repo._nodes[dup_id]["deleted_at"] is not None
    assert _live_people(repo) == []
    # Repository floor: direct upsert cannot resurrect either.
    repo.create_node(
        {"nodeType": "individual", "nodeLabel": "Excluded Person",
         "deleted_at": None},
        SKETCH,
    )
    assert repo._nodes[dup_id]["deleted_at"] is not None


# --- 3. role preservation ----------------------------------------------


def test_parcel_fanout_never_downgrades_family_member():
    repo, service = _service()
    _seed_person(
        repo, "Rhonda L Conder", "rhonda-uuid",
        investigation_role="family_member",
        enrichment_allowed=True,
        sources=["familytreenow"],
    )
    co_owner = Individual(
        full_name="Rhonda L Conder",
        investigation_role="related_person",
        enrichment_allowed=False,
        source="indiana_assessor_dlgf",
    )
    service.create_node_from_flowsint_type(co_owner)
    people = _live_people(repo)
    assert len(people) == 1
    assert people[0]["nodeProperties.investigation_role"] == "family_member"
    assert people[0]["nodeProperties.enrichment_allowed"] is True
    assert set(people[0]["nodeProperties.sources"]) == {
        "familytreenow", "indiana_assessor_dlgf",
    }


def test_enricher_never_flips_relative_to_primary():
    repo, service = _service()
    _seed_person(
        repo, "Amanda Lee Britt", "amanda-uuid",
        investigation_role="family_member",
        enrichment_allowed=True,
    )
    subject_copy = Individual(
        full_name="Amanda Lee Britt",
        uuid="amanda-uuid",
        investigation_role="primary_subject",
        enrichment_allowed=True,
        source="truepeoplesearch",
    )
    service.create_node_from_flowsint_type(subject_copy)
    people = _live_people(repo)
    assert people[0]["nodeProperties.investigation_role"] == "family_member"


def test_enricher_new_primary_downgraded_to_candidate():
    repo, service = _service()
    service.create_node_from_flowsint_type(
        Individual(
            full_name="Brand New Stub",
            investigation_role="primary_subject",
            enrichment_allowed=True,
            source="indiana_assessor_dlgf",
        )
    )
    people = _live_people(repo)
    assert len(people) == 1
    assert people[0]["nodeProperties.investigation_role"] == (
        "candidate_subject"
    )
    assert people[0]["nodeProperties.enrichment_allowed"] is False


def test_canonical_tie_never_prefers_stub():
    stub = SimpleNamespace(
        uuid="stub-uuid", nodeType="individual",
        nodeProperties={
            "full_name": "Scott Stevens", "age": 63,
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
            "sources": ["indiana_assessor_dlgf"],
            "collected_at": "2026-12-19T19:00:00+00:00",
        },
    )
    seed = SimpleNamespace(
        uuid="seed-uuid", nodeType="individual",
        nodeProperties={
            "full_name": "Scott Lee Stevens", "age": 63,
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
            "sources": ["investigator_seed"],
            "collected_at": "2026-12-19T18:00:00+00:00",
        },
    )
    canonical, duplicate = pick_canonical_node(stub, seed)
    assert canonical.uuid == "seed-uuid"
    assert duplicate.uuid == "stub-uuid"
    # Degree breaks a tie between otherwise equal nodes.
    a = SimpleNamespace(
        uuid="a", nodeType="individual",
        nodeProperties={"full_name": "A B", "age": 40},
    )
    b = SimpleNamespace(
        uuid="b", nodeType="individual",
        nodeProperties={"full_name": "A B", "age": 40},
    )
    canonical, _ = pick_canonical_node(a, b, degrees={"a": 2, "b": 9})
    assert canonical.uuid == "b"


# --- 4. parcel-credit verdict ------------------------------------------

SPANG = "1911 Spang Ave, Terre Haute, IN 47805"


def test_other_owner_parcel_never_corroborates_or_lends_date():
    result = score_address_evidence(
        [
            {"address": SPANG, "source": "TruePeopleSearch",
             "reported_date": "2024-09-30", "is_current": True},
            {"address": SPANG, "source": "indiana_assessor_dlgf",
             "reported_date": "2025-09-09",
             "owner_name": "Conder Malcolm L Jr & Rhonda L"},
            {"address": SPANG, "source": "indiana_parcel_assessor_igio",
             "reported_date": "2025-09-09",
             "owner_name": "Conder Malcolm L Jr & Rhonda L"},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens", "Scott Stevens"],
    )
    top = result["candidates"][0]
    assert result["verdict"]["category"] != "verified_current"
    assert top["independent_sources"] == 1
    assert top["best_tier"] == 3
    assert top["latest_reported_date"] == "2024-09-30"
    assert len(top["context_sources"]) == 2
    assert any(
        "Context only" in r for r in result["verdict"]["rationale"]
    )


def test_subject_owner_parcel_plus_aggregator_verifies_one_unit():
    result = score_address_evidence(
        [
            {"address": SPANG, "source": "TruePeopleSearch",
             "is_current": True},
            {"address": SPANG, "source": "indiana_assessor_dlgf",
             "reported_date": "2026-09-09",
             "owner_name": "STEVENS, SCOTT L"},
            {"address": SPANG, "source": "indiana_parcel_assessor_igio",
             "reported_date": "2026-09-09",
             "owner_name": "Stevens Scott L"},
            {"address": SPANG, "source": "Beacon",
             "reported_date": "2026-08-01",
             "owner_name": "Scott L Stevens"},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    top = result["candidates"][0]
    # DLGF + IGIO + Beacon = ONE official property unit.
    assert top["independent_sources"] == 2
    assert top["best_tier"] == 1
    assert result["verdict"]["category"] == "verified_current"


def test_owner_match_logic():
    assert owner_matches_subject(
        "Conder Malcolm L Jr & Rhonda L", ["Rhonda L Conder"]
    )
    assert owner_matches_subject(
        "STEVENS, NOAH L", ["Noah L Stevens"]
    )
    assert not owner_matches_subject(
        "STEVENS, NOAH L", ["Scott Lee Stevens"]
    )
    # Surname + first name in one segment is the documented
    # match even with an extra token.
    assert owner_matches_subject(
        "Stevens Scott Smith", ["Scott Lee Stevens"]
    )
    assert not owner_matches_subject("Stevens", ["Scott Stevens"])
    assert not owner_matches_subject("Scott", ["Scott Stevens"])


def test_bertrand_variants_one_candidate():
    result = score_address_evidence(
        [
            {"address": "3930 Bertrand Rd, IN, 46222",
             "source": "FamilyTreeNow",
             "reported_date": "2024-09-30"},
            {"address": "3930 Bertrand Rd, Indianapolis, IN, 46222",
             "source": "TruePeopleSearch",
             "reported_date": "2024-09-30"},
        ],
        today=TODAY,
        subject_names=["Scott Lee Stevens"],
    )
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["independent_sources"] == 1


def test_gather_parcel_date_not_inherited_by_aggregator():
    nodes = [
        {"uuid": "p1", "label": "Scott Lee Stevens",
         "type": "Individual",
         "props": {"full_name": "Scott Lee Stevens",
                   "first_name": "Scott", "middle_name": "Lee",
                   "last_name": "Stevens",
                   "investigation_role": "primary_subject"}},
        {"uuid": "l1", "label": SPANG, "type": "Location",
         "props": {"address": "1911 Spang Ave", "city": "Terre Haute",
                   "state": "IN", "zip": "47805",
                   "owner_name": "Conder Malcolm L Jr & Rhonda L",
                   "sources": ["indiana_parcel_assessor_igio"],
                   "reported_date": "2025-09-09"}},
    ]
    edges = [
        {"source": "p1", "target": "l1", "label": "LIVES_AT",
         "props": {"source": "truepeoplesearch",
                   "valid_until": "2024-09-30", "is_current": True}},
    ]
    result = address_verdict_for_person(nodes, edges, today=TODAY)
    top = result["candidates"][0]
    assert result["verdict"]["category"] != "verified_current"
    assert top["independent_sources"] == 1
    assert top["best_tier"] == 3
    assert top["latest_reported_date"] == "2024-09-30"
    assert len(top["context_sources"]) == 1


# --- 5. resolver token permutation -------------------------------------


def test_token_permuted_with_corroborator_is_candidate():
    result = ER.score_pair(
        {"full_name": "Rick Lee Stevens", "age": 72},
        {"full_name": "Stevens Rick Lee", "age": 72,
         "birth_date": "1954-08"},
    )
    assert result["verdict"] in ("merge", "review")
    assert any("permuted" in r for r in result["reasons"])


def test_token_permuted_without_corroborator_is_distinct():
    result = ER.score_pair(
        {"full_name": "Rick Lee Stevens"},
        {"full_name": "Stevens Rick Lee"},
    )
    assert result["verdict"] == "distinct"


def test_token_permuted_birth_conflict_never_merges():
    result = ER.score_pair(
        {"full_name": "Rick Lee Stevens", "birth_date": "1954-08",
         "phones": ["812-555-0100"]},
        {"full_name": "Stevens Rick Lee", "birth_date": "1960-01",
         "phones": ["812-555-0100"]},
    )
    assert result["verdict"] != "merge"


# --- 5b. shared-identifiers suppression --------------------------------


def test_shared_identifier_duplicate_holders_surfaced_without_candidate():
    """Name-agreeing holders + shared phone, no merge candidate:
    the item must surface instead of returning []. With a
    proposed candidate covering the pair, merge review owns it
    and the item is suppressed."""
    from uuid import uuid4

    from flowsint_core.core.services.review_service import ReviewService

    def node(nid, uuid, label, ntype, props=None):
        return SimpleNamespace(
            id=nid, uuid=uuid, nodeLabel=label, nodeType=ntype,
            nodeProperties=props or {},
        )

    def edge(eid, source, target, label="HAS_PHONE"):
        return SimpleNamespace(
            id=eid, source=source, target=target, label=label,
            properties={},
        )

    graph = SimpleNamespace(
        nodes=[
            node("n1", "seed-uuid", "Scott Lee Stevens", "individual",
                 {"investigation_role": "primary_subject"}),
            node("n2", "stub-uuid", "Scott Stevens", "individual", {}),
            node("n3", "phone-uuid", "812-555-0100", "phone", {}),
        ],
        edges=[edge("e1", "n1", "n3"), edge("e2", "n2", "n3")],
    )

    def make_service(candidates):
        service = ReviewService.__new__(ReviewService)
        service._get_sketch_with_permission = lambda *a, **k: None
        service._graph_uuid_sets = lambda sketch_id: (set(), set(), graph)
        service._suggestion_decisions = lambda sketch_id: {}
        service._roles_by_uuid = lambda sketch_id: {
            "seed-uuid": "primary_subject"
        }
        service._candidate_repo = SimpleNamespace(
            get_by_sketch=lambda sketch_id, status=None: candidates
        )
        return service

    items = make_service([]).shared_identifier_items(uuid4(), uuid4())
    assert len(items) == 1
    assert "duplicate" in items[0]["evidence"]
    assert {h["uuid"] for h in items[0]["holders"]} == {
        "seed-uuid", "stub-uuid",
    }

    candidate = SimpleNamespace(
        node_a_uuid="seed-uuid", node_b_uuid="stub-uuid"
    )
    items = make_service([candidate]).shared_identifier_items(
        uuid4(), uuid4()
    )
    assert items == []
