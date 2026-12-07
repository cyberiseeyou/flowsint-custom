"""Tests for EvidenceService (Advanced Collections, Phase 2).

Track I3 adds automatic run evidence: one idempotent record
per enrichment job linking targets, created nodes, and
updated nodes, carrying source URLs, the gate scorecard, and
sources checked/unchecked for every terminal status.
"""

import pytest

from flowsint_core.core.enums import EnrichmentJobStatus, EvidenceTargetType
from flowsint_core.core.models import EnrichmentJob
from flowsint_core.core.repositories import (
    CollectionRepository,
    EvidenceRepository,
    InvestigationRepository,
    SketchRepository,
)
from flowsint_core.core.services.evidence_service import (
    EvidenceService,
    combine_run_outcomes,
    extract_graph_outcome,
)
from flowsint_core.core.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)

from .collections_helpers import fake_graph_factory, family_graph, make_sketch

NODE_UUID = "11111111-1111-1111-1111-111111111111"
EDGE_UUID = "88888888-8888-8888-8888-888888888888"


def _service(db_session, graph=None):
    return EvidenceService(
        db=db_session,
        evidence_repo=EvidenceRepository(db_session),
        collection_repo=CollectionRepository(db_session),
        sketch_repo=SketchRepository(db_session),
        investigation_repo=InvestigationRepository(db_session),
        graph_service_factory=fake_graph_factory(graph or family_graph()),
    )


def test_create_and_get_record(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    record = service.create_record(
        sketch_id,
        user_id,
        "Marriage license 2014-0000676",
        source_type="document",
        source_url="https://example.invalid/license",
    )
    assert record.id is not None
    assert record.title == "Marriage license 2014-0000676"
    assert record.collected_at is not None
    fetched = service.get_record(sketch_id, user_id, record.id)
    assert fetched.id == record.id


def test_create_requires_title(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    with pytest.raises(ValidationError):
        service.create_record(sketch_id, user_id, "  ")


def test_link_to_node_and_list_by_target(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    record = service.create_record(sketch_id, user_id, "Photo")
    link = service.link_evidence(
        sketch_id,
        user_id,
        record.id,
        EvidenceTargetType.NODE,
        NODE_UUID,
        link_type="depicts",
    )
    assert link.target_uuid == NODE_UUID
    assert link.link_type == "depicts"
    linked = service.list_by_target(
        sketch_id, user_id, EvidenceTargetType.NODE, NODE_UUID
    )
    assert [r.id for r in linked] == [record.id]
    assert len(service.list_links(sketch_id, user_id, record.id)) == 1


def test_link_to_relationship(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    record = service.create_record(sketch_id, user_id, "Case file")
    link = service.link_evidence(
        sketch_id, user_id, record.id, EvidenceTargetType.RELATIONSHIP, EDGE_UUID
    )
    assert link.target_type == EvidenceTargetType.RELATIONSHIP


def test_link_rejects_unknown_target(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    record = service.create_record(sketch_id, user_id, "Photo")
    with pytest.raises(ValidationError, match="not found in sketch graph"):
        service.link_evidence(
            sketch_id,
            user_id,
            record.id,
            EvidenceTargetType.NODE,
            "99999999-9999-9999-9999-999999999999",
        )


def test_duplicate_link_conflicts(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    record = service.create_record(sketch_id, user_id, "Photo")
    service.link_evidence(
        sketch_id, user_id, record.id, EvidenceTargetType.NODE, NODE_UUID
    )
    with pytest.raises(ConflictError):
        service.link_evidence(
            sketch_id, user_id, record.id, EvidenceTargetType.NODE, NODE_UUID
        )


def test_unlink_keeps_record_and_target(db_session):
    user_id, sketch_id = make_sketch(db_session)
    graph = family_graph()
    service = _service(db_session, graph)
    record = service.create_record(sketch_id, user_id, "Photo")
    service.link_evidence(
        sketch_id, user_id, record.id, EvidenceTargetType.NODE, NODE_UUID
    )
    service.unlink_evidence(
        sketch_id, user_id, record.id, EvidenceTargetType.NODE, NODE_UUID
    )
    # The record still exists, and the graph node is untouched.
    assert service.get_record(sketch_id, user_id, record.id).id == record.id
    assert service.list_links(sketch_id, user_id, record.id) == []
    assert any(n.uuid == NODE_UUID for n in graph.nodes)
    with pytest.raises(NotFoundError):
        service.unlink_evidence(
            sketch_id, user_id, record.id, EvidenceTargetType.NODE, NODE_UUID
        )


def test_link_to_collection(db_session):
    from flowsint_core.core.repositories import CollectionRepository
    from flowsint_core.core.services.collection_service import CollectionService
    from flowsint_core.core.repositories import CollectionMemberRepository

    user_id, sketch_id = make_sketch(db_session)
    collections = CollectionService(
        db=db_session,
        collection_repo=CollectionRepository(db_session),
        member_repo=CollectionMemberRepository(db_session),
        sketch_repo=SketchRepository(db_session),
        investigation_repo=InvestigationRepository(db_session),
        graph_service_factory=fake_graph_factory(family_graph()),
    )
    collection = collections.create_collection(sketch_id, user_id, "People")
    service = _service(db_session)
    record = service.create_record(sketch_id, user_id, "Group photo")
    link = service.link_evidence(
        sketch_id,
        user_id,
        record.id,
        EvidenceTargetType.COLLECTION,
        str(collection.id),
    )
    assert link.target_uuid == str(collection.id)


RHONDA_UUID = "22222222-2222-2222-2222-222222222222"
DENISE_UUID = "33333333-3333-3333-3333-333333333333"
ADDRESS_UUID = "44444444-4444-4444-4444-444444444444"


def _make_job(db_session, sketch_id, enricher="individual_to_tps"):
    job = EnrichmentJob(
        sketch_id=sketch_id,
        enricher_name=enricher,
        target_node_uuids=[NODE_UUID],
        target_labels=["Malcolm Conder"],
        status=EnrichmentJobStatus.SUCCEEDED,
    )
    db_session.add(job)
    db_session.flush()
    return job


def _link_types(service, sketch_id, user_id, record_id):
    return {
        link.target_uuid: link.link_type
        for link in service.list_links(sketch_id, user_id, record_id)
    }


def test_run_evidence_links_created_changed_and_targets(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    job = _make_job(db_session, sketch_id)
    record = service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        created_node_uuids=[RHONDA_UUID],
        # The target also changed: target precedence keeps it
        # retrieval_target; Denise is updated-only.
        changed_node_uuids=[NODE_UUID, DENISE_UUID],
        records_returned=3,
        status="succeeded",
        outcome={
            "source_url": "https://www.truepeoplesearch.com/results?x=1",
            "source_urls": [
                "https://www.truepeoplesearch.com/results?x=1",
                "https://www.truepeoplesearch.com/details/y",
            ],
            "sources_checked": ["truepeoplesearch"],
            "sources_unchecked": [],
            "collected_at": "2026-12-02T10:05:00+00:00",
            "identity_verification": {
                "verdict": "verified",
                "score": 0.91,
                "matched": ["name", "city"],
                "contradicted": [],
            },
            "scan_id": "scan-42",
        },
        created_by=user_id,
    )
    assert record.enrichment_job_id == job.id
    assert record.source_url == "https://www.truepeoplesearch.com/results?x=1"
    assert record.source_urls == [
        "https://www.truepeoplesearch.com/results?x=1",
        "https://www.truepeoplesearch.com/details/y",
    ]
    assert record.payload_ref == "scan:scan-42"
    assert record.collected_at is not None
    assert record.collected_at.isoformat().startswith("2026-12-02T10:05:00")
    assert record.outcome["status"] == "succeeded"
    assert record.outcome["created_count"] == 1
    assert record.outcome["changed_count"] == 2
    assert record.outcome["sources_checked"] == ["truepeoplesearch"]
    assert record.outcome["gate"]["verdict"] == "verified"
    assert record.outcome["gate"]["score"] == 0.91

    links = _link_types(service, sketch_id, user_id, record.id)
    assert links == {
        NODE_UUID: "retrieval_target",
        RHONDA_UUID: "created_by_run",
        DENISE_UUID: "updated_by_run",
    }
    # Created nodes surface the evidence (E3 regression).
    by_created = service.list_by_target(
        sketch_id, user_id, EvidenceTargetType.NODE, RHONDA_UUID
    )
    assert [r.id for r in by_created] == [record.id]


def test_run_evidence_is_idempotent_per_job(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    job = _make_job(db_session, sketch_id)
    first = service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        created_node_uuids=[RHONDA_UUID],
        records_returned=1,
        status="succeeded",
        created_by=user_id,
    )
    second = service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        created_node_uuids=[RHONDA_UUID, ADDRESS_UUID],
        records_returned=2,
        status="succeeded",
        created_by=user_id,
    )
    assert second.id == first.id
    records = service.list_records(sketch_id, user_id)
    assert [r.id for r in records] == [first.id]
    links = _link_types(service, sketch_id, user_id, first.id)
    assert links == {
        NODE_UUID: "retrieval_target",
        RHONDA_UUID: "created_by_run",
        ADDRESS_UUID: "created_by_run",
    }
    assert second.outcome["created_count"] == 2
    assert second.outcome["records_returned"] == 2


def test_run_evidence_retry_prunes_stale_run_links(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    job = _make_job(db_session, sketch_id)
    record = service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        created_node_uuids=[RHONDA_UUID, DENISE_UUID],
        status="succeeded",
        created_by=user_id,
    )
    # Investigator adds a manual link; it must survive retries.
    service.link_evidence(
        sketch_id,
        user_id,
        record.id,
        EvidenceTargetType.NODE,
        ADDRESS_UUID,
        link_type="depicts",
    )
    service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        created_node_uuids=[RHONDA_UUID],
        status="succeeded",
        created_by=user_id,
    )
    links = _link_types(service, sketch_id, user_id, record.id)
    assert DENISE_UUID not in links
    assert links[ADDRESS_UUID] == "depicts"
    assert links[RHONDA_UUID] == "created_by_run"


def test_failed_run_leaves_attempt_evidence(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    job = _make_job(db_session, sketch_id)
    record = service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        status="failed",
        outcome={
            "error": "RuntimeError: chrome exploded",
            "sources_checked": ["truepeoplesearch"],
            "sources_unchecked": [
                {"source": "thatsthem", "reason": "not reached"}
            ],
        },
        created_by=user_id,
    )
    assert "attempt" in record.title
    assert record.outcome["status"] == "failed"
    assert record.outcome["error"] == "RuntimeError: chrome exploded"
    assert record.outcome["sources_checked"] == ["truepeoplesearch"]
    assert record.outcome["sources_unchecked"] == [
        {"source": "thatsthem", "reason": "not reached"}
    ]
    assert "chrome exploded" in record.description
    links = _link_types(service, sketch_id, user_id, record.id)
    assert links == {NODE_UUID: "retrieval_target"}


def test_no_match_run_still_leaves_evidence(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    job = _make_job(db_session, sketch_id)
    record = service.create_run_evidence(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        status="incomplete",
        outcome={
            "reason": "no verified match",
            "sources_checked": ["truepeoplesearch"],
            "source_url": "https://www.truepeoplesearch.com/results?x=none",
        },
        created_by=user_id,
    )
    assert record.outcome["status"] == "incomplete"
    assert record.outcome["reason"] == "no verified match"
    assert record.source_url.endswith("x=none")
    assert "no verified match" in record.description


def test_extract_graph_outcome_reads_stamps():
    props = {
        "phone-1": {
            "source_url": "https://www.truepeoplesearch.com/results?x=1",
            "source": "truepeoplesearch",
            "collected_at": "2026-12-02T10:05:00+00:00",
            "identity_verification": '{"verdict": "verified", "score": 0.9}',
        },
        "record-1": {
            "doc_type": "People Search Record",
            "source_url": "https://www.truepeoplesearch.com/results?x=1",
        },
        "other": {"source_url": "https://unrelated.example/"},
    }
    outcome = extract_graph_outcome(props, ["phone-1", "record-1"], [])
    assert outcome["source_url"] == (
        "https://www.truepeoplesearch.com/results?x=1"
    )
    assert outcome["record_document_uuids"] == ["record-1"]
    assert outcome["sources_checked"] == ["truepeoplesearch"]
    assert outcome["gate"]["verdict"] == "verified"
    assert outcome["collected_at"] == "2026-12-02T10:05:00+00:00"


def test_combine_run_outcomes_unions_lists():
    combined = combine_run_outcomes(
        {
            "source_url": "https://a.example/",
            "source_urls": ["https://a.example/"],
            "sources_checked": ["tps"],
            "collected_at": "2026-12-02T10:05:00+00:00",
        },
        {
            "source_urls": ["https://b.example/"],
            "sources_checked": ["tps", "thatsthem"],
            "sources_unchecked": [{"source": "carrier", "reason": "no key"}],
            "collected_at": "2026-12-02T10:04:00+00:00",
        },
    )
    assert combined["source_url"] == "https://a.example/"
    assert combined["source_urls"] == [
        "https://a.example/",
        "https://b.example/",
    ]
    assert combined["sources_checked"] == ["tps", "thatsthem"]
    assert combined["sources_unchecked"] == [
        {"source": "carrier", "reason": "no key"}
    ]
    # Later fragments win for scalars they set.
    assert combined["collected_at"] == "2026-12-02T10:04:00+00:00"


def test_create_retrieval_record_delegates_to_run_evidence(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    job = _make_job(db_session, sketch_id)
    record = service.create_retrieval_record(
        sketch_id,
        job.id,
        "individual_to_tps",
        ["Malcolm Conder"],
        [NODE_UUID],
        records_returned=2,
        created_by=user_id,
    )
    assert record.enrichment_job_id == job.id
    assert record.outcome["status"] == "succeeded"
    links = _link_types(service, sketch_id, user_id, record.id)
    assert links == {NODE_UUID: "retrieval_target"}


def test_evidence_records_are_isolated_between_sketches(db_session):
    user_a, sketch_a = make_sketch(db_session)
    user_b, sketch_b = make_sketch(db_session)
    service = _service(db_session)
    record = service.create_record(sketch_a, user_a, "Private sketch evidence")
    assert record.sketch_id == sketch_a
    assert [item.id for item in service.list_records(sketch_a, user_a)] == [record.id]
    assert service.list_records(sketch_b, user_b) == []
    with pytest.raises(NotFoundError):
        service.get_record(sketch_b, user_b, record.id)
    with pytest.raises(NotFoundError):
        service.link_evidence(
            sketch_b, user_b, record.id, EvidenceTargetType.NODE, NODE_UUID
        )
