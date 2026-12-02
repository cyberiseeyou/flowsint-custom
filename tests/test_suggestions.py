"""Tests for the suggestion rework in review_service.py.

Covers Mat's 2026-12-01 model: a shared phone/email never
proposes a direct person-to-person edge (it surfaces as a
shared-identifier review item with a temporal verdict), only
co-residence proposes a relationship, suggestions can be
dismissed persistently or accepted with a manually chosen
label, and dismissing a shared-identifier item removes legacy
POSSIBLE_CONNECTION annotation edges.

Run: python -m pytest tests/test_suggestions.py -q
"""
from __future__ import annotations

import sys
import types
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from test_contradiction_review import (
    FakeAudit,
    FakeRepo,
    make_edge,
    make_node,
    review_service,
)


class FakeSuggestionReviewRepo:
    """In-memory SuggestionReviewRepository double."""

    def __init__(self) -> None:
        self.rows: Dict[str, SimpleNamespace] = {}

    def get_by_sketch(self, sketch_id: Any) -> List[Any]:
        return list(self.rows.values())

    def get_by_key(self, sketch_id: Any, key: str) -> Optional[Any]:
        return self.rows.get(key)

    def record_decision(
        self, sketch_id: Any, key: str, kind: str, status: str,
        label: Any = None, notes: Any = None, decided_by: Any = None,
        decided_at: Any = None,
    ) -> Any:
        row = SimpleNamespace(
            sketch_id=sketch_id, suggestion_key=key, kind=kind,
            status=status, label=label, notes=notes,
            decided_by=decided_by, decided_at=decided_at,
        )
        self.rows[key] = row
        return row


class FakeGraphService:
    """Graph-service double mutating the fake graph in place."""

    def __init__(self, graph: Any) -> None:
        self._graph = graph
        self.created: List[Dict[str, Any]] = []
        self.deleted: List[str] = []

    def create_relationship(self, a: Any, b: Any, label: str) -> None:
        edge = make_edge(a, b, label)
        edge.properties = {}
        self._graph.edges.append(edge)
        self.created.append({"a": a.id, "b": b.id, "label": label})

    def delete_relationships(self, relationship_ids: List[str]) -> int:
        self.deleted.extend(relationship_ids)
        before = len(self._graph.edges)
        self._graph.edges = [
            e for e in self._graph.edges if e.id not in set(relationship_ids)
        ]
        return before - len(self._graph.edges)


def _install_graph_stubs() -> None:
    """Stub create_graph_service + classification service imports."""
    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.create_graph_service = lambda **kwargs: None  # type: ignore[attr-defined]
    module = types.ModuleType(
        "flowsint_core.core.services.relationship_classification_service"
    )

    class _Classification:
        def classify(self, *args: Any, **kwargs: Any) -> Any:
            return SimpleNamespace(id=uuid.uuid4())

    module.create_relationship_classification_service = (  # type: ignore[attr-defined]
        lambda db: _Classification()
    )
    sys.modules[
        "flowsint_core.core.services.relationship_classification_service"
    ] = module


_install_graph_stubs()

SKETCH_ID = uuid.uuid4()
USER_ID = uuid.uuid4()


def edge_with_props(
    source: SimpleNamespace, target: SimpleNamespace, label: str,
    props: Optional[Dict[str, Any]] = None,
) -> SimpleNamespace:
    """Fake edge carrying relationship properties."""
    edge = make_edge(source, target, label)
    edge.properties = dict(props or {})
    return edge


def build(
    nodes: List[SimpleNamespace],
    edges: List[SimpleNamespace],
    subjects: Optional[List[Any]] = None,
) -> Any:
    """ReviewService wired to fakes + a fake graph service."""
    graph = SimpleNamespace(nodes=nodes, edges=edges)
    graph_service = FakeGraphService(graph)
    service = review_service.ReviewService(
        db=None,
        sketch_repo=FakeRepo(),
        investigation_repo=FakeRepo(),
        observation_repo=FakeRepo(),
        candidate_repo=FakeRepo(),
        job_repo=FakeRepo(),
        subject_repo=FakeRepo(subjects),
        suggestion_repo=FakeRepo(),
        audit_service=FakeAudit(),
        graph_service_factory=lambda **kwargs: graph_service,
        suggestion_review_repo=FakeSuggestionReviewRepo(),
    )
    service._test_graph = graph
    service._fake_graph_service = graph_service
    return service


def subject_row(node: SimpleNamespace, role: str) -> SimpleNamespace:
    """Fake PrimarySubject row."""
    return SimpleNamespace(node_uuid=node.uuid, role=role)


class SharedIdentifierTests(unittest.TestCase):
    """Shared phones surface as items, never as edge proposals."""

    def _charlene_setup(self) -> Any:
        kenny = make_node("Individual", "Kenneth R Ingram", {})
        charlene = make_node("Individual", "Charlene Cosby", {
            "temporal_relevance": "temporal_overlap",
            "temporal_basis": "both lived in Terre Haute, IN during "
                              "overlapping periods",
            "holder_kind": "prior",
        })
        phone = make_node("Phone", "+18128414949", {})
        edges = [
            edge_with_props(kenny, phone, "HAS_PHONE",
                            {"last_reported": "2025-12"}),
            edge_with_props(charlene, phone, "HAS_PHONE",
                            {"last_reported": "2021-04",
                             "holder_kind": "prior"}),
            edge_with_props(kenny, charlene, "POSSIBLE_CONNECTION", {}),
        ]
        return kenny, charlene, phone, edges

    def test_shared_phone_is_item_not_relationship_suggestion(self) -> None:
        kenny, charlene, phone, edges = self._charlene_setup()
        service = build(
            [kenny, charlene, phone], edges,
            subjects=[subject_row(kenny, "primary_subject")],
        )
        items = service.shared_identifier_items(SKETCH_ID, USER_ID)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["verdict"], "temporal_overlap")
        self.assertEqual(item["identifier"]["label"], "+18128414949")
        holders = {h["label"]: h for h in item["holders"]}
        self.assertEqual(holders["Charlene Cosby"]["last_reported"], "2021-04")
        self.assertEqual(
            holders["Charlene Cosby"]["temporal_relevance"],
            "temporal_overlap",
        )
        self.assertEqual(len(item["possible_connection_edge_ids"]), 1)
        # The shared phone must NOT propose a direct edge.
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])

    def test_sequential_holders_are_non_overlapping(self) -> None:
        a = make_node("Individual", "Person A", {})
        b = make_node("Individual", "Person B", {})
        phone = make_node("Phone", "+18125550100", {})
        edges = [
            edge_with_props(a, phone, "HAS_PHONE",
                            {"last_reported": "2026-01"}),
            edge_with_props(b, phone, "HAS_PHONE",
                            {"last_reported": "2019-05"}),
        ]
        service = build([a, b, phone], edges,
                        subjects=[subject_row(a, "primary_subject")])
        items = service.shared_identifier_items(SKETCH_ID, USER_ID)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["verdict"], "non_overlapping")
        self.assertIn("number reuse", items[0]["evidence"])

    def test_dismiss_hides_item_and_removes_annotation_edge(self) -> None:
        kenny, charlene, phone, edges = self._charlene_setup()
        service = build(
            [kenny, charlene, phone], edges,
            subjects=[subject_row(kenny, "primary_subject")],
        )
        item = service.shared_identifier_items(SKETCH_ID, USER_ID)[0]
        result = service.dismiss_suggestion(
            SKETCH_ID, USER_ID, item["key"], "shared_identifier",
            notes="number reuse, not a connection",
        )
        self.assertEqual(result["possible_connection_edges_removed"], 1)
        self.assertEqual(service.shared_identifier_items(SKETCH_ID, USER_ID), [])
        labels = {e.label for e in service._test_graph.edges}
        self.assertNotIn("POSSIBLE_CONNECTION", labels)

    def test_duplicate_person_holders_suppressed(self) -> None:
        # Kenny/Kenneth are one person twice: merge review owns
        # them; the shared phone is not a review item.
        a = make_node("Individual", "Kenny Ingram", {})
        b = make_node("Individual", "Kenneth R Ingram", {})
        phone = make_node("Phone", "+18128414949", {})
        edges = [
            edge_with_props(a, phone, "HAS_PHONE", {}),
            edge_with_props(b, phone, "HAS_PHONE", {}),
        ]
        service = build([a, b, phone], edges,
                        subjects=[subject_row(a, "primary_subject")])
        self.assertEqual(service.shared_identifier_items(SKETCH_ID, USER_ID), [])

    def test_already_related_holders_suppressed(self) -> None:
        a = make_node("Individual", "Ann Smith", {})
        b = make_node("Individual", "Bob Smith", {})
        phone = make_node("Phone", "+18125550101", {})
        edges = [
            edge_with_props(a, phone, "HAS_PHONE", {}),
            edge_with_props(b, phone, "HAS_PHONE", {}),
            edge_with_props(a, b, "RELATED_TO", {}),
        ]
        service = build([a, b, phone], edges)
        self.assertEqual(service.shared_identifier_items(SKETCH_ID, USER_ID), [])


class CoResidenceTests(unittest.TestCase):
    """Only co-residence proposes a relationship."""

    def _coresidence_setup(
        self, a_props: Dict[str, Any], b_props: Dict[str, Any],
        a_label: str = "Ann Smith", b_label: str = "Bob Jones",
    ) -> Any:
        a = make_node("Individual", a_label, {})
        b = make_node("Individual", b_label, {})
        home = make_node("Location", "100 Main St, Terre Haute, IN", {})
        edges = [
            edge_with_props(a, home, "LIVED_AT", a_props),
            edge_with_props(b, home, "LIVED_AT", b_props),
        ]
        return a, b, home, edges

    def test_overlapping_coresidence_suggests(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2019-01", "valid_until": "2022-06"},
            {"valid_from": "2020-03", "valid_until": "2021-09"},
        )
        service = build([a, b, home], edges)
        suggestions = service.suggest_relationships(SKETCH_ID, USER_ID)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["proposed_label"], "ASSOCIATED_WITH")
        self.assertIn("overlapping periods", suggestions[0]["evidence"])
        self.assertIn("2019-01", suggestions[0]["evidence"])

    def test_same_surname_proposes_related_to(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2019-01", "is_current": True},
            {"valid_from": "2020-03", "is_current": True},
            a_label="Ann Smith", b_label="Bob Smith",
        )
        service = build([a, b, home], edges)
        suggestions = service.suggest_relationships(SKETCH_ID, USER_ID)
        self.assertEqual(suggestions[0]["proposed_label"], "RELATED_TO")

    def test_duplicate_person_coresidence_suggests_nothing(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2019-01", "is_current": True},
            {"valid_from": "2020-03", "is_current": True},
            a_label="Kenny Ingram", b_label="Kenneth R Ingram",
        )
        service = build([a, b, home], edges)
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])

    def test_disjoint_coresidence_suggests_nothing(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2010-01", "valid_until": "2012-06"},
            {"valid_from": "2020-03", "valid_until": "2021-09"},
        )
        service = build([a, b, home], edges)
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])

    def test_accept_with_manual_label(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2019-01", "is_current": True},
            {"valid_from": "2020-03", "is_current": True},
        )
        service = build([a, b, home], edges)
        result = service.accept_relationship_suggestion(
            SKETCH_ID, USER_ID, a.uuid, b.uuid, label="ROOMMATE_OF",
        )
        self.assertEqual(result["label"], "ROOMMATE_OF")
        created = service._fake_graph_service.created
        self.assertEqual(created[0]["label"], "ROOMMATE_OF")
        # Accepted pair no longer suggested (direct edge exists).
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])

    def test_accept_rejects_bad_label(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2019-01", "is_current": True},
            {"valid_from": "2020-03", "is_current": True},
        )
        service = build([a, b, home], edges)
        with self.assertRaises(Exception):
            service.accept_relationship_suggestion(
                SKETCH_ID, USER_ID, a.uuid, b.uuid, label="roommate of",
            )

    def test_dismiss_hides_relationship_suggestion(self) -> None:
        a, b, home, edges = self._coresidence_setup(
            {"valid_from": "2019-01", "is_current": True},
            {"valid_from": "2020-03", "is_current": True},
        )
        service = build([a, b, home], edges)
        suggestion = service.suggest_relationships(SKETCH_ID, USER_ID)[0]
        service.dismiss_suggestion(
            SKETCH_ID, USER_ID, suggestion["key"], "relationship",
        )
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])


class FamilyEvidenceTests(unittest.TestCase):
    """Shared identifier + same surname proposes kinship.

    Mat's live case (2026-12-01): Roberta L Labaume (57) and
    Britney Labaume (24) share a phone; the 33-year gap reads
    as mother/daughter. A shared phone alone still proposes
    nothing — the surname match is what makes it family
    evidence, and the suggestion cites every leg of it.
    """

    def _labaume_setup(self) -> Any:
        roberta = make_node("Individual", "Roberta L Labaume", {
            "birth_date": "1969-09", "age": 57,
        })
        britney = make_node("Individual", "Britney Labaume", {
            "birth_date": "2001-12", "age": 24,
        })
        phone = make_node("Phone", "+18126914605", {})
        home = make_node("Location", "E Oak St, Brazil, IN", {
            "city": "Brazil", "state": "IN",
        })
        edges = [
            edge_with_props(roberta, phone, "HAS_PHONE",
                            {"last_reported": "2021-04"}),
            edge_with_props(britney, phone, "HAS_PHONE",
                            {"last_reported": "2025-12"}),
            edge_with_props(britney, home, "LIVES_AT",
                            {"valid_from": "2023-01", "is_current": True}),
            edge_with_props(roberta, home, "LIVED_AT",
                            {"valid_from": "2015-01", "valid_until": "2020-06"}),
        ]
        return roberta, britney, phone, home, edges

    def test_family_suggestion_with_parent_child_evidence(self) -> None:
        roberta, britney, phone, home, edges = self._labaume_setup()
        service = build(
            [roberta, britney, phone, home], edges,
            subjects=[subject_row(britney, "primary_subject")],
        )
        suggestions = service.suggest_relationships(SKETCH_ID, USER_ID)
        self.assertEqual(len(suggestions), 1)
        suggestion = suggestions[0]
        self.assertEqual(suggestion["proposed_label"], "RELATED_TO")
        evidence = suggestion["evidence"]
        self.assertIn("Family evidence", evidence)
        self.assertIn("+18126914605", evidence)
        self.assertIn("same surname", evidence)
        self.assertIn("32-year gap", evidence)
        self.assertIn("parent/child", evidence)
        self.assertIn("Brazil", evidence)
        self.assertEqual(
            suggestion["shared_identifiers"][0]["label"], "+18126914605"
        )

    def test_shared_phone_without_surname_match_suggests_nothing(self) -> None:
        a = make_node("Individual", "Roberta L Labaume", {"age": 57})
        b = make_node("Individual", "Britney Smith", {"age": 24})
        phone = make_node("Phone", "+18126914605", {})
        edges = [
            edge_with_props(a, phone, "HAS_PHONE", {"last_reported": "2021-04"}),
            edge_with_props(b, phone, "HAS_PHONE", {"last_reported": "2025-12"}),
        ]
        service = build([a, b, phone], edges)
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])

    def test_family_suggestion_dismissible(self) -> None:
        roberta, britney, phone, home, edges = self._labaume_setup()
        service = build([roberta, britney, phone, home], edges)
        suggestion = service.suggest_relationships(SKETCH_ID, USER_ID)[0]
        service.dismiss_suggestion(
            SKETCH_ID, USER_ID, suggestion["key"], "relationship",
        )
        self.assertEqual(service.suggest_relationships(SKETCH_ID, USER_ID), [])


class TemporalHelperTests(unittest.TestCase):
    """Month-precision period helpers."""

    def test_periods_verdict(self) -> None:
        verdict = review_service._periods_verdict
        self.assertEqual(verdict((100, 110), (105, 120)), "overlap")
        self.assertEqual(verdict((100, 110), (111, 120)), "no_overlap")
        self.assertEqual(verdict((100, None), (105, 120)), "overlap")
        self.assertEqual(verdict((None, None), (105, 120)), "unknown")
        self.assertEqual(verdict((None, 110), (111, 120)), "no_overlap")

    def test_phone_tenure_verdict(self) -> None:
        verdict = review_service._phone_tenure_verdict
        self.assertEqual(verdict("2025-12", "2026-06"), "overlap")
        self.assertEqual(verdict("2025-12", "2021-04"), "no_overlap")
        self.assertEqual(verdict(None, "2021-04"), "unknown")


if __name__ == "__main__":
    unittest.main()
