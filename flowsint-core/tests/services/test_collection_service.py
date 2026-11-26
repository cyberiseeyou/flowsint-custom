"""Tests for CollectionService (Advanced Collections, Phase 2)."""

import pytest

from flowsint_core.core.enums import CollectionMemberType
from flowsint_core.core.repositories import (
    CollectionMemberRepository,
    CollectionRepository,
    InvestigationRepository,
    SketchRepository,
)
from flowsint_core.core.services.collection_service import CollectionService
from flowsint_core.core.services.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from flowsint_core.core.types import Role

from .collections_helpers import (
    fake_graph_factory,
    family_graph,
    make_sketch,
)


def _service(db_session, graph=None):
    return CollectionService(
        db=db_session,
        collection_repo=CollectionRepository(db_session),
        member_repo=CollectionMemberRepository(db_session),
        sketch_repo=SketchRepository(db_session),
        investigation_repo=InvestigationRepository(db_session),
        graph_service_factory=fake_graph_factory(graph or family_graph()),
    )


def test_create_and_get_collection(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    collection = service.create_collection(
        sketch_id, user_id, "Conder family", description="Relatives"
    )
    assert collection.id is not None
    assert collection.sketch_id == sketch_id
    assert collection.name == "Conder family"
    fetched = service.get_collection(sketch_id, user_id, collection.id)
    assert fetched.id == collection.id


def test_create_requires_name(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    with pytest.raises(ValidationError):
        service.create_collection(sketch_id, user_id, "   ")


def test_list_collections_and_top_level(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    parent = service.create_collection(sketch_id, user_id, "Parent")
    service.create_collection(
        sketch_id, user_id, "Child", parent_collection_id=parent.id
    )
    service.create_collection(sketch_id, user_id, "Other")
    assert len(service.list_collections(sketch_id, user_id)) == 3
    top = service.list_collections(sketch_id, user_id, top_level_only=True)
    assert {c.name for c in top} == {"Parent", "Other"}


def test_move_rejects_cycle(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    parent = service.create_collection(sketch_id, user_id, "Parent")
    child = service.create_collection(
        sketch_id, user_id, "Child", parent_collection_id=parent.id
    )
    with pytest.raises(ValidationError, match="cycle"):
        service.move_collection(sketch_id, user_id, parent.id, child.id)
    with pytest.raises(ValidationError, match="own parent"):
        service.move_collection(sketch_id, user_id, parent.id, parent.id)
    moved = service.move_collection(sketch_id, user_id, child.id, None)
    assert moved.parent_collection_id is None


def test_add_member_and_reject_unknown_uuid(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    collection = service.create_collection(sketch_id, user_id, "People")
    node_uuid = "11111111-1111-1111-1111-111111111111"
    member = service.add_member(
        sketch_id, user_id, collection.id, CollectionMemberType.NODE, node_uuid
    )
    assert member.member_id == node_uuid
    assert len(service.list_members(sketch_id, user_id, collection.id)) == 1
    with pytest.raises(ValidationError, match="not found in sketch graph"):
        service.add_member(
            sketch_id,
            user_id,
            collection.id,
            CollectionMemberType.NODE,
            "99999999-9999-9999-9999-999999999999",
        )
    with pytest.raises(ValidationError, match="not found in sketch graph"):
        service.add_member(
            sketch_id,
            user_id,
            collection.id,
            CollectionMemberType.RELATIONSHIP,
            node_uuid,  # a node uuid is not a relationship uuid
        )


def test_add_duplicate_member_conflicts(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    collection = service.create_collection(sketch_id, user_id, "People")
    node_uuid = "11111111-1111-1111-1111-111111111111"
    service.add_member(
        sketch_id, user_id, collection.id, CollectionMemberType.NODE, node_uuid
    )
    with pytest.raises(ConflictError):
        service.add_member(
            sketch_id, user_id, collection.id, CollectionMemberType.NODE, node_uuid
        )


def test_remove_member_and_missing_member(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    collection = service.create_collection(sketch_id, user_id, "People")
    node_uuid = "11111111-1111-1111-1111-111111111111"
    service.add_member(
        sketch_id, user_id, collection.id, CollectionMemberType.NODE, node_uuid
    )
    service.remove_member(
        sketch_id, user_id, collection.id, CollectionMemberType.NODE, node_uuid
    )
    assert service.list_members(sketch_id, user_id, collection.id) == []
    with pytest.raises(NotFoundError):
        service.remove_member(
            sketch_id, user_id, collection.id, CollectionMemberType.NODE, node_uuid
        )


def test_delete_collection_promotes_children_and_keeps_graph(db_session):
    user_id, sketch_id = make_sketch(db_session)
    graph = family_graph()
    service = _service(db_session, graph)
    parent = service.create_collection(sketch_id, user_id, "Parent")
    child = service.create_collection(
        sketch_id, user_id, "Child", parent_collection_id=parent.id
    )
    service.add_member(
        sketch_id,
        user_id,
        parent.id,
        CollectionMemberType.NODE,
        "11111111-1111-1111-1111-111111111111",
    )
    service.delete_collection(sketch_id, user_id, parent.id)
    with pytest.raises(NotFoundError):
        service.get_collection(sketch_id, user_id, parent.id)
    # Child is promoted to top-level, not deleted.
    promoted = service.get_collection(sketch_id, user_id, child.id)
    assert promoted.parent_collection_id is None
    # The graph itself is untouched: same nodes and edges.
    assert len(graph.nodes) == 4
    assert len(graph.edges) == 4


def test_viewer_cannot_create_collection(db_session):
    user_id, sketch_id = make_sketch(db_session, roles=[Role.VIEWER])
    service = _service(db_session)
    with pytest.raises(PermissionDeniedError):
        service.create_collection(sketch_id, user_id, "Nope")


def test_editor_can_create_but_not_delete(db_session):
    user_id, sketch_id = make_sketch(db_session, roles=[Role.EDITOR])
    service = _service(db_session)
    collection = service.create_collection(sketch_id, user_id, "Editable")
    assert collection.id is not None
    with pytest.raises(PermissionDeniedError):
        service.delete_collection(sketch_id, user_id, collection.id)


def test_admin_can_delete(db_session):
    user_id, sketch_id = make_sketch(db_session, roles=[Role.ADMIN])
    service = _service(db_session)
    collection = service.create_collection(sketch_id, user_id, "Deletable")
    service.delete_collection(sketch_id, user_id, collection.id)
    with pytest.raises(NotFoundError):
        service.get_collection(sketch_id, user_id, collection.id)
