"""Tests for the INCOMPLETE enrichment-job outcome.

Covers ``EnrichmentJobService.mark_incomplete`` (status, stored
outcome, error left null, audit event) against the real enums /
models / job-service modules with in-memory repository doubles,
and the Celery task wrapper's routing: an enricher ``_job_outcome``
of ``{"status": "incomplete"}`` closes the job via
``mark_incomplete`` while graph-diff observations are still
recorded; anything else closes via ``mark_succeeded``.

Run: python -m pytest tests/test_job_outcome.py -q
"""
from __future__ import annotations

import importlib.util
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
TASKS = CORE.parent / "tasks"


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _package(name: str) -> types.ModuleType:
    """Install an empty package module and return it."""
    pkg = types.ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = pkg
    return pkg


class _AuditRecorder:
    """AuditService double recording record() calls."""

    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def record(self, **kwargs: Any) -> None:
        self.records.append(kwargs)


class _BaseService:
    """BaseService double: commit/refresh/permission are no-ops."""

    def __init__(self, db: Any, **_kwargs: Any) -> None:
        self._db = db

    def _commit(self) -> None:
        pass

    def _refresh(self, _obj: Any) -> None:
        pass

    def _check_permission(self, *_args: Any, **_kwargs: Any) -> None:
        pass


class _FakeJobRepo:
    """In-memory EnrichmentJobRepository double (shared store).

    The store is class-level so the no-rerun guard's fresh
    repository instance sees the jobs the service created.
    """

    _shared_jobs: Dict[uuid.UUID, Any] = {}

    def __init__(self, status_enum: Any = None) -> None:
        self._status_enum = status_enum
        self.jobs = _FakeJobRepo._shared_jobs

    @classmethod
    def reset(cls) -> None:
        cls._shared_jobs.clear()

    def add(self, job: Any) -> None:
        if getattr(job, "id", None) is None:
            job.id = uuid.uuid4()
        self.jobs[job.id] = job

    def get_by_id(self, job_id: uuid.UUID) -> Optional[Any]:
        return self.jobs.get(job_id)

    def get_by_celery_task(self, task_id: str) -> Optional[Any]:
        for job in self.jobs.values():
            if job.celery_task_id == task_id:
                return job
        return None

    def get_by_sketch(self, sketch_id: uuid.UUID, limit: int = 100) -> List[Any]:
        return [j for j in self.jobs.values() if j.sketch_id == sketch_id][:limit]

    def find_active_duplicate(
        self, sketch_id: uuid.UUID, enricher_name: str, targets: List[str]
    ) -> Optional[Any]:
        active = (self._status_enum.QUEUED, self._status_enum.RUNNING)
        for job in self.jobs.values():
            if (
                job.sketch_id == sketch_id
                and job.enricher_name == enricher_name
                and job.status in active
                and set(job.target_node_uuids or []) == set(targets or [])
            ):
                return job
        return None


class _FakeSketchRepo:
    """SketchRepository double returning a fixed sketch."""

    def get_by_id(self, sketch_id: uuid.UUID) -> Any:
        return SimpleNamespace(id=sketch_id, investigation_id=uuid.uuid4())


def _install_job_service_stubs() -> types.ModuleType:
    """Load real enums/models/job-service with stubbed neighbors."""
    _package("flowsint_core")
    _package("flowsint_core.core")
    _package("flowsint_core.core.services")
    _package("flowsint_core.core.repositories")
    _package("flowsint_core.core.graph")

    enums = _load_module("flowsint_core.core.enums", CORE / "enums.py")

    core_types = types.ModuleType("flowsint_core.core.types")
    core_types.Role = type("Role", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.types"] = core_types

    models = _load_module("flowsint_core.core.models", CORE / "models.py")

    repos = sys.modules["flowsint_core.core.repositories"]
    repos.EnrichmentJobRepository = _FakeJobRepo  # type: ignore[attr-defined]
    repos.SketchRepository = _FakeSketchRepo  # type: ignore[attr-defined]

    base = types.ModuleType("flowsint_core.core.services.base")
    base.BaseService = _BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    exceptions.NotFoundError = type("NotFoundError", (Exception,), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    audit = types.ModuleType("flowsint_core.core.services.audit_service")
    audit.AuditService = _AuditRecorder  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    activity = types.ModuleType(
        "flowsint_core.core.services.activity_service"
    )
    activity.record_activity = lambda *a, **kw: None  # type: ignore[attr-defined]
    activity.clear_stop_flag = lambda *a, **kw: None  # type: ignore[attr-defined]
    activity.is_stop_requested = lambda *a, **kw: False  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    graph_types = types.ModuleType("flowsint_core.core.graph.types")
    graph_types.node_props_dict = (  # type: ignore[attr-defined]
        lambda node: dict(getattr(node, "nodeProperties", {}) or {})
    )
    sys.modules["flowsint_core.core.graph.types"] = graph_types

    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.create_graph_service = (  # type: ignore[attr-defined]
        lambda sketch_id=None, **kw: SimpleNamespace(
            get_sketch_graph=lambda: SimpleNamespace(nodes=[])
        )
    )

    # No-rerun guard (Track H1): real ledger + guard modules.
    _load_module(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    _load_module(
        "flowsint_core.core.services.execution_guard",
        CORE / "services" / "execution_guard.py",
    )

    service = _load_module(
        "flowsint_core.core.services.enrichment_job_service",
        CORE / "services" / "enrichment_job_service.py",
    )
    service._test_enums = enums  # type: ignore[attr-defined]
    service._test_models = models  # type: ignore[attr-defined]
    return service


job_service_module = _install_job_service_stubs()
EnrichmentJobStatus = job_service_module._test_enums.EnrichmentJobStatus


def _make_service() -> Any:
    """Build an EnrichmentJobService wired to fakes."""
    # Combined-suite harness isolation: another test module's
    # loader may have replaced the repositories stub after this
    # module installed its doubles at import time. The guard's
    # lazy ``from ..repositories import EnrichmentJobRepository``
    # must still resolve to the fake.
    repos = sys.modules.get("flowsint_core.core.repositories")
    if repos is not None:
        repos.EnrichmentJobRepository = _FakeJobRepo  # type: ignore[attr-defined]
    graph_pkg = sys.modules.get("flowsint_core.core.graph")
    if graph_pkg is not None:
        graph_pkg.create_graph_service = (  # type: ignore[attr-defined]
            lambda sketch_id=None, **kw: SimpleNamespace(
                get_sketch_graph=lambda: SimpleNamespace(nodes=[])
            )
        )
    _FakeJobRepo.reset()
    audit = _AuditRecorder()
    service = job_service_module.EnrichmentJobService(
        db=None,
        job_repo=_FakeJobRepo(EnrichmentJobStatus),
        sketch_repo=_FakeSketchRepo(),
        audit_service=audit,
    )
    service._test_audit = audit
    return service


OUTCOME = {
    "status": "incomplete",
    "reason": "photo sources not yet checkable: gravatar (no email addresses known yet)",
    "sources_checked": ["graph_photos"],
    "sources_unchecked": [
        {"source": "gravatar", "reason": "no email addresses known yet"}
    ],
    "suggested_prerequisites": ["individual_to_tps", "individual_to_thatsthem"],
    "subjects": [{"subject": "Jane Doe"}],
}


class MarkIncompleteTests(unittest.TestCase):
    """mark_incomplete stores outcome and closes the job cleanly."""

    def test_mark_incomplete_stores_outcome(self) -> None:
        service = _make_service()
        sketch_id = uuid.uuid4()
        job = service.create_job(
            sketch_id, "individual_to_photos", ["node-uuid-1"],
            target_labels=["Jane Doe"],
        )
        service.attach_task(job.id, "task-123")
        service.mark_running("task-123", nodes_before=10, edges_before=9)

        closed = service.mark_incomplete(
            "task-123", OUTCOME,
            records_returned=1, nodes_after=11, edges_after=10,
        )
        self.assertIsNotNone(closed)
        self.assertEqual(closed.status, EnrichmentJobStatus.INCOMPLETE)
        self.assertEqual(closed.status.value, "incomplete")
        self.assertEqual(closed.outcome, OUTCOME)
        self.assertIsNone(closed.error)
        self.assertIsNotNone(closed.completed_at)
        self.assertEqual(closed.records_returned, 1)
        self.assertEqual(closed.nodes_after, 11)

        actions = [r["action"] for r in service._test_audit.records]
        self.assertIn("enrichment.job_incomplete", actions)
        incomplete_record = next(
            r for r in service._test_audit.records
            if r["action"] == "enrichment.job_incomplete"
        )
        self.assertEqual(
            incomplete_record["details"]["suggested_prerequisites"],
            ["individual_to_tps", "individual_to_thatsthem"],
        )

    def test_mark_incomplete_unknown_task_returns_none(self) -> None:
        service = _make_service()
        self.assertIsNone(service.mark_incomplete("nope", OUTCOME))

    def test_incomplete_job_blocks_relaunch(self) -> None:
        # No-rerun rule (Track H1): an incomplete job settles
        # the pair; create_job refuses with already_executed.
        service = _make_service()
        sketch_id = uuid.uuid4()
        job = service.create_job(
            sketch_id, "individual_to_photos", ["node-uuid-1"]
        )
        service.attach_task(job.id, "task-123")
        service.mark_incomplete("task-123", OUTCOME)
        guard = sys.modules["flowsint_core.core.services.execution_guard"]
        with self.assertRaises(guard.AlreadyExecutedError) as ctx:
            service.create_job(
                sketch_id, "individual_to_photos", ["node-uuid-1"]
            )
        self.assertEqual(ctx.exception.payload["status"], "already_executed")
        self.assertEqual(ctx.exception.payload["last_status"], "incomplete")
        self.assertFalse(ctx.exception.payload["retryable"])

    def test_failed_job_retry_via_retry_of(self) -> None:
        service = _make_service()
        sketch_id = uuid.uuid4()
        job = service.create_job(
            sketch_id, "individual_to_tps", ["node-uuid-1"]
        )
        service.attach_task(job.id, "task-123")
        service.mark_failed("task-123", "boom")
        retried = service.create_job(
            sketch_id, "individual_to_tps", ["node-uuid-1"],
            retry_of=job.id,
        )
        self.assertNotEqual(retried.id, job.id)
        # The pair stays settled for ordinary launches.
        guard = sys.modules["flowsint_core.core.services.execution_guard"]
        with self.assertRaises(guard.AlreadyExecutedError):
            service.create_job(
                sketch_id, "individual_to_tps", ["node-uuid-1"]
            )

    def test_non_failed_retry_refused(self) -> None:
        service = _make_service()
        sketch_id = uuid.uuid4()
        job = service.create_job(
            sketch_id, "individual_to_tps", ["node-uuid-1"]
        )
        service.attach_task(job.id, "task-123")
        service.mark_succeeded("task-123", records_returned=1)
        guard = sys.modules["flowsint_core.core.services.execution_guard"]
        with self.assertRaises(guard.RetryNotAllowedError):
            service.create_job(
                sketch_id, "individual_to_tps", ["node-uuid-1"],
                retry_of=job.id,
            )

    def test_mark_succeeded_unchanged(self) -> None:
        service = _make_service()
        job = service.create_job(uuid.uuid4(), "individual_to_tps", ["n1"])
        service.attach_task(job.id, "task-9")
        closed = service.mark_succeeded("task-9", records_returned=3)
        self.assertEqual(closed.status, EnrichmentJobStatus.SUCCEEDED)
        self.assertIsNone(closed.outcome)


class _JobServiceRecorder:
    """Job-service double recording finalize routing."""

    def __init__(self) -> None:
        self.calls: List[Any] = []
        self.merged: List[Any] = []
        self._job_obj: Any = None

    def _job(self, status: Any = None) -> Any:
        if self._job_obj is None:
            self._job_obj = SimpleNamespace(
                id=uuid.uuid4(), target_labels=["Jane Doe"],
                target_node_uuids=["node-uuid-1"],
                status=EnrichmentJobStatus.RUNNING,
            )
        if status is not None:
            self._job_obj.status = status
        return self._job_obj

    def mark_succeeded(self, task_id: str, **kwargs: Any) -> Any:
        self.calls.append(("succeeded", task_id, kwargs))
        return self._job(EnrichmentJobStatus.SUCCEEDED)

    def mark_incomplete(
        self, task_id: str, outcome: Dict[str, Any], **kwargs: Any
    ) -> Any:
        self.calls.append(("incomplete", task_id, outcome, kwargs))
        return self._job(EnrichmentJobStatus.INCOMPLETE)

    def mark_failed(self, task_id: str, error: str) -> Any:
        self.calls.append(("failed", task_id, error))
        return self._job(EnrichmentJobStatus.FAILED)

    def merge_outcome(self, job_id: Any, patch: Dict[str, Any]) -> Any:
        self.merged.append((job_id, patch))
        return None


class _EvidenceRecorder:
    """Evidence-service double recording run-evidence writes."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def create_run_evidence(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append({
            "sketch_id": args[0],
            "job_id": args[1],
            "enricher": args[2],
            "target_labels": args[3],
            "target_uuids": args[4],
            **kwargs,
        })
        return SimpleNamespace(id=uuid.uuid4())


class _ObservationRecorder:
    """Observation-service double recording graph diffs."""

    def __init__(self) -> None:
        self.diffs: List[Dict[str, Any]] = []

    def record_graph_diff(self, sketch_id: Any, before: Any, after: Any,
                          enrichment_job_id: Any = None,
                          evidence_id: Any = None) -> None:
        self.diffs.append({
            "sketch_id": sketch_id,
            "enrichment_job_id": enrichment_job_id,
            "evidence_id": evidence_id,
        })


def _install_task_stubs() -> Dict[str, Any]:
    """Load tasks/enricher.py with stubbed Celery/services."""
    # Other test files install their own flowsint_core.core.enums
    # stub; reload the real one so EventLevel etc. resolve.
    _load_module("flowsint_core.core.enums", CORE / "enums.py")
    _load_module("flowsint_core.core.models", CORE / "models.py")

    celery_mod = types.ModuleType("celery")
    celery_mod.states = SimpleNamespace(FAILURE="FAILURE")  # type: ignore[attr-defined]
    sys.modules["celery"] = celery_mod

    enrichers_pkg = types.ModuleType("flowsint_enrichers")
    enrichers_pkg.ENRICHER_REGISTRY = SimpleNamespace()  # type: ignore[attr-defined]
    enrichers_pkg.load_all_enrichers = lambda: None  # type: ignore[attr-defined]
    sys.modules["flowsint_enrichers"] = enrichers_pkg

    _package("flowsint_core.tasks")
    _package("flowsint_core.templates")

    utils = types.ModuleType("flowsint_core.utils")
    utils.to_json_serializable = lambda value: value  # type: ignore[attr-defined]
    sys.modules["flowsint_core.utils"] = utils

    celery_core = types.ModuleType("flowsint_core.core.celery")

    class _CeleryStub:
        def task(self, **_kwargs: Any) -> Any:
            return lambda func: func

    celery_core.celery = _CeleryStub()  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.celery"] = celery_core

    _load_module(
        "flowsint_core.core.graph.types", CORE / "graph" / "types.py"
    )
    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.create_graph_service = lambda **_kw: SimpleNamespace(  # type: ignore[attr-defined]
        get_sketch_graph=lambda: SimpleNamespace(
            nodes=list(CURRENT_GRAPH_NODES), edges=[]
        )
    )

    logger_mod = types.ModuleType("flowsint_core.core.logger")

    class _Logger:
        @staticmethod
        def error(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def info(*_a: Any, **_k: Any) -> None:
            pass

    logger_mod.Logger = _Logger  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.logger"] = logger_mod

    postgre = types.ModuleType("flowsint_core.core.postgre_db")
    postgre.SessionLocal = lambda: None  # type: ignore[attr-defined]
    postgre.get_db = lambda: iter([None])  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.postgre_db"] = postgre

    job_recorder = _JobServiceRecorder()
    observation_recorder = _ObservationRecorder()
    evidence_recorder = _EvidenceRecorder()
    services = types.ModuleType("flowsint_core.core.services")
    services.create_enrichment_job_service = lambda _s: job_recorder  # type: ignore[attr-defined]
    services.create_observation_service = lambda _s: observation_recorder  # type: ignore[attr-defined]
    services.create_evidence_service = lambda _s: evidence_recorder  # type: ignore[attr-defined]
    services.create_enricher_template_service = lambda _s: SimpleNamespace()  # type: ignore[attr-defined]
    services.create_vault_service = lambda _s: SimpleNamespace()  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services"] = services

    template_enricher = types.ModuleType("flowsint_core.core.template_enricher")
    template_enricher.TemplateEnricher = type("TemplateEnricher", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.template_enricher"] = template_enricher

    templates_types = types.ModuleType("flowsint_core.templates.types")
    templates_types.Template = type("Template", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.templates.types"] = templates_types

    module = _load_module(
        "flowsint_core.tasks.enricher", TASKS / "enricher.py"
    )
    return {
        "module": module,
        "jobs": job_recorder,
        "observations": observation_recorder,
        "evidence": evidence_recorder,
    }


CURRENT_GRAPH_NODES: List[Any] = []


def _graph_node(node_uuid: str, props: Dict[str, Any]) -> Any:
    return SimpleNamespace(
        uuid=node_uuid,
        id=f"4:{node_uuid}:0",
        nodeLabel="Jane Doe",
        nodeType="individual",
        nodeProperties=dict(props),
    )


class FinalizeRoutingTests(unittest.TestCase):
    """_finalize_job routes outcomes and always writes run evidence."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.handles = _install_task_stubs()

    def setUp(self) -> None:
        self.handles["jobs"].calls.clear()
        self.handles["jobs"].merged.clear()
        self.handles["jobs"]._job_obj = None
        self.handles["observations"].diffs.clear()
        self.handles["evidence"].calls.clear()
        CURRENT_GRAPH_NODES.clear()

    def _finalize(self, outcome: Any, before: Any = None,
                  payload: Any = None) -> None:
        self.handles["module"]._finalize_job(
            session=None,
            task_id="task-1",
            sketch_id=str(uuid.uuid4()),
            owner_id=None,
            enricher_name="individual_to_photos",
            results=[{"full_name": "Jane Doe"}],
            before=before if before is not None else {},
            counts_before=(0, 0),
            outcome=outcome,
            enricher_payload=payload,
        )

    def test_incomplete_outcome_routes_to_mark_incomplete(self) -> None:
        self._finalize(dict(OUTCOME))
        calls = self.handles["jobs"].calls
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "incomplete")
        self.assertEqual(calls[0][2]["status"], "incomplete")
        # Graph-diff observations are still recorded for partial runs.
        self.assertEqual(len(self.handles["observations"].diffs), 1)

    def test_no_outcome_routes_to_mark_succeeded(self) -> None:
        self._finalize(None)
        calls = self.handles["jobs"].calls
        self.assertEqual([c[0] for c in calls], ["succeeded"])

    def test_non_incomplete_outcome_routes_to_mark_succeeded(self) -> None:
        self._finalize({"status": "complete", "reason": "all checked"})
        calls = self.handles["jobs"].calls
        self.assertEqual([c[0] for c in calls], ["succeeded"])

    def test_failed_outcome_routes_to_mark_failed(self) -> None:
        # E2: a crashed enricher is FAILED + retryable, never a
        # silent success, and still leaves attempt evidence.
        self._finalize({
            "status": "failed",
            "error": "RuntimeError: chrome exploded",
            "sources_checked": ["truepeoplesearch"],
        })
        calls = self.handles["jobs"].calls
        self.assertEqual([c[0] for c in calls], ["failed"])
        self.assertIn("chrome exploded", calls[0][2])
        evidence = self.handles["evidence"].calls
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["status"], "failed")
        self.assertIn("chrome exploded", evidence[0]["outcome"]["error"])

    def test_evidence_written_when_graph_unchanged(self) -> None:
        # E1: a no-match run that changed nothing still leaves
        # run evidence documenting what was checked.
        CURRENT_GRAPH_NODES.append(
            _graph_node("node-uuid-1", {"full_name": "Jane Doe"})
        )
        self._finalize(
            None,
            before={"node-uuid-1": {"full_name": "Jane Doe"}},
            payload={"sources_checked": ["truepeoplesearch"]},
        )
        evidence = self.handles["evidence"].calls
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["status"], "succeeded")
        self.assertEqual(evidence[0]["created_node_uuids"], [])
        self.assertEqual(evidence[0]["changed_node_uuids"], [])
        self.assertEqual(
            evidence[0]["outcome"]["sources_checked"],
            ["truepeoplesearch"],
        )

    def test_evidence_receives_created_and_changed_ids(self) -> None:
        # E3: the graph delta reaches evidence so created and
        # updated nodes link to the run.
        CURRENT_GRAPH_NODES.extend([
            _graph_node("node-uuid-1", {
                "full_name": "Jane Doe",
                "source_url": "https://example.invalid/tps",
            }),
            _graph_node("phone-uuid", {"source": "truepeoplesearch"}),
        ])
        self._finalize(
            None,
            before={"node-uuid-1": {"full_name": "Jane Doe"}},
        )
        evidence = self.handles["evidence"].calls
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["created_node_uuids"], ["phone-uuid"])
        self.assertEqual(evidence[0]["changed_node_uuids"], ["node-uuid-1"])
        # The recorded graph delta matches what evidence linked.
        delta = next(
            patch["graph_delta"]
            for _job_id, patch in self.handles["jobs"].merged
            if "graph_delta" in patch
        )
        self.assertEqual(delta["created_node_ids"], ["phone-uuid"])
        self.assertEqual(delta["changed_node_ids"], ["node-uuid-1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
