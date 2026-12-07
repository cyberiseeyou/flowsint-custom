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

CONTRACT_KEYS = {
    "id", "kind", "title", "detail", "priority", "enricher",
    "node_id", "node_uuid", "label", "job_id", "count", "action",
    "phase", "phase_label", "link_strength", "link_evidence",
    # Track H1 (2026-12-07): no rerun_justification / last_run_at
    # / blocked_by fields — executed pairs never reappear.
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
    source: SimpleNamespace,
    target: SimpleNamespace,
    label: str,
    props: Optional[Dict[str, Any]] = None,
) -> SimpleNamespace:
    """Build a fake graph edge between two fake nodes."""
    return SimpleNamespace(
        id=f"edge-{uuid.uuid4().hex[:8]}",
        uuid=str(uuid.uuid4()),
        source=source.id,
        target=target.id,
        label=label,
        properties=dict(props or {}),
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
        self.assertEqual(step["phase"], 1)
        self.assertTrue(step["title"].startswith("Enrich Jane Doe — "))
        self.assertEqual(
            step["action"],
            {
                "type": "launch_enricher",
                "enricher": "individual_to_tps",
                "node_id": person.id,
            },
        )
        self.assertEqual(step["node_uuid"], person.uuid)
        # Missing-data gaps are named in the detail.
        self.assertIn("no phone numbers", step["detail"])
        self.assertIn("no family relationships", step["detail"])
        self.assertIn("no addresses", step["detail"])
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
        # Doctrine: every runnable tool is suggested once for the
        # primary, even when some data is already present; only
        # settled jobs and document markers suppress.
        for enricher in (
            "individual_to_tps",
            "individual_to_thatsthem",
            "individual_to_anywho",
            "individual_to_email_permutations",
        ):
            self.assertEqual(
                len(by_enricher(steps, enricher)), 1,
                f"{enricher} expected under full-enrichment doctrine",
            )
        for enricher in (
            "individual_to_dossier",
            "individual_to_timeline",
            "individual_to_coresidence",
            "individual_to_mycase",  # KY address: no Indiana court search
            "individual_to_imll",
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
        # No relatives recorded yet: family graph waits until
        # people-search results give it something to organize.
        family_graph = by_enricher(steps, "individual_to_family_graph")
        self.assertEqual(family_graph, [])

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
        self.assertEqual(tps[0]["priority"], 1)
        self.assertTrue(tps[0]["title"].startswith("Enrich Jane Doe — "))
        self.assertIn("not completed yet", tps[0]["detail"])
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
        tps = by_enricher(steps, "individual_to_tps")
        self.assertEqual(len(tps), 1)
        self.assertNotIn("not completed yet", tps[0]["detail"])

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
        self.assertEqual(mycase[0]["priority"], 1)
        self.assertEqual(
            mycase[0]["title"], "Enrich Jane Doe — MyCase court records"
        )
        imll = by_enricher(steps, "individual_to_imll")
        self.assertEqual(len(imll), 1)
        cores = by_enricher(steps, "individual_to_coresidence")
        self.assertEqual(len(cores), 1)
        self.assertEqual(cores[0]["priority"], 3)

        # A linked CourtCase alone does not suppress MyCase;
        # only a settled MyCase job does.
        case = make_node("CourtCase", "84D01-2501-CM-000001")
        edges2 = edges + [make_edge(person, case, "HAS_CASE")]
        service2 = build_service(
            [person, home, phone, case], edges2, [make_subject(person)]
        )
        steps2 = steps_for(service2)
        self.assertEqual(len(by_enricher(steps2, "individual_to_mycase")), 1)
        service3 = build_service(
            [person, home, phone], edges, [make_subject(person)],
            jobs=[make_job(
                "individual_to_mycase", [person.uuid], status="succeeded"
            )],
        )
        steps3 = steps_for(service3)
        self.assertEqual(by_enricher(steps3, "individual_to_mycase"), [])

    def test_dossier_and_timeline_gaps(self) -> None:
        # A bare person has too little data to synthesize.
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        service = build_service([person], [], [make_subject(person)])
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "individual_to_dossier"), [])
        self.assertEqual(by_enricher(steps, "individual_to_timeline"), [])

        # With >= 8 facts/nodes of data, synthesis steps appear.
        rich = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16",
             "photo_url": "https://example.com/j.jpg", "age": 35,
             "current_address": "1 Main St, Louisville, KY"},
        )
        phone = make_node("Phone", "(812) 297-8184")
        email = make_node("Email", "jane@example.com")
        home = make_node("Location", "1 Main St", {"state": "KY"})
        relative = make_node("Individual", "John Doe")
        edges = [
            make_edge(rich, phone, "HAS_PHONE"),
            make_edge(rich, email, "HAS_EMAIL"),
            make_edge(rich, home, "LIVES_AT"),
            make_edge(rich, relative, "RELATED_TO"),
        ]
        service = build_service(
            [rich, phone, email, home, relative], edges,
            [make_subject(rich)],
        )
        steps = steps_for(service)
        dossier = by_enricher(steps, "individual_to_dossier")
        timeline = by_enricher(steps, "individual_to_timeline")
        self.assertEqual(len(dossier), 1)
        self.assertEqual(dossier[0]["priority"], 4)
        self.assertEqual(len(timeline), 1)
        self.assertEqual(timeline[0]["priority"], 4)
        person = rich

        # A dossier Document naming the subject (even unlinked)
        # suppresses the dossier suggestion.
        doc = make_node("Document", "Dossier: Jane Doe",
                        {"title": "Dossier: Jane Doe"})
        service2 = build_service(
            [person, phone, email, home, relative, doc], edges,
            [make_subject(person)]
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
        phases = [s["phase"] for s in steps]
        self.assertEqual(phases, sorted(phases), "steps ordered by phase")
        self.assertTrue(all(p == 1 for p in phases))
        self.assertTrue(
            all(
                s["title"].startswith("Enrich ")
                for s in steps if s["kind"] == "run_enricher"
            ),
            "enricher steps use entity-centric titles",
        )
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
            "runs email/username discovery first", photos[0]["detail"]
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
        # A photo is on file, so the step verifies sources rather
        # than reporting a gap; a settled photos job suppresses it.
        photos = by_enricher(steps, "individual_to_photos")
        self.assertEqual(len(photos), 1)
        self.assertIn("on file", photos[0]["detail"])
        service2 = build_service(
            [person, image],
            [make_edge(person, image, "HAS_IMAGE")],
            [make_subject(person)],
            jobs=[make_job(
                "individual_to_photos", [person.uuid], status="succeeded"
            )],
        )
        self.assertEqual(
            by_enricher(steps_for(service2), "individual_to_photos"), []
        )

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

        # No-rerun semantics (Mat, 2026-12-07): the incomplete
        # photos pair is settled and never re-suggests itself;
        # its suggested prerequisites appear as ordinary
        # never-executed steps, and photos does NOT return after
        # they run.
        photos = by_enricher(steps, "individual_to_photos")
        self.assertEqual(photos, [])

        # Prerequisites appear once each, noting the original is
        # settled.
        for enricher in ("individual_to_tps", "individual_to_email_permutations"):
            found = by_enricher(steps, enricher)
            self.assertEqual(len(found), 1, f"{enricher} must dedupe to one step")
            self.assertIn("ended incomplete", found[0]["detail"])
            self.assertIn("settled and will not re-run", found[0]["detail"])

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



class PhasingTests(unittest.TestCase):
    """Mat's 2026-12-02 phasing doctrine for next steps."""

    def _primary_with_family(self):
        """Primary (Indiana) + parent (strong links) + aunt (weak)."""
        primary = make_node(
            "Individual", "Britney Marie Labaume",
            {"full_name": "Britney Marie Labaume",
             "birth_date": "2001-12-05"},
        )
        home = make_node(
            "Location", "403 W Logan St",
            {"state": "IN", "city": "Brazil"},
        )
        phone = make_node("Phone", "+18126914605")
        mother = make_node(
            "Individual", "Roberta Lee Labaume",
            {"full_name": "Roberta Lee Labaume",
             "birth_date": "1969-09"},
        )
        aunt = make_node(
            "Individual", "Mary Labaume",
            {"full_name": "Mary Labaume", "birth_date": "1955-03"},
        )
        edges = [
            make_edge(primary, home, "LIVES_AT",
                      {"valid_from": "2021-01", "is_current": True}),
            make_edge(mother, home, "LIVES_AT",
                      {"valid_from": "2021-01", "is_current": True}),
            make_edge(mother, primary, "PARENT_OF"),
            make_edge(primary, phone, "HAS_PHONE"),
            make_edge(mother, phone, "HAS_PHONE"),
            make_edge(primary, aunt, "RELATED_TO"),
        ]
        subjects = [
            make_subject(primary),
            make_subject(mother, role="family_member"),
            make_subject(aunt, role="family_member"),
        ]
        return primary, mother, aunt, [primary, mother, aunt, home, phone], edges, subjects

    def test_phase1_primary_first_with_mycase_early(self) -> None:
        primary, mother, _aunt, nodes, edges, subjects = (
            self._primary_with_family()
        )
        service = build_service(nodes, edges, subjects)
        steps = steps_for(service)

        phases = [s["phase"] for s in steps]
        self.assertEqual(phases, sorted(phases))
        phase1 = [s for s in steps if s["phase"] == 1]
        self.assertTrue(phase1)
        self.assertTrue(
            all(s["node_uuid"] == primary.uuid for s in phase1)
        )
        mycase = [
            s for s in by_enricher(steps, "individual_to_mycase")
            if s["node_uuid"] == primary.uuid
        ]
        self.assertEqual(len(mycase), 1)
        self.assertEqual(mycase[0]["phase"], 1)
        # MyCase is among the first Phase-1 steps (second tool).
        self.assertLessEqual(steps.index(mycase[0]), 2)
        self.assertIn("dated addresses", mycase[0]["detail"])
        # Every Phase-1 step precedes every Phase-2 step.
        first_phase2 = min(
            i for i, s in enumerate(steps) if s["phase"] == 2
        )
        self.assertLess(steps.index(mycase[0]), first_phase2)
        # Marriage-license lookup follows MyCase for Indiana.
        imll = [
            s for s in by_enricher(steps, "individual_to_imll")
            if s["node_uuid"] == primary.uuid
        ]
        self.assertEqual(len(imll), 1)
        self.assertGreater(steps.index(imll[0]), steps.index(mycase[0]))

    def test_link_strength_ranking_and_evidence(self) -> None:
        _primary, mother, aunt, nodes, edges, subjects = (
            self._primary_with_family()
        )
        service = build_service(nodes, edges, subjects)
        steps = steps_for(service)

        phase2 = [s for s in steps if s["phase"] == 2]
        self.assertTrue(phase2)
        # Mother (parent 3 + shared phone 2 + co-residence 2 = 7)
        # outranks aunt (stated relative 2).
        mother_steps = [s for s in phase2 if s["node_uuid"] == mother.uuid]
        aunt_steps = [s for s in phase2 if s["node_uuid"] == aunt.uuid]
        self.assertTrue(mother_steps and aunt_steps)
        self.assertEqual(mother_steps[0]["link_strength"], 7)
        self.assertEqual(aunt_steps[0]["link_strength"], 2)
        self.assertLess(
            steps.index(mother_steps[0]), steps.index(aunt_steps[0])
        )
        evidence = " ".join(mother_steps[0]["link_evidence"])
        self.assertIn("parent of Britney Marie Labaume", evidence)
        self.assertIn("shares phone +1…4605", evidence)
        self.assertIn("lived at 403 W Logan St", evidence)
        self.assertIn("7 link(s) to Britney Marie Labaume",
                      mother_steps[0]["detail"])
        self.assertEqual(
            mother_steps[0]["phase_label"],
            "Phase 2 — Next target: Roberta Lee Labaume",
        )

    def test_zero_link_associate_gets_no_steps(self) -> None:
        primary, _m, _a, nodes, edges, subjects = (
            self._primary_with_family()
        )
        stranger = make_node(
            "Individual", "Random Person",
            {"full_name": "Random Person", "birth_date": "1990-01"},
        )
        nodes = nodes + [stranger]
        subjects = subjects + [make_subject(stranger, role="associate")]
        service = build_service(nodes, edges, subjects)
        steps = steps_for(service)
        self.assertEqual(
            [s for s in steps if s["node_uuid"] == stranger.uuid], []
        )

    def test_high_link_associate_gets_promotion_only(self) -> None:
        primary, _m, _a, nodes, edges, subjects = (
            self._primary_with_family()
        )
        father = make_node(
            "Individual", "James Arthur Labaume",
            {"full_name": "James Arthur Labaume",
             "birth_date": "1954-09-01", "death_date": "2026-05-08"},
        )
        phone = make_node("Phone", "+18124467563")
        nodes = nodes + [father, phone]
        edges = edges + [
            make_edge(father, primary, "PARENT_OF"),
            make_edge(primary, phone, "HAS_PHONE"),
            make_edge(father, phone, "HAS_PHONE"),
        ]
        subjects = subjects + [make_subject(father, role="related_person")]
        service = build_service(nodes, edges, subjects)
        steps = steps_for(service)

        father_steps = [s for s in steps if s["node_uuid"] == father.uuid]
        self.assertEqual(len(father_steps), 1)
        step = father_steps[0]
        self.assertEqual(step["kind"], "consider_promotion")
        self.assertEqual(step["phase"], 2)
        self.assertEqual(step["link_strength"], 5)
        self.assertIn("parent of Britney Marie Labaume", step["detail"])
        self.assertEqual(step["action"]["type"], "promote")

    def test_stale_address_deprioritized(self) -> None:
        primary = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16"},
        )
        current = make_node(
            "Location", "10 Current Ave", {"state": "IN", "city": "Brazil"}
        )
        stale = make_node(
            "Location", "99 Old Rd", {"state": "IN", "city": "Brazil"}
        )
        roommate = make_node(
            "Individual", "Old Roommate", {"full_name": "Old Roommate"}
        )
        edges = [
            make_edge(primary, current, "LIVES_AT",
                      {"valid_from": "2023-01", "is_current": True}),
            make_edge(primary, stale, "LIVED_AT",
                      {"valid_from": "2004-01", "valid_until": "2004-03"}),
            make_edge(roommate, stale, "LIVED_AT",
                      {"valid_from": "2004-01", "valid_until": "2004-03"}),
        ]
        service = build_service(
            [primary, current, stale, roommate], edges,
            [make_subject(primary)],
        )
        steps = steps_for(service)
        beacon = by_enricher(steps, "location_to_beacon")
        self.assertEqual(len(beacon), 2)
        self.assertEqual(beacon[0]["node_uuid"], current.uuid)
        self.assertEqual(beacon[1]["node_uuid"], stale.uuid)
        self.assertIn("Weak relevance", beacon[1]["detail"])
        self.assertTrue(
            beacon[0]["title"].startswith("Enrich 10 Current Ave — ")
        )

    def test_entity_of_noncurrent_target_waits(self) -> None:
        primary, mother, aunt, nodes, edges, subjects = (
            self._primary_with_family()
        )
        aunt_phone = make_node("Phone", "+18125550100")
        mother_phone = make_node("Phone", "+18125550200")
        nodes = nodes + [aunt_phone, mother_phone]
        edges = edges + [
            make_edge(aunt, aunt_phone, "HAS_PHONE"),
            make_edge(mother, mother_phone, "HAS_PHONE"),
        ]
        # Wave 3.5 grew the person sweep; mark the early tools as
        # already run so the 40-step cap does not starve Phase 3 —
        # this test asserts phase gating, not the cap.
        people = [primary.uuid, mother.uuid, aunt.uuid]
        jobs = [
            make_job(enricher, people)
            for enricher in (
                "individual_to_tps", "individual_to_mycase",
                "individual_to_imll", "individual_to_thatsthem",
                "individual_to_anywho",
            )
        ]
        service = build_service(nodes, edges, subjects, jobs=jobs)
        steps = steps_for(service)
        # Mother is the current Phase-2 target: her phone deepens;
        # the aunt's phone waits until she becomes the target.
        self.assertTrue(
            [s for s in steps if s["node_uuid"] == mother_phone.uuid]
        )
        self.assertEqual(
            [s for s in steps if s["node_uuid"] == aunt_phone.uuid], []
        )

    def test_ai_recommendation_for_zero_link_person_dropped(self) -> None:
        primary, _m, _a, nodes, edges, subjects = (
            self._primary_with_family()
        )
        stranger = make_node(
            "Individual", "Random Person", {"full_name": "Random Person"}
        )
        nodes = nodes + [stranger]
        subjects = subjects + [make_subject(stranger, role="associate")]
        outcome = {
            "ai_review": {
                "next_tools": [
                    {"enricher": "individual_to_tps",
                     "target_uuid": stranger.uuid,
                     "reason": "look into this person", "priority": 1},
                    {"enricher": "individual_to_mycase",
                     "target_uuid": primary.uuid,
                     "reason": "court records", "priority": 1},
                ]
            }
        }
        jobs = [make_job(
            "individual_to_tps", [primary.uuid],
            status="succeeded", outcome=outcome,
        )]
        service = build_service(nodes, edges, subjects, jobs=jobs)
        steps = steps_for(service)
        self.assertEqual(
            [s for s in steps if s["node_uuid"] == stranger.uuid], []
        )
        mycase = [
            s for s in by_enricher(steps, "individual_to_mycase")
            if s["node_uuid"] == primary.uuid
        ]
        self.assertEqual(len(mycase), 1)
        self.assertIn("AI review after individual_to_tps",
                      mycase[0]["detail"])

    def test_phase_advances_when_primary_tool_settles(self) -> None:
        primary, _m, _a, nodes, edges, subjects = (
            self._primary_with_family()
        )
        jobs = [make_job(
            "individual_to_mycase", [primary.uuid], status="succeeded"
        )]
        service = build_service(nodes, edges, subjects, jobs=jobs)
        steps = steps_for(service)
        self.assertEqual(
            [s for s in by_enricher(steps, "individual_to_mycase")
             if s["node_uuid"] == primary.uuid],
            [],
        )
        # Phase 1 still leads with the primary's remaining tools.
        self.assertEqual(steps[0]["phase"], 1)
        self.assertEqual(steps[0]["node_uuid"], primary.uuid)

    def test_location_geocode_then_imagery_steps(self) -> None:
        primary = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16"},
        )
        home = make_node(
            "Location", "403 W Logan St",
            {"address": "403 W Logan St", "state": "IN", "city": "Brazil"},
        )
        edges = [
            make_edge(primary, home, "LIVES_AT", {"is_current": True}),
        ]
        service = build_service(
            [primary, home], edges, [make_subject(primary)]
        )
        steps = steps_for(service)
        location_steps = [
            s for s in steps if s["node_uuid"] == home.uuid
        ]
        enrichers = [s["enricher"] for s in location_steps]
        # Geocode first, then imagery, then records tools.
        self.assertEqual(
            enrichers[:2], ["location_to_geocode", "location_to_imagery"]
        )
        self.assertIn("location_to_beacon", enrichers)
        self.assertIn("location_to_tps", enrichers)
        geocode = by_enricher(steps, "location_to_geocode")[0]
        self.assertEqual(geocode["phase"], 3)
        self.assertEqual(
            geocode["title"],
            "Enrich 403 W Logan St — geocode coordinates",
        )
        imagery = by_enricher(steps, "location_to_imagery")[0]
        self.assertEqual(
            imagery["title"],
            "Enrich 403 W Logan St — satellite, map & Street View imagery",
        )

    def test_geocoded_location_skips_geocode_step(self) -> None:
        primary = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16"},
        )
        home = make_node(
            "Location", "403 W Logan St",
            {
                "address": "403 W Logan St", "state": "IN",
                "city": "Brazil", "latitude": 39.5281,
                "longitude": -87.132,
            },
        )
        edges = [
            make_edge(primary, home, "LIVES_AT", {"is_current": True}),
        ]
        service = build_service(
            [primary, home], edges, [make_subject(primary)]
        )
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "location_to_geocode"), [])
        self.assertEqual(
            len(by_enricher(steps, "location_to_imagery")), 1
        )

    def test_imagery_complete_location_skips_imagery_step(self) -> None:
        primary = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe", "birth_date": "1991-10-16"},
        )
        home = make_node(
            "Location", "403 W Logan St",
            {
                "address": "403 W Logan St", "state": "IN",
                "city": "Brazil", "latitude": 39.5281,
                "longitude": -87.132,
            },
        )
        images = [
            make_node(
                "Image", f"{kind} view", {"imagery_kind": kind}
            )
            for kind in ("satellite", "map", "streetview")
        ]
        edges = [make_edge(primary, home, "LIVES_AT", {"is_current": True})]
        edges += [make_edge(home, img, "HAS_IMAGE") for img in images]
        service = build_service(
            [primary, home] + images, edges, [make_subject(primary)]
        )
        steps = steps_for(service)
        self.assertEqual(by_enricher(steps, "location_to_imagery"), [])


class LedgerRegressionTests(unittest.TestCase):
    """Track G: next steps must change after a run (Mat, 2026-12-02)."""

    def test_run_enricher_removes_its_step(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        before = steps_for(build_service(
            [person], [], [make_subject(person)]
        ))
        self.assertEqual(len(by_enricher(before, "individual_to_tps")), 1)

        jobs = [make_job("individual_to_tps", [person.uuid])]
        after = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        self.assertEqual(by_enricher(after, "individual_to_tps"), [])
        self.assertLess(len(after), len(before))

    def test_exhausted_incomplete_removes_step(self) -> None:
        # The Farrah photos loop: incomplete with sources checked
        # (leads-only) must settle instead of persisting forever.
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        jobs = [make_job(
            "individual_to_photos", [person.uuid], status="incomplete",
            outcome={"sources_checked": ["gravatar"],
                     "sources_unchecked": []},
        )]
        steps = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        self.assertEqual(by_enricher(steps, "individual_to_photos"), [])

    def test_new_identifier_never_reoffers_executed_pair(self) -> None:
        # Track H1: a phone collected after the run does not
        # re-eligible the executed pair — it stays settled.
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        phone = make_node(
            "Phone", "+18125550123",
            {"number": "+18125550123",
             "collected_at": "2026-12-02T09:00:00+00:00"},
        )
        edges = [make_edge(person, phone, "HAS_PHONE")]
        job = make_job("individual_to_tps", [person.uuid])
        job.created_at = "2026-12-01T10:00:00+00:00"
        job.updated_at = "2026-12-01T10:05:00+00:00"
        job.completed_at = "2026-12-01T10:05:00+00:00"
        steps = steps_for(build_service(
            [person, phone], edges, [make_subject(person)], jobs=[job]
        ))
        self.assertEqual(by_enricher(steps, "individual_to_tps"), [])
        for step in steps:
            self.assertNotIn("Re-run justified", step["detail"])

    def test_prerequisite_run_does_not_revive_original(self) -> None:
        # Photos incomplete -> prerequisite TPS runs -> photos
        # still never reappears (no-rerun rule).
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
            make_job("individual_to_tps", [person.uuid],
                     status="succeeded"),
        ]
        steps = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        self.assertEqual(by_enricher(steps, "individual_to_photos"), [])
        self.assertEqual(by_enricher(steps, "individual_to_tps"), [])

    def test_cancelled_and_queued_jobs_settle_pairs(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        for status in ("cancelled", "queued", "running"):
            jobs = [make_job(
                "individual_to_tps", [person.uuid], status=status,
            )]
            steps = steps_for(build_service(
                [person], [], [make_subject(person)], jobs=jobs
            ))
            self.assertEqual(
                by_enricher(steps, "individual_to_tps"), [], status
            )

    def test_failed_job_surfaces_investigator_retry_step(self) -> None:
        person = make_node("Individual", "Jane Doe", {"full_name": "Jane Doe"})
        jobs = [make_job(
            "individual_to_tps", [person.uuid], status="failed",
        )]
        steps = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        # The pair itself is not reoffered as a launch...
        launches = [
            s for s in by_enricher(steps, "individual_to_tps")
            if (s.get("action") or {}).get("type") == "launch_enricher"
        ]
        self.assertEqual(launches, [])
        # ...but an investigator-only retry step appears.
        retries = [s for s in steps if s["kind"] == "retry_failed_job"]
        self.assertEqual(len(retries), 1)
        self.assertIn("investigator", retries[0]["detail"].lower())

    def test_attribution_flag_surfaces_review_step(self) -> None:
        person = make_node(
            "Individual", "Jane Doe",
            {"full_name": "Jane Doe",
             "attribution_status": "contradicted",
             "ai_flags": '[{"kind": "birth_conflict", "detail": "x"}]'},
        )
        steps = steps_for(build_service(
            [person], [], [make_subject(person)]
        ))
        review = [s for s in steps if s["kind"] == "review_attribution"]
        self.assertEqual(len(review), 1)
        self.assertEqual(review[0]["phase"], 0)


class SurnameVariantJ3Tests(unittest.TestCase):
    """Track J3: a new surname variant re-eligibles name searches."""

    def _person_with_variant(self) -> SimpleNamespace:
        return make_node(
            "Individual", "Racheal Kimberling",
            {
                "full_name": "Racheal Kimberling",
                "first_name": "Racheal",
                "last_name": "Kimberling",
                "name_variants": json.dumps([{
                    "surname": "Strickland",
                    "surname_key": "strickland",
                    "source": "investigator_seed",
                }]),
                "alternate_surnames": ["Strickland"],
            },
        )

    def test_new_variant_reoffers_executed_tps_step(self) -> None:
        person = self._person_with_variant()
        jobs = [make_job("individual_to_tps", [person.uuid])]
        steps = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        tps_steps = by_enricher(steps, "individual_to_tps")
        self.assertEqual(len(tps_steps), 1)
        step = tps_steps[0]
        self.assertEqual(
            step.get("rerun_reason"), "new surname variant: Strickland"
        )
        self.assertIn("new surname variant: Strickland", step["detail"])
        self.assertEqual(
            (step.get("action") or {}).get("type"), "launch_enricher"
        )

    def test_searched_variant_set_stays_settled(self) -> None:
        person = self._person_with_variant()
        outcome = {
            "input_summaries": {
                person.uuid: {"surname_variants": ["strickland"]}
            }
        }
        jobs = [make_job(
            "individual_to_tps", [person.uuid], outcome=outcome
        )]
        steps = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        self.assertEqual(by_enricher(steps, "individual_to_tps"), [])

    def test_non_name_searching_pair_never_reoffered(self) -> None:
        person = self._person_with_variant()
        jobs = [make_job("individual_to_photos", [person.uuid])]
        steps = steps_for(build_service(
            [person], [], [make_subject(person)], jobs=jobs
        ))
        self.assertEqual(by_enricher(steps, "individual_to_photos"), [])


if __name__ == "__main__":
    unittest.main()
