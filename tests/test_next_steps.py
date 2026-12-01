"""Tests for the gap-based next-steps engine in review_service.py.

Loads ``review_service.py`` from the collections patch tree with stub
modules for its upstream dependencies (repositories, audit service,
collection base), mirroring ``tests/enricher_harness.py``. The real
``enums.py`` and ``graph/types.py`` are loaded so enum values and
``node_props_dict`` behave exactly as in production.

Run: python -m pytest tests/test_next_steps.py -q
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
import uuid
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

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    exceptions.NotFoundError = type("NotFoundError", (Exception,), {})  # type: ignore[attr-defined]
    exceptions.ValidationError = type("ValidationError", (Exception,), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    base = types.ModuleType("flowsint_core.core.services.collection_base")

    class SketchScopedService:
        """Minimal base: permission check is a no-op in tests."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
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

    return _load_module(
        "flowsint_core.core.services.review_service",
        CORE / "services" / "review_service.py",
    )


review_service = _install_stubs()

CONTRACT_KEYS = {
    "id", "kind", "title", "detail", "priority", "enricher",
    "node_id", "node_uuid", "label", "job_id", "count", "action",
}


def make_node(
    node_type: str,
    label: str,
    props: Optional[Dict[str, Any]] = None,
    node_id: Optional[str] = None,
    node_uuid: Optional[str] = None,
) -> SimpleNamespace:
    """Build a fake graph node matching GraphNode's used fields."""
    return SimpleNamespace(
        id=node_id or f"el-{uuid.uuid4().hex[:8]}",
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


def make_subject(
    node: SimpleNamespace, role: str = "primary_subject"
) -> SimpleNamespace:
    """Build a fake PrimarySubject row for a node."""
    return SimpleNamespace(
        node_uuid=node.uuid, node_label=node.nodeLabel, role=role
    )


def make_job(
    enricher: str,
    targets: List[str],
    status: str = "succeeded",
    error: Optional[str] = None,
    outcome: Optional[Dict[str, Any]] = None,
) -> SimpleNamespace:
    """Build a fake EnrichmentJob row."""
    return SimpleNamespace(
        id=uuid.uuid4(),
        enricher_name=enricher,
        target_node_uuids=list(targets),
        target_labels=[],
        status=status,
        error=error,
        outcome=outcome,
    )


class FakeRepo:
    """Repo double returning a fixed row list."""

    def __init__(self, rows: Optional[List[Any]] = None) -> None:
        self.rows = list(rows or [])

    def get_by_sketch(self, sketch_id: Any, **kwargs: Any) -> List[Any]:
        return list(self.rows)


def build_service(
    nodes: List[SimpleNamespace],
    edges: List[SimpleNamespace],
    subjects: List[SimpleNamespace],
    jobs: Optional[List[SimpleNamespace]] = None,
    candidates: Optional[List[Any]] = None,
    observations: Optional[List[Any]] = None,
) -> Any:
    """Construct a ReviewService wired to fakes and a fake graph."""
    service = review_service.ReviewService(
        db=None,
        sketch_repo=FakeRepo(),
        investigation_repo=FakeRepo(),
        observation_repo=FakeRepo(observations),
        candidate_repo=FakeRepo(candidates),
        job_repo=FakeRepo(jobs),
        subject_repo=FakeRepo(subjects),
        suggestion_repo=FakeRepo(),
    )
    service._test_graph = SimpleNamespace(nodes=nodes, edges=edges)
    return service


def steps_for(service: Any) -> List[Dict[str, Any]]:
    """Run suggest_next_steps with throwaway ids."""
    return service.suggest_next_steps(uuid.uuid4(), uuid.uuid4())


def by_enricher(
    steps: List[Dict[str, Any]], enricher: str
) -> List[Dict[str, Any]]:
    """Filter steps to one enricher name."""
    return [s for s in steps if s["enricher"] == enricher]


class NextStepsTests(unittest.TestCase):
    """Gap rules, dedupe, contract shape, and review steps."""

    def test_phone_gap_suggests_tps_priority1_with_launch_action(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        service = build_service([person], [], [make_subject(person)])
        steps = steps_for(service)

        tps = by_enricher(steps, "individual_to_tps")
        self.assertEqual(len(tps), 1, "TPS reasons must dedupe to one step")
        step = tps[0]
        self.assertEqual(step["kind"], "run_enricher")
        self.assertEqual(step["priority"], 1)
        self.assertIn("phone", step["title"].lower())
        self.assertEqual(
            step["action"],
            {
                "type": "launch_enricher",
                "enricher": "individual_to_tps",
                "node_id": person.id,
            },
        )
        self.assertEqual(step["node_uuid"], person.uuid)
        # Phone + family + address reasons merged into one detail.
        self.assertIn("No phone numbers", step["detail"])
        self.assertIn("family relationships", step["detail"])
        self.assertIn("No addresses", step["detail"])
        # Secondary phone sources also suggested.
        self.assertEqual(
            by_enricher(steps, "individual_to_thatsthem")[0]["priority"], 2
        )
        self.assertEqual(
            by_enricher(steps, "individual_to_anywho")[0]["priority"], 2
        )

    def test_photo_gap_and_no_tps_when_data_complete(self) -> None:
        person = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16"},
        )
        phone = make_node("Phone", "(812) 297-8184")
        email = make_node("Email", "jane@example.com")
        home = make_node(
            "Location", "1 Main St", {"state": "KY", "city": "Louisville"}
        )
        spouse = make_node("Individual", "John Doe")
        dossier = make_node("Document", "Dossier: Jane Doe",
                            {"title": "Dossier: Jane Doe"})
        timeline = make_node("Document", "Timeline: Jane Doe",
                             {"title": "Timeline: Jane Doe"})
        cores = make_node("Document", "Co-residence analysis: Jane Doe",
                          {"title": "Co-residence analysis: Jane Doe"})
        edges = [
            make_edge(person, phone, "HAS_PHONE"),
            make_edge(person, email, "HAS_EMAIL"),
            make_edge(person, home, "LIVES_AT"),
            make_edge(person, spouse, "RELATED_TO"),
            make_edge(person, dossier, "HAS_DOSSIER"),
            make_edge(person, timeline, "HAS_TIMELINE"),
            make_edge(person, cores, "HAS_RECORD"),
        ]
        nodes = [person, phone, email, home, spouse, dossier, timeline, cores]
        service = build_service(nodes, edges, [make_subject(person)])
        steps = steps_for(service)

        photos = by_enricher(steps, "individual_to_photos")
        self.assertEqual(len(photos), 1)
        self.assertEqual(photos[0]["priority"], 2)
        self.assertIn("photo", photos[0]["title"].lower())
        # Complete data suppresses the discovery enrichers.
        for enricher in (
            "individual_to_tps",
            "individual_to_thatsthem",
            "individual_to_anywho",
            "individual_to_email_permutations",
            "individual_to_dossier",
            "individual_to_timeline",
            "individual_to_coresidence",
            "individual_to_mycase",  # KY address: no Indiana court search
        ):
            self.assertEqual(
                by_enricher(steps, enricher), [], f"{enricher} unexpected"
            )

    def test_family_gap_older_person_gets_obituary_suggestions(self) -> None:
        older = make_node(
            "Individual", "Old Timer",
            {"full_name": "Old Timer", "birth_date": "1956-01"},
        )
        younger = make_node(
            "Individual", "Young One",
            {"full_name": "Young One", "birth_date": "1991-10-16"},
        )
        service = build_service(
            [older, younger], [],
            [make_subject(older), make_subject(younger)],
        )
        steps = steps_for(service)

        legacy = by_enricher(steps, "individual_to_legacy")
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]["node_uuid"], older.uuid)
        self.assertEqual(legacy[0]["priority"], 2)
        self.assertIn("1956", legacy[0]["detail"])
        grave = by_enricher(steps, "individual_to_findagrave")
        self.assertEqual(len(grave), 1)
        self.assertEqual(grave[0]["node_uuid"], older.uuid)
        family_graph = by_enricher(steps, "individual_to_family_graph")
        self.assertEqual(len(family_graph), 2)
        self.assertTrue(all(s["priority"] == 3 for s in family_graph))

    def test_partial_completion_suggestion(self) -> None:
        partials = json.dumps([
            {"raw": "812-251-", "pattern": "812251????", "sources": ["thatsthem"]},
            {"raw": "812-814-", "pattern": "812814????", "sources": ["thatsthem"]},
        ])
        person = make_node(
            "Individual", "Jane Doe",
            {
                "full_name": "Jane Doe",
                "birth_date": "1991-10-16",
                "partial_phones": partials,
                "photo_url": "https://example.com/jane.jpg",
            },
        )
        phone = make_node("Phone", "(812) 297-8184")
        relative = make_node("Individual", "John Doe")
        home = make_node("Location", "1 Main St", {"state": "KY"})
        edges = [
            make_edge(person, phone, "HAS_PHONE"),
            make_edge(person, relative, "RELATED_TO"),
            make_edge(person, home, "LIVES_AT"),
        ]
        service = build_service(
            [person, phone, relative, home], edges, [make_subject(person)]
        )
        steps = steps_for(service)

        tps = by_enricher(steps, "individual_to_tps")
        self.assertEqual(len(tps), 1)
        self.assertEqual(tps[0]["priority"], 2)
        self.assertIn("Complete masked phone numbers", tps[0]["title"])
        self.assertIn("812-251-", tps[0]["detail"])

    def test_completed_partials_suppress_completion_suggestion(self) -> None:
        person = make_node(
            "Individual", "Jane Doe",
            {
                "full_name": "Jane Doe",
                "birth_date": "1991-10-16",
                "photo_url": "https://example.com/jane.jpg",
                "partial_phones": json.dumps([
                    {"raw": "812-251-", "pattern": "812251????"}
                ]),
                "completed_partials": json.dumps([
                    {"pattern": "812251????", "full_digits": "8122516879"}
                ]),
            },
        )
        phone = make_node("Phone", "(812) 251-6879")
        relative = make_node("Individual", "John Doe")
        home = make_node("Location", "1 Main St", {"state": "KY"})
        edges = [
            make_edge(person, phone, "HAS_PHONE"),
            make_edge(person, relative, "RELATED_TO"),
            make_edge(person, home, "LIVES_AT"),
        ]
        service = build_service(
            [person, phone, relative, home], edges, [make_subject(person)]
        )
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "individual_to_tps"), [])

    def test_succeeded_or_running_enricher_not_suggested(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        jobs = [
            make_job("individual_to_tps", [person.uuid], status="succeeded"),
            make_job("individual_to_anywho", [person.uuid], status="running"),
        ]
        service = build_service(
            [person], [], [make_subject(person)], jobs=jobs
        )
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "individual_to_tps"), [])
        self.assertEqual(by_enricher(steps, "individual_to_anywho"), [])
        # Untried enrichers are still suggested.
        self.assertTrue(by_enricher(steps, "individual_to_thatsthem"))

    def test_failed_job_retry_and_merge_and_contradiction_steps(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        failed = make_job(
            "individual_to_tps", [person.uuid],
            status="failed", error="host API timeout",
        )
        observations = [
            SimpleNamespace(
                node_uuid=person.uuid, property_name="birth_date",
                value_text="1991-10-16", source="truepeoplesearch",
            ),
            SimpleNamespace(
                node_uuid=person.uuid, property_name="birth_date",
                value_text="1990-05-01", source="thatsthem",
            ),
        ]
        service = build_service(
            [person], [], [make_subject(person)],
            jobs=[failed],
            candidates=[object(), object()],
            observations=observations,
        )
        steps = steps_for(service)

        retry = [s for s in steps if s["kind"] == "retry_failed_job"]
        self.assertEqual(len(retry), 1)
        self.assertEqual(retry[0]["priority"], 2)
        self.assertEqual(retry[0]["job_id"], str(failed.id))
        self.assertEqual(
            retry[0]["action"], {"type": "retry_job", "job_id": str(failed.id)}
        )
        self.assertIn("host API timeout", retry[0]["detail"])

        merges = [s for s in steps if s["kind"] == "review_merge_candidates"]
        self.assertEqual(len(merges), 1)
        self.assertEqual(merges[0]["priority"], 1)
        self.assertEqual(merges[0]["count"], 2)
        self.assertEqual(
            merges[0]["action"], {"type": "open_review", "section": "merges"}
        )

        contradictions = [
            s for s in steps if s["kind"] == "resolve_contradictions"
        ]
        self.assertEqual(len(contradictions), 1)
        self.assertEqual(contradictions[0]["priority"], 1)
        self.assertEqual(contradictions[0]["count"], 1)
        self.assertEqual(
            contradictions[0]["action"],
            {"type": "open_review", "section": "contradictions"},
        )

    def test_promotion_step_for_restricted_person_with_identifiers(self) -> None:
        relative = make_node(
            "Individual", "Rhonda Doe",
            {"full_name": "Rhonda Doe", "birth_date": "1963-04"},
        )
        bare = make_node("Individual", "Nobody Known", {"full_name": "Nobody"})
        service = build_service(
            [relative, bare], [],
            [
                make_subject(relative, role="related_person"),
                make_subject(bare, role="associate"),
            ],
        )
        steps = steps_for(service)
        promotions = [s for s in steps if s["kind"] == "consider_promotion"]
        self.assertEqual(len(promotions), 1)
        self.assertEqual(promotions[0]["node_uuid"], relative.uuid)
        self.assertEqual(promotions[0]["priority"], 3)
        self.assertEqual(
            promotions[0]["action"],
            {
                "type": "promote",
                "node_uuid": relative.uuid,
                "roles": ["family_member", "primary_subject"],
            },
        )
        self.assertIn("birth_date", promotions[0]["detail"])
        # Restricted people get no enricher gap steps.
        self.assertEqual(
            [s for s in steps if s["kind"] == "run_enricher"
             and s["node_uuid"] == relative.uuid],
            [],
        )

    def test_identifier_node_suggestions(self) -> None:
        phone = make_node("Phone", "(812) 297-8184")
        email = make_node("Email", "jane@example.com")
        username = make_node("Username", "janedoe", {"value": "janedoe"})
        indiana = make_node(
            "Location", "3312 E Rose Hill Ave",
            {"state": "IN", "city": "Terre Haute"},
        )
        kentucky = make_node("Location", "1 Main St", {"state": "KY"})
        jobs = [make_job("phone_to_tps", [phone.uuid], status="succeeded")]
        service = build_service(
            [phone, email, username, indiana, kentucky], [], [], jobs=jobs
        )
        steps = steps_for(service)

        # Succeeded phone lookup is not re-suggested; others are.
        self.assertEqual(by_enricher(steps, "phone_to_tps"), [])
        validator = by_enricher(steps, "phone_to_validator")
        self.assertEqual(len(validator), 1)
        self.assertEqual(validator[0]["priority"], 3)
        self.assertEqual(validator[0]["node_id"], phone.id)
        self.assertTrue(by_enricher(steps, "phone_to_prior_holder"))

        zehef = by_enricher(steps, "email_to_zehef")
        self.assertEqual(len(zehef), 1)
        self.assertEqual(zehef[0]["priority"], 2)
        self.assertTrue(by_enricher(steps, "email_to_behindtheemail"))
        self.assertTrue(by_enricher(steps, "email_to_holehe"))

        self.assertTrue(by_enricher(steps, "username_to_whatsmyname"))
        self.assertTrue(by_enricher(steps, "username_to_deepfind"))

        beacon = by_enricher(steps, "location_to_beacon")
        self.assertEqual(len(beacon), 1)
        self.assertEqual(beacon[0]["node_uuid"], indiana.uuid)

    def test_indiana_court_and_coresidence_suggestions(self) -> None:
        person = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16",
             "photo_url": "https://example.com/j.jpg"},
        )
        home = make_node("Location", "3312 E Rose Hill Ave", {"state": "Indiana"})
        phone = make_node("Phone", "(812) 297-8184")
        edges = [
            make_edge(person, home, "LIVES_AT"),
            make_edge(person, phone, "HAS_PHONE"),
        ]
        service = build_service(
            [person, home, phone], edges, [make_subject(person)]
        )
        steps = steps_for(service)
        mycase = by_enricher(steps, "individual_to_mycase")
        self.assertEqual(len(mycase), 1)
        self.assertEqual(mycase[0]["priority"], 3)
        cores = by_enricher(steps, "individual_to_coresidence")
        self.assertEqual(len(cores), 1)
        self.assertEqual(cores[0]["priority"], 3)

        # A linked CourtCase suppresses the MyCase suggestion.
        case = make_node("CourtCase", "84D01-2501-CM-000001")
        edges2 = edges + [make_edge(person, case, "HAS_CASE")]
        service2 = build_service(
            [person, home, phone, case], edges2, [make_subject(person)]
        )
        steps2 = steps_for(service2)
        self.assertEqual(by_enricher(steps2, "individual_to_mycase"), [])

    def test_dossier_and_timeline_gaps(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        service = build_service([person], [], [make_subject(person)])
        steps = steps_for(service)
        dossier = by_enricher(steps, "individual_to_dossier")
        timeline = by_enricher(steps, "individual_to_timeline")
        self.assertEqual(len(dossier), 1)
        self.assertEqual(dossier[0]["priority"], 4)
        self.assertEqual(len(timeline), 1)
        self.assertEqual(timeline[0]["priority"], 4)

        # A dossier Document naming the subject (even unlinked)
        # suppresses the dossier suggestion.
        doc = make_node("Document", "Dossier: Jane Doe",
                        {"title": "Dossier: Jane Doe"})
        service2 = build_service(
            [person, doc], [], [make_subject(person)]
        )
        steps2 = steps_for(service2)
        self.assertEqual(by_enricher(steps2, "individual_to_dossier"), [])
        self.assertEqual(
            len(by_enricher(steps2, "individual_to_timeline")), 1
        )

    def test_contract_shape_cap_and_sort_order(self) -> None:
        people = [
            make_node("Individual", f"Person {i:02d}",
                      {"full_name": f"Person {i:02d}"})
            for i in range(12)
        ]
        service = build_service(
            people, [], [make_subject(p) for p in people]
        )
        steps = steps_for(service)

        self.assertLessEqual(len(steps), 40)
        self.assertGreater(len(steps), 20)
        for step in steps:
            self.assertEqual(set(step.keys()), CONTRACT_KEYS)
            self.assertEqual(len(step["id"]), 12)
            self.assertIn(step["priority"], (1, 2, 3, 4, 5))
        ids = [s["id"] for s in steps]
        self.assertEqual(len(ids), len(set(ids)), "step ids must be unique")
        keys = [(s["priority"], (s["label"] or "").lower()) for s in steps]
        self.assertEqual(keys, sorted(keys), "steps sorted by (priority, label)")
        # Highest-priority steps come first.
        self.assertEqual(steps[0]["priority"], 1)

    def test_birth_date_gap_suggests_thatsthem(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        service = build_service([person], [], [make_subject(person)])
        steps = steps_for(service)
        thatsthem = by_enricher(steps, "individual_to_thatsthem")
        self.assertEqual(len(thatsthem), 1)
        self.assertIn("birth date", thatsthem[0]["detail"].lower())
        self.assertIn("No birth date", thatsthem[0]["detail"])

    def test_email_gap_suggests_permutations(self) -> None:
        person = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16",
             "photo_url": "https://example.com/j.jpg"},
        )
        phone = make_node("Phone", "(812) 297-8184")
        home = make_node("Location", "1 Main St", {"state": "KY"})
        relative = make_node("Individual", "John Doe")
        edges = [
            make_edge(person, phone, "HAS_PHONE"),
            make_edge(person, home, "LIVES_AT"),
            make_edge(person, relative, "RELATED_TO"),
        ]
        service = build_service(
            [person, phone, home, relative], edges, [make_subject(person)]
        )
        steps = steps_for(service)
        perms = by_enricher(steps, "individual_to_email_permutations")
        self.assertEqual(len(perms), 1)
        self.assertEqual(perms[0]["priority"], 3)


class PhotoPrerequisiteTests(unittest.TestCase):
    """Photo steps defer to discovery; incomplete jobs add prerequisites."""

    def test_photos_deferred_without_emails_or_usernames(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        service = build_service([person], [], [make_subject(person)])
        steps = steps_for(service)
        photos = by_enricher(steps, "individual_to_photos")
        self.assertEqual(len(photos), 1)
        self.assertEqual(photos[0]["priority"], 3)
        self.assertIn(
            "Run after email/username discovery", photos[0]["detail"]
        )

    def test_photos_priority2_when_email_known(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        email = make_node("Email", "jane@example.com")
        service = build_service(
            [person, email],
            [make_edge(person, email, "HAS_EMAIL")],
            [make_subject(person)],
        )
        steps = steps_for(service)
        photos = by_enricher(steps, "individual_to_photos")
        self.assertEqual(len(photos), 1)
        self.assertEqual(photos[0]["priority"], 2)
        self.assertNotIn("Run after", photos[0]["detail"])

    def test_has_image_edge_counts_as_photo(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        image = make_node("Image", "Photo of Jane Doe [a1b2c3d4]")
        service = build_service(
            [person, image],
            [make_edge(person, image, "HAS_IMAGE")],
            [make_subject(person)],
        )
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "individual_to_photos"), [])

    def test_incomplete_photos_job_surfaces_prerequisites(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        outcome = {
            "status": "incomplete",
            "reason": "photo sources not yet checkable: gravatar "
                      "(no email addresses known yet)",
            "suggested_prerequisites": [
                "individual_to_tps",
                "individual_to_email_permutations",
            ],
        }
        jobs = [make_job(
            "individual_to_photos", [person.uuid],
            status="incomplete", outcome=outcome,
        )]
        service = build_service(
            [person], [], [make_subject(person)], jobs=jobs
        )
        steps = steps_for(service)

        # The photos step itself stays open (incomplete != succeeded).
        photos = by_enricher(steps, "individual_to_photos")
        self.assertEqual(len(photos), 1)

        # Prerequisites appear once each, ahead of the photos step,
        # with the prerequisite reason in the detail.
        for enricher in ("individual_to_tps", "individual_to_email_permutations"):
            found = by_enricher(steps, enricher)
            self.assertEqual(len(found), 1, f"{enricher} must dedupe to one step")
            self.assertIn("Prerequisite for photo collection", found[0]["detail"])
            self.assertLess(found[0]["priority"], photos[0]["priority"])

        # An incomplete job is not a failed job: no retry step.
        retries = [s for s in steps if s["kind"] == "retry_failed_job"]
        self.assertEqual(retries, [])

    def test_incomplete_prerequisite_respects_settled(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        outcome = {
            "status": "incomplete",
            "reason": "photo sources not yet checkable",
            "suggested_prerequisites": ["individual_to_tps"],
        }
        jobs = [
            make_job(
                "individual_to_photos", [person.uuid],
                status="incomplete", outcome=outcome,
            ),
            make_job("individual_to_tps", [person.uuid], status="succeeded"),
        ]
        service = build_service(
            [person], [], [make_subject(person)], jobs=jobs
        )
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "individual_to_tps"), [])


if __name__ == "__main__":
    unittest.main()
