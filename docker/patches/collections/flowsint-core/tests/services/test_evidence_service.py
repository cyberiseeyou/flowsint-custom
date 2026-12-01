"""Tests for EvidenceService (Advanced Collections, Phase 2)."""

import pytest

from flowsint_core.core.enums import EvidenceTargetType
from flowsint_core.core.repositories import (
    CollectionRepository,
    EvidenceRepository,
    InvestigationRepository,
    SketchRepository,
)
from flowsint_core.core.services.evidence_service import EvidenceService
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
