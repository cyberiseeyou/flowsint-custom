"""Tests for merge execution + post-enrichment workflow/review.

Covers the pure cores: lossless property/edge merging (Mat's
rule: merging removes the duplicate and loses no information),
graph-delta computation, LLM review sanitization (hallucinated
enrichers/targets dropped), and the prerequisite-chain depth
guard.

Run: python -m pytest tests/test_merge_and_post_review.py -q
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
from typing import Any, Dict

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


def _install_stubs() -> Dict[str, types.ModuleType]:
    """Stub package tree + load merge execution & post-review."""
    for pkg_name in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.graph",
        "flowsint_core.core.services",
        "flowsint_core.core.repositories",
    ):
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules.setdefault(pkg_name, pkg)

    # sqlalchemy is installed in the verify venv; enums/models/
    # graph are stubbed to the surface the modules import.
    enums = types.ModuleType("flowsint_core.core.enums")

    class _E:
        def __init__(self, value: str) -> None:
            self.value = value

    enums.AuditActorType = SimpleNamespace(
        INVESTIGATOR=_E("investigator"), SYSTEM=_E("system"),
        AI_ASSISTANT=_E("ai_assistant"),
    )
    enums.CollectionMemberType = SimpleNamespace(NODE=_E("node"))
    enums.ActivityKind = SimpleNamespace(
        JOB_QUEUED=_E("job_queued"), JOB_RUNNING=_E("job_running"),
        JOB_SUCCEEDED=_E("job_succeeded"), JOB_FAILED=_E("job_failed"),
        JOB_INCOMPLETE=_E("job_incomplete"),
        JOB_CANCELLED=_E("job_cancelled"), TOOL_CALL=_E("tool_call"),
        TOOL_RESULT=_E("tool_result"), AI_REASONING=_E("ai_reasoning"),
        AI_REVIEW=_E("ai_review"),
        WORKFLOW_LAUNCHED=_E("workflow_launched"),
        STOP_REQUESTED=_E("stop_requested"), INFO=_E("info"),
    )
    enums.ActivityStatus = SimpleNamespace(
        RUNNING=_E("running"), DONE=_E("done"), FAILED=_E("failed"),
        INFO=_E("info"),
    )
    sys.modules["flowsint_core.core.enums"] = enums

    graph = sys.modules["flowsint_core.core.graph"]
    graph.create_graph_service = lambda **kw: None  # type: ignore[attr-defined]
    gtypes = types.ModuleType("flowsint_core.core.graph.types")
    gtypes.node_props_dict = lambda n: dict(n.properties or {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.types"] = gtypes

    models = types.ModuleType("flowsint_core.core.models")
    for name in ("CollectionMember", "Observation", "PrimarySubject",
                 "RelationshipClassification"):
        setattr(models, name, type(name, (), {}))
    sys.modules["flowsint_core.core.models"] = models

    repos = types.ModuleType("flowsint_core.core.repositories")
    repos.SketchRepository = object  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.repositories"] = repos

    base = types.ModuleType("flowsint_core.core.services.base")

    class BaseService:
        def __init__(self, db: Any, **kw: Any) -> None:
            self._db = db

        def _check_permission(self, *a: Any, **kw: Any) -> None:
            return None

    base.BaseService = BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    exc = types.ModuleType("flowsint_core.core.services.exceptions")

    class NotFoundError(Exception):
        pass

    class ValidationError(Exception):
        pass

    exc.NotFoundError = NotFoundError  # type: ignore[attr-defined]
    exc.ValidationError = ValidationError  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exc

    audit = types.ModuleType("flowsint_core.core.services.audit_service")
    audit.AuditService = object  # type: ignore[attr-defined]
    audit.create_audit_service = lambda db: SimpleNamespace(record=lambda **kw: None)  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    logger = types.ModuleType("flowsint_core.core.logger")
    logger.Logger = SimpleNamespace(error=lambda *a, **kw: None)  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.logger"] = logger

    celery_mod = types.ModuleType("flowsint_core.core.celery")
    celery_mod.celery = SimpleNamespace(  # type: ignore[attr-defined]
        signature=lambda *a, **kw: SimpleNamespace(apply_async=lambda: None)
    )
    sys.modules["flowsint_core.core.celery"] = celery_mod

    analysis_gen = types.ModuleType(
        "flowsint_core.core.services.analysis_generation"
    )
    analysis_gen.bullet_list = lambda items: {"type": "bulletList", "items": items}  # type: ignore[attr-defined]
    analysis_gen.doc = lambda blocks: {"type": "doc", "content": blocks}  # type: ignore[attr-defined]
    analysis_gen.heading = lambda lvl, text: {"type": "heading", "text": text}  # type: ignore[attr-defined]
    analysis_gen.paragraph = lambda text: {"type": "paragraph", "text": text}  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.analysis_generation"] = analysis_gen

    jobsvc = types.ModuleType(
        "flowsint_core.core.services.enrichment_job_service"
    )
    jobsvc.create_enrichment_job_service = lambda db: SimpleNamespace(  # type: ignore[attr-defined]
        merge_outcome=lambda *a, **kw: None
    )
    sys.modules["flowsint_core.core.services.enrichment_job_service"] = jobsvc

    activity = types.ModuleType(
        "flowsint_core.core.services.activity_service"
    )
    activity.record_activity = lambda *a, **kw: None  # type: ignore[attr-defined]
    activity.is_stop_requested = lambda *a, **kw: False  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    merge_exec = _load_module(
        "flowsint_core.core.services.merge_execution_service",
        CORE / "services" / "merge_execution_service.py",
    )
    _load_module(
        "flowsint_core.core.services.enrichment_phasing",
        CORE / "services" / "enrichment_phasing.py",
    )
    _load_module(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    post_review = _load_module(
        "flowsint_core.core.services.post_enrichment_review",
        CORE / "services" / "post_enrichment_review.py",
    )
    return {"merge_exec": merge_exec, "post_review": post_review}


# Snapshot sys.modules so the stub tree installed for loading
# these two modules does not leak into co-run test files
# (it previously shadowed flowsint_core.core.models etc. and
# broke combined-suite runs). Loaded modules keep their stub
# references in their own globals after restore.
_SAVED_MODULES = dict(sys.modules)
MODS = _install_stubs()
for _name in list(sys.modules):
    if _name not in _SAVED_MODULES:
        del sys.modules[_name]
sys.modules.update(_SAVED_MODULES)
# Parent-package attributes were also overwritten by stub
# imports (``from flowsint_core.core import models`` resolves
# via the attribute, not sys.modules); restore those too.
for _mod_name, _module in _SAVED_MODULES.items():
    _parent_name, _, _leaf = _mod_name.rpartition(".")
    _parent = _SAVED_MODULES.get(_parent_name)
    if _parent is not None:
        setattr(_parent, _leaf, _module)
del _SAVED_MODULES, _name, _mod_name, _module, _parent_name, _leaf
del _parent
ME = MODS["merge_exec"]
PR = MODS["post_review"]


class MergePropertiesTests(unittest.TestCase):
    """Merging must lose no information."""

    def test_empty_canonical_takes_duplicate_value(self) -> None:
        merged, changed = ME.merge_node_properties(
            {"full_name": "Roberta Lee Labaume", "age": 57},
            {"full_name": "Roberta L Labaume", "birth_date": "1969-09"},
        )
        self.assertEqual(merged["birth_date"], "1969-09")
        self.assertIn("birth_date", changed)

    def test_conflict_goes_to_later_collected(self) -> None:
        merged, _ = ME.merge_node_properties(
            {"city": "Brazil", "collected_at": "2026-01-01T00:00:00+00:00"},
            {"city": "Terre Haute",
             "collected_at": "2026-06-01T00:00:00+00:00"},
        )
        self.assertEqual(merged["city"], "Terre Haute")
        merged2, _ = ME.merge_node_properties(
            {"city": "Brazil", "collected_at": "2026-06-01T00:00:00+00:00"},
            {"city": "Terre Haute",
             "collected_at": "2026-01-01T00:00:00+00:00"},
        )
        self.assertEqual(merged2["city"], "Brazil")

    def test_lists_and_aliases_union_both_names_kept(self) -> None:
        merged, _ = ME.merge_node_properties(
            {"full_name": "Roberta Lee Labaume", "aliases": ["Roberta Lee"],
             "phones": ["8126914605"]},
            {"full_name": "Roberta L Labaume", "aliases": ["Roberta L"],
             "phones": ["8125550100"]},
        )
        self.assertEqual(
            sorted(merged["phones"]), ["8125550100", "8126914605"]
        )
        for name in ("Roberta Lee", "Roberta L", "Roberta Lee Labaume",
                      "Roberta L Labaume"):
            self.assertIn(name, merged["aliases"])

    def test_partial_identifiers_union(self) -> None:
        canon = {"partial_phones": json.dumps([{"mask": "812***4605"}])}
        dup = {"partial_phones": json.dumps([{"mask": "***691****"}])}
        merged, _ = ME.merge_node_properties(canon, dup)
        masks = {p["mask"] for p in json.loads(merged["partial_phones"])}
        self.assertEqual(masks, {"812***4605", "***691****"})

    def test_identity_fields_never_copied(self) -> None:
        merged, _ = ME.merge_node_properties(
            {"uuid": "canon-uuid", "full_name": "A"},
            {"uuid": "dup-uuid", "merged_into": "x", "status": "merged"},
        )
        self.assertEqual(merged["uuid"], "canon-uuid")
        self.assertNotIn("merged_into", merged)


class MergeEdgePropertiesTests(unittest.TestCase):
    """Re-pointed relationships keep their properties."""

    def test_missing_props_filled(self) -> None:
        merged = ME._merge_edge_properties(
            {"source": "tps"},
            {"last_reported": "2021-04", "valid_from": "2019-01"},
        )
        self.assertEqual(merged["last_reported"], "2021-04")
        self.assertEqual(merged["valid_from"], "2019-01")
        self.assertEqual(merged["source"], "tps")

    def test_conflict_later_collected_wins(self) -> None:
        merged = ME._merge_edge_properties(
            {"last_reported": "2020-01",
             "collected_at": "2026-01-01T00:00:00+00:00"},
            {"last_reported": "2021-04",
             "collected_at": "2026-06-01T00:00:00+00:00"},
        )
        self.assertEqual(merged["last_reported"], "2021-04")


class DeltaTests(unittest.TestCase):
    """Post-enrichment delta computation."""

    def test_new_changed_and_edges(self) -> None:
        before = {"u1": {"full_name": "Britney", "collected_at": "t0"}}
        after = {
            "u1": {"full_name": "Britney", "age": 24, "collected_at": "t1"},
            "u2": {"full_name": "Roberta"},
        }
        edges_before: Dict[str, Any] = {}
        edges_after = {"e1": ("u1", "u2", "RELATED_TO")}
        delta = PR.compute_delta(before, after, edges_before, edges_after)
        self.assertEqual(delta["new_nodes"], ["u2"])
        self.assertEqual(delta["changed_nodes"], {"u1": ["age"]})
        self.assertEqual(delta["new_edges"], [("u1", "u2", "RELATED_TO")])

    def test_collected_at_alone_is_not_a_change(self) -> None:
        delta = PR.compute_delta(
            {"u1": {"collected_at": "t0"}}, {"u1": {"collected_at": "t1"}},
            {}, {},
        )
        self.assertEqual(delta["changed_nodes"], {})


class SanitizeReviewTests(unittest.TestCase):
    """LLM recommendations are validated before storage."""

    LABELS = {"u1": "Britney Labaume", "u2": "Roberta L Labaume"}
    ALLOWED = {"individual_to_tps", "individual_to_photos"}

    def test_valid_recommendations_kept(self) -> None:
        parsed = {
            "inferences": [{
                "kind": "family_link",
                "summary": "Roberta is consistent with Britney's parent.",
                "confidence": 0.8,
                "evidence": "Shared phone, 32-year gap.",
                "people": ["Roberta L Labaume", "Britney Labaume"],
            }],
            "next_tools": [{
                "enricher": "individual_to_tps",
                "target": "Roberta L Labaume",
                "reason": "Confirm her addresses and relatives.",
                "priority": 1,
            }],
        }
        review = PR._sanitize_review(parsed, self.ALLOWED, self.LABELS)
        self.assertEqual(len(review["inferences"]), 1)
        self.assertEqual(len(review["next_tools"]), 1)
        self.assertEqual(review["next_tools"][0]["target_uuid"], "u2")

    def test_hallucinated_enricher_and_target_dropped(self) -> None:
        parsed = {
            "inferences": [],
            "next_tools": [
                {"enricher": "individual_to_magic",
                 "target": "Britney Labaume", "reason": "x"},
                {"enricher": "individual_to_tps",
                 "target": "Nobody Here", "reason": "x"},
            ],
        }
        review = PR._sanitize_review(parsed, self.ALLOWED, self.LABELS)
        self.assertEqual(review["next_tools"], [])

    def test_confidence_clamped_and_people_filtered(self) -> None:
        parsed = {
            "inferences": [{
                "kind": "identity", "summary": "s", "confidence": 7.5,
                "evidence": "", "people": ["Ghost Person"],
            }],
            "next_tools": [],
        }
        review = PR._sanitize_review(parsed, self.ALLOWED, self.LABELS)
        self.assertEqual(review["inferences"][0]["confidence"], 1.0)
        self.assertEqual(review["inferences"][0]["people"], [])



class RerankNextToolsTests(unittest.TestCase):
    """Phasing doctrine re-ranks AI next-tool recommendations."""

    def _graph(self):
        nodes = {
            "p1": {"label": "Britney Marie Labaume", "type": "individual",
                   "props": {"investigation_role": "primary_subject"}},
            "m1": {"label": "Roberta Lee Labaume", "type": "individual",
                   "props": {"investigation_role": "family_member"}},
            "a1": {"label": "Random Associate", "type": "individual",
                   "props": {"investigation_role": "associate"}},
            "ph1": {"label": "+18126914605", "type": "phone", "props": {}},
            "ph2": {"label": "+18125559999", "type": "phone", "props": {}},
        }
        edges = [
            {"source": "m1", "target": "p1", "label": "PARENT_OF",
             "props": {}},
            {"source": "p1", "target": "ph1", "label": "HAS_PHONE",
             "props": {}},
            {"source": "m1", "target": "ph1", "label": "HAS_PHONE",
             "props": {}},
            {"source": "a1", "target": "ph2", "label": "HAS_PHONE",
             "props": {}},
        ]
        return nodes, edges

    def _review(self, tools):
        return {"inferences": [], "next_tools": tools}

    def test_primary_before_family_before_entity(self) -> None:
        nodes, edges = self._graph()
        review = PR._rerank_next_tools(self._review([
            {"enricher": "phone_to_tps", "target": "+18126914605",
             "target_uuid": "ph1", "reason": "who holds it", "priority": 1},
            {"enricher": "individual_to_tps",
             "target": "Roberta Lee Labaume", "target_uuid": "m1",
             "reason": "more on mother", "priority": 1},
            {"enricher": "individual_to_mycase",
             "target": "Britney Marie Labaume", "target_uuid": "p1",
             "reason": "court records", "priority": 3},
        ]), nodes, edges)
        tools = review["next_tools"]
        self.assertEqual(
            [t["enricher"] for t in tools],
            ["individual_to_mycase", "individual_to_tps", "phone_to_tps"],
        )
        self.assertEqual([t["phase"] for t in tools], [1, 2, 3])
        self.assertEqual(
            tools[0]["title"],
            "Enrich Britney Marie Labaume — MyCase court records",
        )
        self.assertEqual(tools[1]["link_strength"], 5)
        self.assertIn("parent of Britney Marie Labaume",
                      tools[1]["link_evidence"])
        self.assertEqual(review["dropped_next_tools"], [])

    def test_zero_link_associate_dropped_with_reason(self) -> None:
        nodes, edges = self._graph()
        review = PR._rerank_next_tools(self._review([
            {"enricher": "individual_to_tps", "target": "Random Associate",
             "target_uuid": "a1", "reason": "look into them",
             "priority": 1},
            {"enricher": "phone_to_tps", "target": "+18125559999",
             "target_uuid": "ph2", "reason": "associate's phone",
             "priority": 1},
        ]), nodes, edges)
        self.assertEqual(review["next_tools"], [])
        dropped = review["dropped_next_tools"]
        self.assertEqual(len(dropped), 2)
        self.assertIn("no links to the primary", dropped[0]["reason"])
        self.assertIn("neither the primary", dropped[1]["reason"])

    def test_strongly_linked_restricted_needs_promotion(self) -> None:
        nodes, edges = self._graph()
        nodes["m1"]["props"]["investigation_role"] = "related_person"
        review = PR._rerank_next_tools(self._review([
            {"enricher": "individual_to_tps",
             "target": "Roberta Lee Labaume", "target_uuid": "m1",
             "reason": "more on mother", "priority": 1},
        ]), nodes, edges)
        self.assertEqual(review["next_tools"], [])
        self.assertIn(
            "promotion to family member",
            review["dropped_next_tools"][0]["reason"],
        )

class WorkflowGuardTests(unittest.TestCase):
    """Prerequisite chaining stops at the depth guard."""

    def setUp(self) -> None:
        self._saved_enrichers = sys.modules.get("flowsint_enrichers")

    def tearDown(self) -> None:
        # Stub registry must not leak into co-run suites.
        if self._saved_enrichers is None:
            sys.modules.pop("flowsint_enrichers", None)
        else:
            sys.modules["flowsint_enrichers"] = self._saved_enrichers

    def test_depth_exhausted_launches_nothing(self) -> None:
        registry = types.ModuleType("flowsint_enrichers")
        registry.ENRICHER_REGISTRY = SimpleNamespace(  # type: ignore[attr-defined]
            enricher_exists=lambda name: True
        )
        sys.modules["flowsint_enrichers"] = registry
        job = SimpleNamespace(
            id=uuid.uuid4(),
            sketch_id=uuid.uuid4(),
            enricher_name="individual_to_photos",
            target_node_uuids=["u1"],
            target_labels=["Britney"],
            created_by=uuid.uuid4(),
            outcome={"workflow": {"depth": PR.MAX_WORKFLOW_DEPTH}},
        )
        outcome = {
            "status": "incomplete",
            "suggested_prerequisites": ["individual_to_tps"],
        }
        record = PR.launch_prerequisite_workflow(
            SimpleNamespace(), job, outcome
        )
        # Track H1: no chain ever launches; the no-launch is
        # recorded and the original pair stays settled.
        self.assertFalse(record["launched"])
        self.assertIn("no-rerun rule", record["reason"])
        self.assertEqual(record["prerequisites"], ["individual_to_tps"])

    def test_no_valid_prerequisites_launches_nothing(self) -> None:
        registry = types.ModuleType("flowsint_enrichers")
        registry.ENRICHER_REGISTRY = SimpleNamespace(  # type: ignore[attr-defined]
            enricher_exists=lambda name: False
        )
        sys.modules["flowsint_enrichers"] = registry
        job = SimpleNamespace(
            id=uuid.uuid4(), sketch_id=uuid.uuid4(),
            enricher_name="individual_to_photos",
            target_node_uuids=["u1"], target_labels=["Britney"],
            created_by=uuid.uuid4(), outcome={},
        )
        outcome = {
            "status": "incomplete",
            "suggested_prerequisites": ["individual_to_nope"],
        }
        record = PR.launch_prerequisite_workflow(
            SimpleNamespace(), job, outcome
        )
        self.assertFalse(record["launched"])
        self.assertIn("no-rerun rule", record["reason"])


class FollowupCancellationTests(unittest.TestCase):
    """Track H1: legacy follow-ups are cancelled, never dispatched."""

    def setUp(self) -> None:
        self._saved_models = sys.modules.get(
            "flowsint_core.core.models"
        )
        services = sys.modules.get("flowsint_core.core.services")
        self._saved_svc_factory = getattr(
            services, "create_enrichment_job_service", None
        )
        jobsvc = sys.modules.get(
            "flowsint_core.core.services.enrichment_job_service"
        )
        self._saved_jobsvc_factory = getattr(
            jobsvc, "create_enrichment_job_service", None
        )
        self._saved_pr_factory = getattr(
            PR, "create_enrichment_job_service", None
        )

    def tearDown(self) -> None:
        # Stub models/factories must not leak into co-run suites
        # (they shadowed the real models module, breaking
        # combined runs with "unknown location" ImportErrors).
        if self._saved_models is None:
            sys.modules.pop("flowsint_core.core.models", None)
        else:
            sys.modules["flowsint_core.core.models"] = (
                self._saved_models
            )
            core = sys.modules.get("flowsint_core.core")
            if core is not None:
                core.models = self._saved_models  # type: ignore[attr-defined]
        services = sys.modules.get("flowsint_core.core.services")
        if services is not None and self._saved_svc_factory:
            services.create_enrichment_job_service = (  # type: ignore[attr-defined]
                self._saved_svc_factory
            )
        jobsvc = sys.modules.get(
            "flowsint_core.core.services.enrichment_job_service"
        )
        if jobsvc is not None and self._saved_jobsvc_factory:
            jobsvc.create_enrichment_job_service = (  # type: ignore[attr-defined]
                self._saved_jobsvc_factory
            )
        if self._saved_pr_factory:
            PR.create_enrichment_job_service = (  # type: ignore[attr-defined]
                self._saved_pr_factory
            )

    def test_queued_legacy_followup_cancelled(self) -> None:
        _FOLLOWUP_ID = uuid.uuid4()
        finished = SimpleNamespace(
            id=uuid.uuid4(),
            sketch_id=uuid.uuid4(),
            enricher_name="individual_to_tps",
            outcome={},
        )
        parent = SimpleNamespace(
            id=uuid.uuid4(),
            sketch_id=finished.sketch_id,
            enricher_name="individual_to_photos",
            status="incomplete",
            outcome={
                "workflow": {
                    "prerequisites_launched": [
                        {"job_id": str(finished.id)}
                    ],
                    "followup_job_id": str(_FOLLOWUP_ID),
                }
            },
        )
        followup = SimpleNamespace(
            id=str(_FOLLOWUP_ID),
            sketch_id=finished.sketch_id,
            enricher_name="individual_to_photos",
            status="queued",
            outcome={},
        )
        cancelled: List[str] = []

        class _Query:
            def filter(self, *a):
                return self

            def order_by(self, *a):
                return self

            def limit(self, *a):
                return self

            def all(self):
                return [parent]

        class _Session:
            def query(self, *a):
                return _Query()

        services = sys.modules["flowsint_core.core.services"]

        models = types.ModuleType("flowsint_core.core.models")

        class _Column:
            def __eq__(self, other):
                return True

            def desc(self):
                return self

        models.EnrichmentJob = SimpleNamespace(  # type: ignore[attr-defined]
            sketch_id=_Column(), created_at=_Column()
        )
        sys.modules["flowsint_core.core.models"] = models

        class _JobService:
            def get_job(self, job_id):
                return followup

            def merge_outcome(self, job_id, payload):
                followup.outcome.update(payload)

            def mark_cancelled(self, job_id, **kwargs):
                cancelled.append(str(job_id))
                followup.status = "cancelled"

        services.create_enrichment_job_service = (  # type: ignore[attr-defined]
            lambda session: _JobService()
        )
        jobsvc = sys.modules[
            "flowsint_core.core.services.enrichment_job_service"
        ]
        jobsvc.create_enrichment_job_service = (  # type: ignore[attr-defined]
            lambda session: _JobService()
        )
        PR.create_enrichment_job_service = (  # type: ignore[attr-defined]
            lambda session: _JobService()
        )
        result = PR.maybe_dispatch_followup(_Session(), finished)
        self.assertFalse(result)
        self.assertEqual(followup.status, "cancelled")
        self.assertTrue(cancelled)


class ValidationTests(unittest.TestCase):
    """Track G: post-enrichment person validation + writes."""

    def _job(self):
        return SimpleNamespace(
            target_node_uuids=["p1"],
            enricher_name="individual_to_tps",
        )

    def test_wrong_person_birth_conflict_flagged(self) -> None:
        before = {"p1": {"full_name": "Farrah L Johnson",
                         "birth_date": "1974-05"}}
        after = {"p1": {"full_name": "Farrah L Johnson",
                        "birth_date": "1995-03"}}
        result = PR.validate_delta(
            self._job(), {"new_nodes": []}, before, after,
            {"p1": "individual"}, {"p1": "Farrah L Johnson"}, [],
        )
        flag = next(f for f in result["flags"]
                    if f["kind"] == "birth_conflict")
        self.assertEqual(flag["status"], "contradicted")
        self.assertEqual(flag["node_uuid"], "p1")

    def test_namesake_risk_flagged(self) -> None:
        before = {"p1": {"full_name": "Farrah L Johnson",
                         "birth_date": "1974-05"}}
        after = {
            "p1": {"full_name": "Farrah L Johnson",
                   "birth_date": "1974-05"},
            "p2": {"full_name": "Farrah E Johnson",
                   "birth_date": "1995-03"},
        }
        result = PR.validate_delta(
            self._job(), {"new_nodes": ["p2"]}, before, after,
            {"p1": "individual", "p2": "individual"},
            {"p1": "Farrah L Johnson", "p2": "Farrah E Johnson"}, [],
        )
        self.assertIn(
            "namesake_risk", {f["kind"] for f in result["flags"]}
        )

    def test_unverified_record_flagged(self) -> None:
        before = {"p1": {"full_name": "Jane Doe"}}
        after = {
            "p1": {"full_name": "Jane Doe"},
            "p2": {"full_name": "Jane Doe",
                   "identity_verification": {"status": "unverified"}},
        }
        result = PR.validate_delta(
            self._job(), {"new_nodes": ["p2"]}, before, after,
            {"p1": "individual", "p2": "individual"},
            {"p1": "Jane Doe", "p2": "Jane Doe"}, [],
        )
        self.assertIn(
            "unverified_record", {f["kind"] for f in result["flags"]}
        )

    def test_significance_extracts_new_phone_and_employer(self) -> None:
        before = {"p1": {"full_name": "Jane Doe"}}
        after = {
            "p1": {"full_name": "Jane Doe", "employer": "Acme"},
            "ph1": {"number": "+18125550123"},
        }
        items = PR.extract_significance(
            self._job(), {"new_nodes": ["ph1"]}, before, after,
            {"p1": "individual", "ph1": "phone"},
            {"p1": "Jane Doe", "ph1": "+18125550123"},
            [("p1", "ph1", "HAS_PHONE")],
        )
        kinds = {i["kind"] for i in items}
        self.assertIn("new_phone", kinds)
        self.assertIn("employer", kinds)
        employer_item = next(i for i in items if i["kind"] == "employer")
        self.assertEqual(
            employer_item["property_update"]["value"], "Acme"
        )

    def test_rerank_drops_ledger_done_recommendation(self) -> None:
        ledger_mod = sys.modules["flowsint_core.core.services.run_ledger"]
        nodes = {"p1": {"label": "Jane Doe", "type": "individual",
                        "props": {"full_name": "Jane Doe",
                                  "investigation_role": "primary_subject"}}}
        entry = ledger_mod.LedgerEntry(
            enricher="individual_to_tps", target_uuid="p1",
            state=ledger_mod.STATE_EXECUTED,
            last_status="succeeded",
            last_run_at="2026-12-01T10:05:00+00:00",
            last_job_id="job-1",
            run_count=1,
        )
        ledger = {("individual_to_tps", "p1"): entry}
        review = {"next_tools": [{
            "enricher": "individual_to_tps", "target_uuid": "p1",
            "target": "Jane Doe", "reason": "find phone",
        }]}
        result = PR._rerank_next_tools(review, nodes, [], ledger, {})
        self.assertEqual(result["next_tools"], [])
        self.assertEqual(len(result["dropped_next_tools"]), 1)
        self.assertIn(
            "Already executed", result["dropped_next_tools"][0]["reason"]
        )
        self.assertIn(
            "never re-run", result["dropped_next_tools"][0]["reason"]
        )

    def test_sanitize_review_keeps_notes_and_updates(self) -> None:
        review = PR._sanitize_review({
            "notes": [{"target": "Jane Doe", "text": "new employer",
                       "evidence": "TPS record"}],
            "property_updates": [
                {"target": "Jane Doe", "field": "employer",
                 "value": "Acme", "evidence": "TPS record"},
                {"target": "Jane Doe", "field": "birth_date",
                 "value": "1990-01-01", "evidence": "guess"},
            ],
            "next_tools": [],
            "inferences": [],
        }, {"individual_to_tps"}, {"p1": "Jane Doe"})
        self.assertEqual(len(review["notes"]), 1)
        self.assertEqual(review["notes"][0]["target_uuid"], "p1")
        # birth_date is not AI-updatable: dropped by allowlist.
        self.assertEqual(len(review["property_updates"]), 1)
        self.assertEqual(review["property_updates"][0]["field"], "employer")


class NoPerRunAnalysisTests(unittest.TestCase):
    """Track I5: a run creates no Analysis, duties still happen.

    Mat (2026-12-07): "Creating an analysis for each enricher run
    is not helpful and should be removed." The review must still
    validate the person, write notes + allowlisted property
    updates with provenance, record Activity, and derive next
    steps. Explicit Create Analysis (analysis_generation) is a
    separate path, covered by test_analysis_generation.py.
    """

    def setUp(self) -> None:
        self._saved = {
            name: getattr(PR, name)
            for name in (
                "create_graph_service", "_llm_review",
                "create_enrichment_job_service", "create_audit_service",
                "record_activity",
            )
        }
        self._saved_enrichers = sys.modules.get("flowsint_enrichers")
        self._saved_analysis_svc = sys.modules.get(
            "flowsint_core.core.services.analysis_service"
        )

        self.node_writes: List[Any] = []
        self.outcomes: List[Any] = []
        self.audits: List[Any] = []
        self.activities: List[Any] = []
        self.analyses_created: List[Any] = []

        nodes = [
            SimpleNamespace(
                uuid="p1", id="e-p1", nodeLabel="Jane Doe",
                nodeType="individual",
                properties={
                    "full_name": "Jane Doe", "birth_date": "1995-03",
                    "employer": "Acme",
                    "investigation_role": "primary_subject",
                },
                nodeMetadata=None,
            ),
            SimpleNamespace(
                uuid="ph1", id="e-ph1", nodeLabel="+18125550123",
                nodeType="phone",
                properties={"number": "+18125550123"},
                nodeMetadata=None,
            ),
        ]
        edges = [
            SimpleNamespace(
                id="e1", source="e-p1", target="e-ph1",
                label="HAS_PHONE", properties={},
            )
        ]
        graph = SimpleNamespace(nodes=nodes, edges=edges)
        test_case = self

        class _GraphService:
            """Fake graph service recording node writes."""

            def get_sketch_graph(self) -> Any:
                """Return the fake post-run graph."""
                return graph

            def update_node(self, element_id: Any, updates: Any) -> None:
                """Record one node write."""
                test_case.node_writes.append((element_id, updates))

        PR.create_graph_service = (  # type: ignore[attr-defined]
            lambda sketch_id, enable_batching=False: _GraphService()
        )
        PR._llm_review = lambda facts: {  # type: ignore[attr-defined]
            "inferences": [{
                "kind": "identity", "summary": "Phone fits the subject.",
                "confidence": 0.7, "evidence": "New HAS_PHONE edge.",
                "people": ["Jane Doe"],
            }],
            "next_tools": [{
                "enricher": "individual_to_photos", "target": "Jane Doe",
                "reason": "Collect a verified photo.", "priority": 1,
            }],
            "notes": [{
                "target": "Jane Doe", "text": "Employer Acme noted.",
                "evidence": "TPS record",
            }],
            "property_updates": [{
                "target": "Jane Doe", "field": "occupation",
                "value": "Welder", "evidence": "TPS record",
            }],
        }
        PR.create_enrichment_job_service = (  # type: ignore[attr-defined]
            lambda session: SimpleNamespace(
                merge_outcome=lambda job_id, payload: self.outcomes.append(
                    (job_id, payload)
                )
            )
        )
        PR.create_audit_service = (  # type: ignore[attr-defined]
            lambda session: SimpleNamespace(
                record=lambda **kw: self.audits.append(kw)
            )
        )
        PR.record_activity = (  # type: ignore[attr-defined]
            lambda *a, **kw: self.activities.append((a, kw))
        )

        registry = types.ModuleType("flowsint_enrichers")
        registry.ENRICHER_REGISTRY = SimpleNamespace(  # type: ignore[attr-defined]
            list=lambda: [
                {"name": "individual_to_tps"},
                {"name": "individual_to_photos"},
            ]
        )
        sys.modules["flowsint_enrichers"] = registry

        analysis_svc = types.ModuleType(
            "flowsint_core.core.services.analysis_service"
        )
        analysis_svc.create_analysis_service = (  # type: ignore[attr-defined]
            lambda session: SimpleNamespace(
                create=lambda **kw: (
                    self.analyses_created.append(kw)
                    or SimpleNamespace(id=uuid.uuid4())
                )
            )
        )
        sys.modules["flowsint_core.core.services.analysis_service"] = (
            analysis_svc
        )

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            setattr(PR, name, value)
        if self._saved_enrichers is None:
            sys.modules.pop("flowsint_enrichers", None)
        else:
            sys.modules["flowsint_enrichers"] = self._saved_enrichers
        if self._saved_analysis_svc is None:
            sys.modules.pop(
                "flowsint_core.core.services.analysis_service", None
            )
        else:
            sys.modules["flowsint_core.core.services.analysis_service"] = (
                self._saved_analysis_svc
            )

    def test_run_creates_no_analysis_but_writes_everything_else(self) -> None:
        job = SimpleNamespace(
            id=uuid.uuid4(), sketch_id=uuid.uuid4(),
            enricher_name="individual_to_tps",
            target_node_uuids=["p1"], target_labels=["Jane Doe"],
            created_by=uuid.uuid4(),
        )
        before = {
            "p1": {
                "full_name": "Jane Doe", "birth_date": "1974-05",
                "investigation_role": "primary_subject",
            }
        }
        after = {
            "p1": {
                "full_name": "Jane Doe", "birth_date": "1995-03",
                "employer": "Acme",
                "investigation_role": "primary_subject",
            },
            "ph1": {"number": "+18125550123"},
        }
        record = PR.review_enrichment_delta(
            SimpleNamespace(get=lambda *a: None), job,
            before, after, {}, {"e1": ("p1", "ph1", "HAS_PHONE")},
        )

        self.assertIsNotNone(record)
        # No Analysis document, and the builder is gone for good.
        self.assertEqual(self.analyses_created, [])
        self.assertFalse(hasattr(PR, "_analysis_content"))
        self.assertIs(record["analysis_created"], False)
        self.assertIsNone(record["analysis_id"])

        # Duty 1: person validation flags the wrong-person risk.
        self.assertGreaterEqual(record["validation"]["flags_applied"], 1)
        flag_kinds = {f["kind"] for f in record["validation"]["flags"]}
        self.assertIn("birth_conflict", flag_kinds)
        flagged = [
            updates["nodeProperties"]
            for _eid, updates in self.node_writes
            if updates.get("nodeProperties", {}).get("attribution_status")
            == "contradicted"
        ]
        self.assertTrue(flagged)

        # Duty 2: notes + allowlisted property updates with provenance.
        self.assertGreaterEqual(record["notes_written"], 2)
        applied_fields = {u["field"] for u in record["property_updates"]}
        self.assertIn("occupation", applied_fields)
        self.assertIn("phones", applied_fields)
        noted = [
            updates for _eid, updates in self.node_writes
            if "ai_notes" in updates.get("nodeProperties", {})
        ]
        self.assertTrue(noted)
        provenanced = [
            updates for _eid, updates in self.node_writes
            if "ai_property_updates" in updates.get("nodeProperties", {})
        ]
        self.assertTrue(provenanced)

        # Duty 3: next steps derived and persisted on the job outcome.
        self.assertEqual(
            [t["enricher"] for t in record["next_tools"]],
            ["individual_to_photos"],
        )
        self.assertEqual(record["next_tools"][0]["phase"], 1)
        self.assertEqual(len(self.outcomes), 1)
        self.assertIs(self.outcomes[0][1]["ai_review"], record)

        # Audit + Activity still record the review, analysis-free.
        self.assertEqual(len(self.audits), 1)
        self.assertEqual(self.audits[0]["action"], "enrichment.ai_review")
        self.assertIs(self.audits[0]["details"]["analysis_created"], False)
        self.assertEqual(len(self.activities), 1)
        _args, activity_kw = self.activities[0]
        self.assertIs(activity_kw["meta"]["analysis_created"], False)
        self.assertGreaterEqual(activity_kw["meta"]["notes_written"], 2)


if __name__ == "__main__":
    unittest.main()
