"""Tests for AI contradiction review in review_service.py.

Loads ``review_service.py`` from the collections patch tree with
stub modules for its upstream dependencies, mirroring
``tests/test_next_steps.py``. Covers stable contradiction keys,
bounded facts assembly, LLM verdict sanitization, the
deterministic fallback, review persistence/skipping, and the
three resolution actions.

Run: python -m pytest tests/test_contradiction_review.py -q
"""
from __future__ import annotations

import importlib.util
import sys
import types
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_stubs() -> types.ModuleType:
    """Install stub packages and load review_service; return it."""
    for pkg_name in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.graph",
        "flowsint_core.core.services",
    ):
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg_name] = pkg

    _load_module("flowsint_core.core.enums", CORE / "enums.py")
    _load_module(
        "flowsint_core.core.graph.types", CORE / "graph" / "types.py"
    )

    repos = types.ModuleType("flowsint_core.core.repositories")
    for repo_name in (
        "CollectionSuggestionRepository",
        "ContradictionReviewRepository",
        "EnrichmentJobRepository",
        "MergeCandidateRepository",
        "ObservationRepository",
        "PrimarySubjectRepository",
        "SketchRepository",
        "SuggestionReviewRepository",
    ):
        setattr(repos, repo_name, type(repo_name, (), {}))
    sys.modules["flowsint_core.core.repositories"] = repos

    audit = types.ModuleType("flowsint_core.core.services.audit_service")
    audit.AuditService = type("AuditService", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    activity = types.ModuleType("flowsint_core.core.services.activity_service")
    activity.RECORDS = []  # type: ignore[attr-defined]

    def _record_activity(sketch_id: Any, kind: Any, actor: Any, title: Any,
                         detail: Any = None, meta: Any = None,
                         job_id: Any = None, status: Any = None) -> Any:
        activity.RECORDS.append({  # type: ignore[attr-defined]
            "sketch_id": sketch_id, "kind": kind, "actor": actor,
            "title": title, "detail": detail, "meta": meta or {},
            "job_id": job_id, "status": status,
        })
        return None

    activity.record_activity = _record_activity  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    exceptions.NotFoundError = type("NotFoundError", (Exception,), {})  # type: ignore[attr-defined]
    exceptions.ValidationError = type("ValidationError", (Exception,), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    base = types.ModuleType("flowsint_core.core.services.collection_base")

    class SketchScopedService:
        """Minimal base: permission check is a no-op in tests."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._db = args[0] if args else None
            self._graph_service_factory = kwargs.get("graph_service_factory")
            self._test_graph: Any = None

        def _get_sketch_with_permission(
            self, sketch_id: Any, user_id: Any, perms: Any
        ) -> None:
            return None

        def _graph_uuid_sets(self, sketch_id: Any) -> Any:
            graph = self._test_graph
            return (
                {n.uuid for n in graph.nodes if n.uuid},
                {e.uuid for e in graph.edges if e.uuid},
                graph,
            )

    base.SketchScopedService = SketchScopedService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.collection_base"] = base

    _load_module(
        "flowsint_core.core.services.enrichment_phasing",
        CORE / "services" / "enrichment_phasing.py",
    )
    _load_module(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    _load_module(
        "flowsint_core.core.custom_type_projection",
        CORE / "custom_type_projection.py",
    )
    _load_module(
        "flowsint_core.core.services.name_normalization",
        CORE / "services" / "name_normalization.py",
    )
    _load_module(
        "flowsint_core.core.services.marriage_linking",
        CORE / "services" / "marriage_linking.py",
    )
    return _load_module(
        "flowsint_core.core.services.review_service",
        CORE / "services" / "review_service.py",
    )


review_service = _install_stubs()
NotFoundError = sys.modules[
    "flowsint_core.core.services.exceptions"
].NotFoundError
ValidationError = sys.modules[
    "flowsint_core.core.services.exceptions"
].ValidationError


def make_node(
    node_type: str,
    label: str,
    props: Optional[Dict[str, Any]] = None,
    node_uuid: Optional[str] = None,
) -> SimpleNamespace:
    """Build a fake graph node matching GraphNode's used fields."""
    return SimpleNamespace(
        id=f"el-{uuid.uuid4().hex[:8]}",
        uuid=node_uuid or str(uuid.uuid4()),
        nodeLabel=label,
        nodeType=node_type,
        nodeProperties=dict(props or {}),
        nodeImage=None,
    )


def make_edge(
    source: SimpleNamespace, target: SimpleNamespace, label: str
) -> SimpleNamespace:
    """Build a fake graph edge between two fake nodes."""
    return SimpleNamespace(
        id=f"edge-{uuid.uuid4().hex[:8]}",
        uuid=str(uuid.uuid4()),
        source=source.id,
        target=target.id,
        label=label,
    )


def make_observation(
    node_uuid: str,
    prop: str,
    value: str,
    source: str,
    collected_at: Optional[datetime] = None,
) -> SimpleNamespace:
    """Build a fake Observation row."""
    return SimpleNamespace(
        node_uuid=node_uuid,
        property_name=prop,
        value_text=value,
        source=source,
        classification="observed",
        source_reported_at=None,
        collected_at=collected_at or datetime(2026, 12, 1, tzinfo=timezone.utc),
    )


class FakeRepo:
    """Repo double returning a fixed row list."""

    def __init__(self, rows: Optional[List[Any]] = None) -> None:
        self.rows = list(rows or [])

    def get_by_sketch(self, sketch_id: Any, **kwargs: Any) -> List[Any]:
        return list(self.rows)


class FakeContradictionReviewRepo:
    """In-memory ContradictionReviewRepository double."""

    def __init__(self) -> None:
        self.rows: Dict[str, SimpleNamespace] = {}

    def get_by_sketch(self, sketch_id: Any) -> List[Any]:
        return list(self.rows.values())

    def get_by_key(self, sketch_id: Any, key: str) -> Optional[Any]:
        return self.rows.get(key)

    def upsert(
        self, sketch_id: Any, key: str, kind: str,
        verdict: Dict[str, Any], model: Any = None,
        created_by: Any = None,
    ) -> Any:
        row = self.rows.get(key)
        if row is None:
            row = SimpleNamespace(
                sketch_id=sketch_id, contradiction_key=key, kind=kind,
                verdict=verdict, model=model, created_by=created_by,
                resolved_action=None, resolved_value=None,
                resolved_by=None, resolved_at=None,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
            self.rows[key] = row
        else:
            row.kind = kind
            row.verdict = verdict
            row.model = model
            row.updated_at = datetime.now(timezone.utc)
        return row

    def record_resolution(
        self, sketch_id: Any, key: str, kind: str, action: str,
        value: Any, resolved_by: Any, resolved_at: Any,
    ) -> Any:
        row = self.rows.get(key)
        if row is None:
            row = self.upsert(sketch_id, key, kind, {})
        row.resolved_action = action
        row.resolved_value = value
        row.resolved_by = resolved_by
        row.resolved_at = resolved_at
        return row


class FakeAudit:
    """Audit double recording every event."""

    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def record(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


class FakeSketchService:
    """Sketch-service double applying nodeProperties updates."""

    def __init__(self, graph: Any) -> None:
        self._graph = graph
        self.updates: List[Dict[str, Any]] = []

    def update_node(
        self, sketch_id: Any, user_id: Any, node_id: str,
        updates: Dict[str, Any],
    ) -> None:
        self.updates.append({"node_id": node_id, "updates": updates})
        for node in self._graph.nodes:
            if node.id == node_id:
                node.nodeProperties.update(
                    updates.get("nodeProperties") or {}
                )


class FakeCandidateService:
    """Merge-candidate service double recording proposals."""

    def __init__(self) -> None:
        self.proposals: List[Dict[str, Any]] = []

    def propose(self, sketch_id: Any, a: str, b: str, **kwargs: Any) -> Any:
        self.proposals.append({"a": a, "b": b, **kwargs})
        return SimpleNamespace(id=uuid.uuid4(), status="proposed")


def build_service(
    nodes: List[SimpleNamespace],
    edges: List[SimpleNamespace],
    observations: Optional[List[Any]] = None,
    review_repo: Optional[FakeContradictionReviewRepo] = None,
) -> Any:
    """Construct a ReviewService wired to fakes and a fake graph."""
    service = review_service.ReviewService(
        db=None,
        sketch_repo=FakeRepo(),
        investigation_repo=FakeRepo(),
        observation_repo=FakeRepo(observations),
        candidate_repo=FakeRepo(),
        job_repo=FakeRepo(),
        subject_repo=FakeRepo(),
        suggestion_repo=FakeRepo(),
        audit_service=FakeAudit(),
        contradiction_review_repo=review_repo,
    )
    service._test_graph = SimpleNamespace(nodes=nodes, edges=edges)
    return service


def install_fake_services(graph: Any) -> Any:
    """Wire fake sketch/candidate service factories; return them."""
    services_pkg = sys.modules["flowsint_core.core.services"]
    sketch_service = FakeSketchService(graph)
    candidate_service = FakeCandidateService()
    services_pkg.create_sketch_service = lambda db: sketch_service  # type: ignore[attr-defined]
    services_pkg.create_merge_candidate_service = (  # type: ignore[attr-defined]
        lambda db: candidate_service
    )
    return sketch_service, candidate_service


def value_conflict_setup() -> Any:
    """One Individual with a full_name conflict across two sources."""
    person = make_node(
        "Individual", "Denise Conder",
        {"full_name": "Denise Conder", "birth_date": "1968-03-04"},
    )
    observations = [
        make_observation(person.uuid, "full_name", "Denise Conder", "tps"),
        make_observation(person.uuid, "full_name", "Denise Conder", "anywho"),
        make_observation(person.uuid, "full_name", "Denise Dunkley", "idcrawl"),
    ]
    return person, observations


def identity_conflict_setup() -> Any:
    """Two same-named Individuals sharing a phone, births apart.

    Name agreement + birth conflict is the only identity
    contradiction shape: the nodes plausibly name one person
    (or namesakes), so a human/AI decision is genuinely needed.
    """
    a = make_node(
        "Individual", "Mathew Conder",
        {"full_name": "Mathew Conder", "birth_date": "1991-10-16"},
    )
    b = make_node(
        "Individual", "Mathew Conder",
        {"full_name": "Mathew Conder", "birth_date": "1985-03-01"},
    )
    phone = make_node("Phone", "8122516879", {"phone": "8122516879"})
    edges = [
        make_edge(a, phone, "HAS_PHONE"),
        make_edge(b, phone, "HAS_PHONE"),
    ]
    return a, b, phone, edges


class KeyTests(unittest.TestCase):
    """Stable contradiction keys."""

    def test_value_key_stable_and_property_sensitive(self) -> None:
        base = {
            "kind": "conflicting_values", "node_uuid": "u1",
            "property": "full_name",
        }
        self.assertEqual(
            review_service.contradiction_key(base),
            review_service.contradiction_key(dict(base)),
        )
        other = dict(base, property="birth_date")
        self.assertNotEqual(
            review_service.contradiction_key(base),
            review_service.contradiction_key(other),
        )
        self.assertEqual(len(review_service.contradiction_key(base)), 16)

    def test_identity_key_order_independent(self) -> None:
        ab = {
            "kind": "identity_conflict",
            "node_a_uuid": "aaa", "node_b_uuid": "bbb",
        }
        ba = {
            "kind": "identity_conflict",
            "node_a_uuid": "bbb", "node_b_uuid": "aaa",
        }
        self.assertEqual(
            review_service.contradiction_key(ab),
            review_service.contradiction_key(ba),
        )


class SanitizeTests(unittest.TestCase):
    """LLM verdict sanitization."""

    def setUp(self) -> None:
        self.cv = {
            "kind": "conflicting_values",
            "values": [{"value": "Denise Conder"}, {"value": "Denise Dunkley"}],
        }
        self.ic = {"kind": "identity_conflict"}

    def test_unknown_verdict_downgrades(self) -> None:
        out = review_service._sanitize_verdict(
            {"verdict": "probably", "confidence": 0.9}, self.cv
        )
        self.assertEqual(out["verdict"], "ambiguous")
        self.assertEqual(out["recommended_action"], "investigator_decision")

    def test_accept_value_must_be_a_conflicting_value(self) -> None:
        out = review_service._sanitize_verdict(
            {
                "verdict": "accept_value",
                "recommended_value": "Denise Smith",
                "confidence": 0.9,
                "reasoning": "sounds right",
                "recommended_action": "accept_value",
            },
            self.cv,
        )
        self.assertEqual(out["verdict"], "ambiguous")
        self.assertIsNone(out["recommended_value"])

    def test_accept_value_valid_passes_and_clamps(self) -> None:
        out = review_service._sanitize_verdict(
            {
                "verdict": "accept_value",
                "recommended_value": "Denise Conder",
                "confidence": 7,
                "reasoning": "two sources",
                "recommended_action": "accept_value",
            },
            self.cv,
        )
        self.assertEqual(out["verdict"], "accept_value")
        self.assertEqual(out["confidence"], 1.0)
        self.assertEqual(out["recommended_value"], "Denise Conder")

    def test_identity_verdict_on_value_conflict_downgrades(self) -> None:
        out = review_service._sanitize_verdict(
            {"verdict": "same_person", "confidence": 0.8}, self.cv
        )
        self.assertEqual(out["verdict"], "ambiguous")

    def test_same_person_maps_to_propose_merge(self) -> None:
        out = review_service._sanitize_verdict(
            {
                "verdict": "same_person", "confidence": 0.8,
                "reasoning": "same birth", "recommended_action": "accept_value",
            },
            self.ic,
        )
        self.assertEqual(out["verdict"], "same_person")
        self.assertEqual(out["recommended_action"], "propose_merge")

    def test_suggested_enricher_validated(self) -> None:
        out = review_service._sanitize_verdict(
            {
                "verdict": "ambiguous", "confidence": 0.4,
                "reasoning": "need more data",
                "recommended_action": "run_enricher",
                "suggested_enricher": "individual_to_tps",
            },
            self.cv,
        )
        self.assertEqual(out["suggested_enricher"], "individual_to_tps")
        out = review_service._sanitize_verdict(
            {
                "verdict": "ambiguous", "confidence": 0.4,
                "reasoning": "x", "recommended_action": "run_enricher",
                "suggested_enricher": "rm -rf /",
            },
            self.cv,
        )
        self.assertIsNone(out["suggested_enricher"])

    def test_non_dict_returns_none(self) -> None:
        self.assertIsNone(review_service._sanitize_verdict("nope", self.cv))
        self.assertIsNone(review_service._sanitize_verdict(None, self.cv))


class DeterministicTests(unittest.TestCase):
    """Deterministic fallback verdicts."""

    def test_most_sourced_value_wins(self) -> None:
        person, observations = value_conflict_setup()
        service = build_service([person], [], observations)
        contradiction = service.find_contradictions(
            uuid.uuid4(), uuid.uuid4()
        )[0]
        facts = service._contradiction_facts(
            uuid.uuid4(), contradiction
        )
        verdict = review_service._deterministic_verdict(contradiction, facts)
        self.assertEqual(verdict["verdict"], "accept_value")
        self.assertEqual(verdict["recommended_value"], "Denise Conder")
        self.assertIn("deterministic", verdict["note"])

    def test_tie_stays_ambiguous(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        observations = [
            make_observation(person.uuid, "full_name", "Jane Doe", "tps"),
            make_observation(person.uuid, "full_name", "Jane Roe", "anywho"),
        ]
        service = build_service([person], [], observations)
        contradiction = service.find_contradictions(
            uuid.uuid4(), uuid.uuid4()
        )[0]
        facts = service._contradiction_facts(uuid.uuid4(), contradiction)
        verdict = review_service._deterministic_verdict(contradiction, facts)
        self.assertEqual(verdict["verdict"], "ambiguous")

    def test_identity_fallback_cites_flags(self) -> None:
        a, b, phone, edges = identity_conflict_setup()
        service = build_service([a, b, phone], edges)
        contradiction = service.find_contradictions(
            uuid.uuid4(), uuid.uuid4()
        )[0]
        facts = service._contradiction_facts(uuid.uuid4(), contradiction)
        verdict = review_service._deterministic_verdict(contradiction, facts)
        self.assertEqual(verdict["verdict"], "ambiguous")
        self.assertIn("birth", verdict["reasoning"])


class FactsTests(unittest.TestCase):
    """Bounded facts assembly."""

    def test_observations_capped(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        observations = [
            make_observation(person.uuid, "full_name", "Jane Doe", f"s{i}")
            for i in range(20)
        ] + [
            make_observation(person.uuid, "full_name", "Jane Roe", "other")
        ]
        service = build_service([person], [], observations)
        contradiction = service.find_contradictions(
            uuid.uuid4(), uuid.uuid4()
        )[0]
        facts = service._contradiction_facts(uuid.uuid4(), contradiction)
        jane = next(v for v in facts["values"] if v["value"] == "Jane Doe")
        self.assertLessEqual(
            len(jane["observations"]),
            review_service._MAX_FACT_OBSERVATIONS,
        )
        self.assertEqual(facts["current_value"], "Jane Doe")

    def test_identity_facts_include_similarity_and_linked(self) -> None:
        a, b, phone, edges = identity_conflict_setup()
        service = build_service([a, b, phone], edges)
        contradiction = service.find_contradictions(
            uuid.uuid4(), uuid.uuid4()
        )[0]
        facts = service._contradiction_facts(uuid.uuid4(), contradiction)
        self.assertTrue(facts["name_similarity"]["same_last_name"])
        self.assertTrue(facts["name_similarity"]["same_first_name"])
        self.assertEqual(facts["person_a"]["linked"]["phones"]["count"], 1)
        self.assertEqual(len(facts["shared_identifiers"]), 1)


class ReviewFlowTests(unittest.TestCase):
    """review_contradiction / review_all persistence behavior."""

    def setUp(self) -> None:
        self.person, self.observations = value_conflict_setup()
        self.repo = FakeContradictionReviewRepo()
        self.service = build_service(
            [self.person], [], self.observations, self.repo
        )
        self.sketch_id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.contradiction = self.service.find_contradictions(
            self.sketch_id, self.user_id, _auto_review=False
        )[0]

    def test_find_contradictions_annotates_key_and_state(self) -> None:
        self.assertIn("key", self.contradiction)
        self.assertIsNone(self.contradiction["ai_review"])
        self.assertIsNone(self.contradiction["resolution"])
        self.assertFalse(self.contradiction["resolved"])

    def test_review_persists_deterministic_verdict_and_audits(self) -> None:
        self.service._llm_verdict = lambda c, f: None  # type: ignore[method-assign]
        review = self.service.review_contradiction(
            self.sketch_id, self.user_id, self.contradiction["key"]
        )
        self.assertEqual(review["verdict"]["verdict"], "accept_value")
        self.assertIn("facts_hash", review["verdict"])
        self.assertIsNone(review["model"])
        row = self.repo.get_by_key(self.sketch_id, self.contradiction["key"])
        self.assertIsNotNone(row)
        actions = [e["action"] for e in self.service._audit.events]
        self.assertIn("contradiction.reviewed", actions)
        refreshed = self.service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        self.assertIsNotNone(refreshed["ai_review"])

    def test_review_unknown_key_raises(self) -> None:
        with self.assertRaises(NotFoundError):
            self.service.review_contradiction(
                self.sketch_id, self.user_id, "deadbeefdeadbeef"
            )

    def test_review_all_skips_unchanged_facts(self) -> None:
        self.service._llm_verdict = lambda c, f: None  # type: ignore[method-assign]
        first = self.service.review_all_contradictions(
            self.sketch_id, self.user_id
        )
        self.assertEqual(len(first["reviewed"]), 1)
        self.assertEqual(first["total"], 1)
        second = self.service.review_all_contradictions(
            self.sketch_id, self.user_id
        )
        self.assertEqual(len(second["reviewed"]), 0)
        self.assertEqual(second["skipped"], 1)


class ResolveTests(unittest.TestCase):
    """Resolution actions and resolved-state annotation."""

    def setUp(self) -> None:
        self.person, self.observations = value_conflict_setup()
        self.repo = FakeContradictionReviewRepo()
        self.service = build_service(
            [self.person], [], self.observations, self.repo
        )
        self.sketch_id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.contradiction = self.service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        self.sketch_service, self.candidate_service = install_fake_services(
            self.service._test_graph
        )

    def test_accept_value_updates_property_and_resolves(self) -> None:
        result = self.service.resolve_contradiction(
            self.sketch_id, self.user_id, self.contradiction["key"],
            "accept_value", value="Denise Dunkley",
        )
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(
            self.person.nodeProperties["full_name"], "Denise Dunkley"
        )
        refreshed = self.service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        self.assertTrue(refreshed["resolved"])
        self.assertEqual(
            refreshed["resolution"]["action"], "accept_value"
        )
        actions = [e["action"] for e in self.service._audit.events]
        self.assertIn("contradiction.resolved", actions)

    def test_accept_value_rejects_unknown_value(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.resolve_contradiction(
                self.sketch_id, self.user_id, self.contradiction["key"],
                "accept_value", value="Denise Smith",
            )

    def test_accept_value_rejects_identity_action_mismatch(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.resolve_contradiction(
                self.sketch_id, self.user_id, self.contradiction["key"],
                "mark_distinct",
            )

    def test_resolution_reopens_when_value_changes(self) -> None:
        self.service.resolve_contradiction(
            self.sketch_id, self.user_id, self.contradiction["key"],
            "accept_value", value="Denise Dunkley",
        )
        self.person.nodeProperties["full_name"] = "Denise Conder"
        refreshed = self.service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        self.assertFalse(refreshed["resolved"])

    def test_mark_distinct_annotates_both_nodes(self) -> None:
        a, b, phone, edges = identity_conflict_setup()
        repo = FakeContradictionReviewRepo()
        service = build_service([a, b, phone], edges, [], repo)
        install_fake_services(service._test_graph)
        contradiction = service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        result = service.resolve_contradiction(
            self.sketch_id, self.user_id, contradiction["key"],
            "mark_distinct",
        )
        self.assertEqual(result["status"], "resolved")
        self.assertIn("distinct persons", a.nodeProperties["investigator_notes"])
        self.assertIn("distinct persons", b.nodeProperties["investigator_notes"])
        refreshed = service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        self.assertTrue(refreshed["resolved"])

    def test_propose_merge_creates_candidate(self) -> None:
        a, b, phone, edges = identity_conflict_setup()
        repo = FakeContradictionReviewRepo()
        service = build_service([a, b, phone], edges, [], repo)
        _sketch, candidate_service = install_fake_services(
            service._test_graph
        )
        contradiction = service.find_contradictions(
            self.sketch_id, self.user_id
        )[0]
        result = service.resolve_contradiction(
            self.sketch_id, self.user_id, contradiction["key"],
            "propose_merge",
        )
        self.assertEqual(len(candidate_service.proposals), 1)
        self.assertEqual(
            candidate_service.proposals[0]["decision_source"],
            "contradiction-review",
        )
        self.assertIn("merge_candidate_id", result["detail"])


if __name__ == "__main__":
    unittest.main()


class NormalizationTests(unittest.TestCase):
    """Same fact, different formats: not a contradiction (2026-12-01).

    Mat's report: address "conflicts" for the same address, alias
    "conflicts" though people have several aliases. Canonical
    comparison + set-valued properties fix both.
    """

    def _contradictions(self, prop: str, pairs: List[Any]) -> List[Any]:
        person = make_node("Individual", "Kenny Ingram", {"full_name": "Kenny Ingram"})
        observations = [
            make_observation(person.uuid, prop, value, source)
            for value, source in pairs
        ]
        service = build_service([person], [], observations)
        return [
            c for c in service.find_contradictions(uuid.uuid4(), uuid.uuid4())
            if c.get("property") == prop
        ]

    def test_same_address_variants_agree(self) -> None:
        result = self._contradictions("current_address", [
            ('{"street": "2125 N 26th St", "city": "Terre Haute", "state": "IN", "zip": "47804"}', "tps"),
            ("2125 North 26th Street, Terre Haute, IN 47804, US", "anywho"),
        ])
        self.assertEqual(result, [])

    def test_person_addresses_accumulate_not_conflict(self) -> None:
        # Mat (2026-12-01): a person has multiple addresses over
        # time; two different reported addresses are a past and a
        # current address, not a contradiction. Location nodes
        # with residence periods carry the timeline.
        result = self._contradictions("current_address", [
            ('{"street": "2125 N 26th St", "city": "Terre Haute", "state": "IN", "zip": "47804"}', "tps"),
            ('{"street": "897 Michigan Ave", "city": "Battle Creek", "state": "MI", "zip": "49014"}', "anywho"),
        ])
        self.assertEqual(result, [])

    def test_person_zip_components_do_not_conflict(self) -> None:
        result = self._contradictions("zip", [
            ("47804", "tps"),
            ("49014", "anywho"),
        ])
        self.assertEqual(result, [])

    def test_empty_value_never_conflicts(self) -> None:
        # A source that did not report a ZIP does not contradict
        # one that did (live case: '' vs '17401' on one Location).
        location = make_node("Location", "Oak Ln, York, US", {"zip": ""})
        observations = [
            make_observation(location.uuid, "zip", "", "anywho"),
            make_observation(location.uuid, "zip", "17401", "tps"),
        ]
        service = build_service([location], [], observations)
        result = [
            c for c in service.find_contradictions(
                uuid.uuid4(), uuid.uuid4(), _auto_review=False
            )
            if c.get("property") == "zip"
        ]
        self.assertEqual(result, [])

    def test_location_zip_conflict_still_raised(self) -> None:
        # Same address node, two different reported ZIPs: a real
        # source disagreement worth review.
        location = make_node("Location", "Oak Ln, York, US", {"zip": "17401"})
        observations = [
            make_observation(location.uuid, "zip", "17401", "tps"),
            make_observation(location.uuid, "zip", "17402", "anywho"),
        ]
        service = build_service([location], [], observations)
        result = [
            c for c in service.find_contradictions(
                uuid.uuid4(), uuid.uuid4(), _auto_review=False
            )
            if c.get("property") == "zip"
        ]
        self.assertEqual(len(result), 1)

    def test_aliases_union_not_conflict(self) -> None:
        result = self._contradictions("aliases", [
            ('["Charlene Fay Cosby"]', "tps"),
            ('["Connie Cosby", "Charlene F Smith"]', "anywho"),
        ])
        self.assertEqual(result, [])

    def test_json_list_values_union(self) -> None:
        result = self._contradictions("phone_numbers", [
            ('["8128414949"]', "tps"),
            ('["8122293812", "8128414949"]', "anywho"),
        ])
        self.assertEqual(result, [])

    def test_nickname_name_agrees(self) -> None:
        result = self._contradictions("full_name", [
            ("Kenny Ingram", "investigator"),
            ("Kenneth R Ingram", "tps"),
        ])
        self.assertEqual(result, [])

    def test_different_name_conflicts(self) -> None:
        result = self._contradictions("full_name", [
            ("Kenny Ingram", "investigator"),
            ("Kevin Ingram", "tps"),
        ])
        self.assertEqual(len(result), 1)

    def test_birth_precision_compatible(self) -> None:
        result = self._contradictions("birth_date", [
            ("1991", "anywho"),
            ("1991-08", "tps"),
        ])
        self.assertEqual(result, [])

    def test_birth_month_conflict(self) -> None:
        result = self._contradictions("birth_date", [
            ("1991-08", "tps"),
            ("1991-09", "anywho"),
        ])
        self.assertEqual(len(result), 1)

    def test_age_never_contradicts(self) -> None:
        result = self._contradictions("age", [
            ("35", "tps"),
            ("36", "anywho"),
        ])
        self.assertEqual(result, [])

    def test_phone_formats_agree(self) -> None:
        result = self._contradictions("number", [
            ("+18128414949", "tps"),
            ("(812) 841-4949", "anywho"),
        ])
        self.assertEqual(result, [])


class DifferentPeopleTests(unittest.TestCase):
    """Two different people sharing a phone: no contradiction.

    Mat's live case (2026-12-01): Roberta L Labaume (57) vs
    Britney Labaume (24) share +18126914605. Different first
    names + different birth dates = two people (likely mother
    and daughter), connected through the phone node — not an
    identity conflict cluttering the review box.
    """

    def _pair_service(self, a_birth: str, b_birth: str, repo: Any = None) -> Any:
        a = make_node(
            "Individual", "Roberta L Labaume",
            {"full_name": "Roberta L Labaume", "birth_date": a_birth, "age": 57},
        )
        b = make_node(
            "Individual", "Britney Labaume",
            {"full_name": "Britney Labaume", "birth_date": b_birth, "age": 24},
        )
        phone = make_node("Phone", "+18126914605", {"phone": "+18126914605"})
        edges = [
            make_edge(a, phone, "HAS_PHONE"),
            make_edge(b, phone, "HAS_PHONE"),
        ]
        return build_service([a, b, phone], edges, [], repo)

    def test_different_people_no_identity_conflict(self) -> None:
        service = self._pair_service("1969-09", "2001-12")
        result = service.find_contradictions(
            uuid.uuid4(), uuid.uuid4(), _auto_review=False
        )
        self.assertEqual(
            [c for c in result if c["kind"] == "identity_conflict"], []
        )

    def test_namesakes_far_apart_auto_resolved_distinct(self) -> None:
        # Same name, birth years 32 apart: AI review runs on
        # fetch and the conclusive different-people verdict
        # resolves without a click.
        a = make_node(
            "Individual", "James Labaume",
            {"full_name": "James Labaume", "birth_date": "1954-01"},
        )
        b = make_node(
            "Individual", "James Labaume",
            {"full_name": "James Labaume", "birth_date": "1986-05"},
        )
        phone = make_node("Phone", "+18126914605", {"phone": "+18126914605"})
        edges = [
            make_edge(a, phone, "HAS_PHONE"),
            make_edge(b, phone, "HAS_PHONE"),
        ]
        repo = FakeContradictionReviewRepo()
        service = build_service([a, b, phone], edges, [], repo)
        install_fake_services(service._test_graph)
        service._llm_verdict = lambda c, f: None  # type: ignore[method-assign]
        result = service.find_contradictions(uuid.uuid4(), uuid.uuid4())
        conflicts = [c for c in result if c["kind"] == "identity_conflict"]
        self.assertEqual(len(conflicts), 1)
        self.assertIsNotNone(conflicts[0]["ai_review"])
        self.assertEqual(
            conflicts[0]["ai_review"]["verdict"], "different_people"
        )
        self.assertTrue(conflicts[0]["resolved"])
        self.assertEqual(
            conflicts[0]["resolution"]["action"], "mark_distinct"
        )

    def test_small_gap_stays_for_investigator(self) -> None:
        # Same name, 6-year gap: verdict attaches, no auto-resolve.
        a, b, phone, edges = identity_conflict_setup()
        repo = FakeContradictionReviewRepo()
        service = build_service([a, b, phone], edges, [], repo)
        install_fake_services(service._test_graph)
        service._llm_verdict = lambda c, f: None  # type: ignore[method-assign]
        result = service.find_contradictions(uuid.uuid4(), uuid.uuid4())
        conflicts = [c for c in result if c["kind"] == "identity_conflict"]
        self.assertEqual(len(conflicts), 1)
        self.assertIsNotNone(conflicts[0]["ai_review"])
        self.assertFalse(conflicts[0]["resolved"])
