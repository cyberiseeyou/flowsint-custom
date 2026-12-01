"""Tests for RelationshipClassificationService (Phase 2)."""

import pytest

from flowsint_core.core.enums import ClassificationKind, VerificationStatus
from flowsint_core.core.repositories import (
    InvestigationRepository,
    RelationshipClassificationRepository,
    SketchRepository,
)
from flowsint_core.core.services.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from flowsint_core.core.services.relationship_classification_service import (
    RelationshipClassificationService,
)
from flowsint_core.core.types import Role

from .collections_helpers import fake_graph_factory, family_graph, make_sketch

RELATED_UUID = "88888888-8888-8888-8888-888888888888"


def _service(db_session, graph=None):
    return RelationshipClassificationService(
        db=db_session,
        classification_repo=RelationshipClassificationRepository(db_session),
        sketch_repo=SketchRepository(db_session),
        investigation_repo=InvestigationRepository(db_session),
        graph_service_factory=fake_graph_factory(graph or family_graph()),
    )


def test_classify_creates_row_with_graph_label(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    row = service.classify(
        sketch_id,
        user_id,
        RELATED_UUID,
        ClassificationKind.FAMILY,
        confidence_source="B",
        confidence_credibility=4,
    )
    assert row.relationship_uuid == RELATED_UUID
    assert row.label == "RELATED_TO"  # filled from the graph
    assert row.classification == ClassificationKind.FAMILY
    assert row.verification_status == VerificationStatus.UNVERIFIED
    assert row.confidence_source == "B"
    assert row.confidence_credibility == 4


def test_reclassify_updates_row_in_place(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    first = service.classify(
        sketch_id, user_id, RELATED_UUID, ClassificationKind.FAMILY
    )
    second = service.classify(
        sketch_id,
        user_id,
        RELATED_UUID,
        ClassificationKind.PERSONAL,
        notes="Actually just friends",
    )
    assert second.id == first.id
    assert second.classification == ClassificationKind.PERSONAL
    assert second.notes == "Actually just friends"
    assert len(service.list_classifications(sketch_id, user_id)) == 1


def test_classify_rejects_out_of_range_confidence(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    with pytest.raises(ValidationError, match="A-F"):
        service.classify(
            sketch_id,
            user_id,
            RELATED_UUID,
            ClassificationKind.FAMILY,
            confidence_source="G",
        )
    with pytest.raises(ValidationError, match="1-6"):
        service.classify(
            sketch_id,
            user_id,
            RELATED_UUID,
            ClassificationKind.FAMILY,
            confidence_credibility=9,
        )
    with pytest.raises(ValidationError, match="1-6"):
        service.classify(
            sketch_id,
            user_id,
            RELATED_UUID,
            ClassificationKind.FAMILY,
            confidence_credibility=0,
        )


def test_classify_rejects_unknown_relationship(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    with pytest.raises(ValidationError, match="not found in sketch graph"):
        service.classify(
            sketch_id,
            user_id,
            "99999999-9999-9999-9999-999999999999",
            ClassificationKind.FAMILY,
        )


def test_classify_rejects_label_mismatch(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    with pytest.raises(ValidationError, match="does not match"):
        service.classify(
            sketch_id,
            user_id,
            RELATED_UUID,
            ClassificationKind.FAMILY,
            label="MARRIED_TO",
        )


def test_get_missing_classification(db_session):
    user_id, sketch_id = make_sketch(db_session)
    service = _service(db_session)
    with pytest.raises(NotFoundError):
        service.get_classification(sketch_id, user_id, RELATED_UUID)


def test_editor_cannot_verify_but_admin_can(db_session):
    editor_id, sketch_id = make_sketch(db_session, roles=[Role.EDITOR])
    service = _service(db_session)
    with pytest.raises(PermissionDeniedError):
        service.classify(
            sketch_id,
            editor_id,
            RELATED_UUID,
            ClassificationKind.FAMILY,
            verification_status=VerificationStatus.VERIFIED,
        )
    # Editor may set any other status.
    row = service.classify(
        sketch_id,
        editor_id,
        RELATED_UUID,
        ClassificationKind.FAMILY,
        verification_status=VerificationStatus.CORROBORATED,
    )
    assert row.verification_status == VerificationStatus.CORROBORATED


def test_admin_can_verify(db_session):
    user_id, sketch_id = make_sketch(db_session, roles=[Role.ADMIN])
    service = _service(db_session)
    row = service.classify(
        sketch_id,
        user_id,
        RELATED_UUID,
        ClassificationKind.FAMILY,
        verification_status=VerificationStatus.VERIFIED,
    )
    assert row.verification_status == VerificationStatus.VERIFIED


def test_viewer_can_read_but_not_classify(db_session):
    user_id, sketch_id = make_sketch(db_session, roles=[Role.VIEWER])
    service = _service(db_session)
    with pytest.raises(PermissionDeniedError):
        service.classify(
            sketch_id, user_id, RELATED_UUID, ClassificationKind.FAMILY
        )
    assert service.list_classifications(sketch_id, user_id) == []


def test_relationship_classifications_are_scoped_to_sketch(db_session):
    user_a, sketch_a = make_sketch(db_session)
    user_b, sketch_b = make_sketch(db_session)
    service = _service(db_session)
    first = service.classify(
        sketch_a, user_a, RELATED_UUID, ClassificationKind.FAMILY
    )
    second = service.classify(
        sketch_b, user_b, RELATED_UUID, ClassificationKind.PROFESSIONAL
    )
    assert first.sketch_id == sketch_a
    assert second.sketch_id == sketch_b
    assert first.id != second.id
    assert service.get_classification(sketch_a, user_a, RELATED_UUID).id == first.id
    assert service.get_classification(sketch_b, user_b, RELATED_UUID).id == second.id
