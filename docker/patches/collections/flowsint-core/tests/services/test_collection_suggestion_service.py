"""Tests for CollectionSuggestionService (Advanced Collections, Phase 2)."""

import pytest

from flowsint_core.core.enums import CollectionMemberType, SuggestionStatus
from flowsint_core.core.repositories import (
    CollectionMemberRepository,
    CollectionRepository,
    CollectionSuggestionRepository,
    InvestigationRepository,
    SketchRepository,
)
from flowsint_core.core.services.collection_suggestion_service import (
    CollectionSuggestionService,
    generate_candidates,
)
from flowsint_core.core.services.exceptions import ValidationError
from flowsint_core.core.types import Role

from .collections_helpers import (
    fake_graph_factory,
    family_graph,
    make_node,
    make_sketch,
)
from flowsint_core.core.graph import GraphData


def _service(db_session, graph=None):
    return CollectionSuggestionService(
        db=db_session,
        suggestion_repo=CollectionSuggestionRepository(db_session),
        collection_repo=CollectionRepository(db_session),
        member_repo=CollectionMemberRepository(db_session),
        sketch_repo=SketchRepository(db_session),
        investigation_repo=InvestigationRepository(db_session),
        graph_service_factory=fake_graph_factory(graph or family_graph()),
    )


def test_rules_produce_expected_groups():
    candidates = generate_candidates(family_graph())
    by_rule = {}
    for candidate in candidates:
        by_rule.setdefault(candidate["rule_name"], []).append(candidate)
    # Entity types: 3 individuals + 1 location.
    assert any("Individuals (3)" in c["suggested_name"] for c in by_rule["entity_type"])
    # Shared address: 3 people at 1911 Spang Ave.
    shared = by_rule["shared_address"]
    assert len(shared) == 1
    assert "1911 Spang Ave" in shared[0]["suggested_name"]
    assert len(shared[0]["member_uuids"]) == 3
    # Family name: 2 Conders.
    family = by_rule["family_name"]
    assert len(family) == 1
    assert "Conder" in family[0]["suggested_name"]
    assert len(family[0]["member_uuids"]) == 2
    # Every member entry is a node uuid dict.
    for candidate in candidates:
        for entry in candidate["member_uuids"]:
            assert entry["member_type"] == "node"
            assert entry["member_id"]


def test_rules_ignore_singletons():
    graph = GraphData(
        nodes=[make_node("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "Solo", "individual", {"last_name": "Solo"})],
        edges=[],
    )
    assert generate_candidates(graph) == []


def test_generate_persists_and_dedupes(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    created = service.generate_suggestions(sketch_id, user_id)
    # entity_type (individuals) + shared_address + family_name = 3.
    assert len(created) == 3
    assert all(s.status == SuggestionStatus.PENDING for s in created)
    assert all(s.confidence_source == "C" for s in created)
    assert all(s.confidence_credibility == 3 for s in created)
    # Second run creates nothing new.
    assert service.generate_suggestions(sketch_id, user_id) == []
    assert len(service.list_suggestions(sketch_id, user_id)) == 3


def test_accept_creates_collection_with_members(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    created = service.generate_suggestions(sketch_id, user_id)
    family = next(s for s in created if s.rule_name == "family_name")
    collection = service.accept_suggestion(sketch_id, user_id, family.id)
    assert collection.name == family.suggested_name
    assert collection.is_automatic is True
    from flowsint_core.core.repositories import CollectionMemberRepository

    members = CollectionMemberRepository(db_session).get_by_collection(collection.id)
    assert len(members) == 2
    assert {m.member_type for m in members} == {CollectionMemberType.NODE}
    # Suggestion is marked accepted.
    accepted = service.get_suggestion(sketch_id, user_id, family.id)
    assert accepted.status == SuggestionStatus.ACCEPTED
    assert accepted.reviewed_by == user_id


def test_reject_marks_rejected(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    created = service.generate_suggestions(sketch_id, user_id)
    rejected = service.reject_suggestion(sketch_id, user_id, created[0].id)
    assert rejected.status == SuggestionStatus.REJECTED
    assert rejected.reviewed_by == user_id
    pending = service.list_suggestions(
        sketch_id, user_id, status=SuggestionStatus.PENDING
    )
    assert len(pending) == len(created) - 1


def test_accept_twice_is_rejected(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    created = service.generate_suggestions(sketch_id, user_id)
    service.accept_suggestion(sketch_id, user_id, created[0].id)
    with pytest.raises(ValidationError, match="already accepted"):
        service.accept_suggestion(sketch_id, user_id, created[0].id)


def test_accept_with_stale_member_fails(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    created = service.generate_suggestions(sketch_id, user_id)
    family = next(s for s in created if s.rule_name == "family_name")
    # The graph loses one Conder after the suggestion was made.
    smaller = family_graph()
    smaller.nodes = [n for n in smaller.nodes if n.uuid != "22222222-2222-2222-2222-222222222222"]
    service._graph_service_factory = fake_graph_factory(smaller)
    with pytest.raises(ValidationError, match="no longer in the sketch graph"):
        service.accept_suggestion(sketch_id, user_id, family.id)


def test_viewer_cannot_generate(db_session):
    from flowsint_core.core.services.exceptions import PermissionDeniedError

    user_id, sketch_id = make_sketch(db_session, roles=[Role.VIEWER])
    service = _service(db_session)
    with pytest.raises(PermissionDeniedError):
        service.generate_suggestions(sketch_id, user_id)
