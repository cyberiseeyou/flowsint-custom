"""Task-level tests for automatic run evidence (Track I3).

Drives the real ``Enricher.execute`` + Celery ``_finalize_job``
path with fake enrichers modeled on the live ones:

- TPS verified: evidence carries the search URL, gate
  scorecard, and collected_at; created nodes are linked.
- TPS no-match: the graph does not change, yet evidence
  exists and the job closes INCOMPLETE (E1 regression).
- MyCase-style court enricher: case detail URL + gate land
  on the evidence outcome.
- Phone-validator negative: a negative finding is a
  succeeded run with evidence, not a crash.
- Failing enricher (scan raises): job closes FAILED with
  attempt evidence naming the error and sources tried
  (E2/E6 regressions).
- Gate-blocked run: attempt evidence records the input gate.
- Cancelled pre-run: a cancelled attempt is recorded.

Services are recording doubles; the evidence outcome merge
(combine/extract helpers) is the real implementation.

Run: python -m pytest tests/test_run_evidence.py -q
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)
TASKS = CORE.parent / "tasks"

SKETCH_ID = str(uuid.uuid4())
SCAN_ID = str(uuid.uuid4())
PRIMARY_UUID = "11111111-1111-1111-1111-111111111111"
PHONE_UUID = "22222222-2222-2222-2222-222222222222"
RECORD_UUID = "33333333-3333-3333-3333-333333333333"
CASE_UUID = "44444444-4444-4444-4444-444444444444"
STAMP = "2026-12-02T10:05:00+00:00"
TPS_URL = "https://www.truepeoplesearch.com/results?name=Jane+Doe"
CASE_URL = "https://public.courts.in.gov/mycase/Case/84D01-2209-DN-005902"
THISNUMBER_URL = "https://www.thisnumber.com/812-555-0100"
GATE = {
    "verdict": "verified",
    "score": 0.91,
    "matched": ["name", "city"],
    "contradicted": [],
    "unchecked": [],
}


def _load_module(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _package(name: str) -> types.ModuleType:
    pkg = types.ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = pkg
    return pkg


# --- controllable graph -------------------------------------------------

CURRENT: Dict[str, List[Any]] = {"nodes": [], "edges": []}


def _node(node_uuid: str, label: str, node_type: str,
          props: Optional[Dict[str, Any]] = None) -> Any:
    return SimpleNamespace(
        uuid=node_uuid,
        id=f"4:{node_uuid}:0",
        nodeLabel=label,
        nodeType=node_type,
        nodeProperties=dict(props or {}),
    )


class _FakeGraphService:
    def flush(self) -> None:
        pass

    def get_sketch_graph(self) -> Any:
        return SimpleNamespace(
            nodes=list(CURRENT["nodes"]), edges=list(CURRENT["edges"])
        )


# --- recording service doubles -------------------------------------------

JOB_STORE: Dict[str, Any] = {}


class _JobRecorder:
    def __init__(self, status_enum: Any) -> None:
        self._status = status_enum
        self.calls: List[Any] = []
        self.merged: List[Any] = []

    def _close(self, task_id: str, status: Any) -> Any:
        job = JOB_STORE[task_id]
        job.status = status
        return job

    def mark_succeeded(self, task_id: str, **kwargs: Any) -> Any:
        self.calls.append(("succeeded", task_id, kwargs))
        return self._close(task_id, self._status.SUCCEEDED)

    def mark_incomplete(self, task_id: str, outcome: Any, **kwargs: Any) -> Any:
        self.calls.append(("incomplete", task_id, outcome, kwargs))
        return self._close(task_id, self._status.INCOMPLETE)

    def mark_failed(self, task_id: str, error: str) -> Any:
        self.calls.append(("failed", task_id, error))
        job = self._close(task_id, self._status.FAILED)
        job.error = error
        return job

    def merge_outcome(self, job_id: Any, patch: Dict[str, Any]) -> Any:
        self.merged.append((job_id, patch))
        return None


class _EvidenceRecorder:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def create_run_evidence(self, *args: Any, **kwargs: Any) -> Any:
        record = {
            "sketch_id": args[0],
            "job_id": args[1],
            "enricher": args[2],
            "target_labels": args[3],
            "target_uuids": args[4],
            **kwargs,
        }
        self.calls.append(record)
        return SimpleNamespace(id=uuid.uuid4())


class _ObservationRecorder:
    def __init__(self) -> None:
        self.diffs: List[Dict[str, Any]] = []

    def record_graph_diff(self, sketch_id: Any, before: Any, after: Any,
                          enrichment_job_id: Any = None,
                          evidence_id: Any = None) -> None:
        self.diffs.append({
            "enrichment_job_id": enrichment_job_id,
            "evidence_id": evidence_id,
        })


def _install() -> Dict[str, Any]:
    for name in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.services",
        "flowsint_core.core.repositories",
        "flowsint_core.core.graph",
        "flowsint_core.tasks",
        "flowsint_core.templates",
    ):
        _package(name)

    enums = _load_module("flowsint_core.core.enums", CORE / "enums.py")
    types_mod = types.ModuleType("flowsint_core.core.types")

    class _Role:
        OWNER = "owner"
        ADMIN = "admin"
        EDITOR = "editor"
        VIEWER = "viewer"

    types_mod.Role = _Role  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.types"] = types_mod
    _load_module("flowsint_core.core.models", CORE / "models.py")
    _load_module("flowsint_core.core.graph.types", CORE / "graph" / "types.py")
    _load_module(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )

    utils = types.ModuleType("flowsint_core.utils")
    utils.resolve_type = lambda info, schema: "string"  # type: ignore[attr-defined]
    utils.to_json_serializable = lambda value: value  # type: ignore[attr-defined]
    sys.modules["flowsint_core.utils"] = utils

    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.GraphService = _FakeGraphService  # type: ignore[attr-defined]
    graph_pkg.create_graph_service = (  # type: ignore[attr-defined]
        lambda sketch_id=None, **kw: _FakeGraphService()
    )

    logger_mod = types.ModuleType("flowsint_core.core.logger")

    class _Logger:
        @staticmethod
        def info(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def warn(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def error(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def completed(*_a: Any, **_k: Any) -> None:
            pass

    logger_mod.Logger = _Logger  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.logger"] = logger_mod

    vault = types.ModuleType("flowsint_core.core.vault")
    vault.VaultProtocol = object  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.vault"] = vault

    # Real evidence helpers (combine/extract) over stubbed repos.
    repos = sys.modules["flowsint_core.core.repositories"]
    for repo_name in (
        "CollectionRepository",
        "EvidenceRepository",
        "InvestigationRepository",
        "SketchRepository",
    ):
        setattr(repos, repo_name, type(repo_name, (), {}))

    class _FakeJobRepo:
        def __init__(self, _db: Any = None) -> None:
            pass

        def get_by_celery_task(self, task_id: str) -> Any:
            return JOB_STORE.get(task_id)

    repos.EnrichmentJobRepository = _FakeJobRepo  # type: ignore[attr-defined]

    collection_base = types.ModuleType(
        "flowsint_core.core.services.collection_base"
    )

    class _SketchScopedService:
        def __init__(self, db: Any, *_a: Any, **_k: Any) -> None:
            self._db = db

    collection_base.SketchScopedService = _SketchScopedService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.collection_base"] = collection_base

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    for exc_name in ("ConflictError", "NotFoundError", "ValidationError"):
        setattr(exceptions, exc_name, type(exc_name, (Exception,), {}))
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    _load_module(
        "flowsint_core.core.services.evidence_service",
        CORE / "services" / "evidence_service.py",
    )

    activity = types.ModuleType("flowsint_core.core.services.activity_service")
    activity.record_activity = lambda *a, **kw: None  # type: ignore[attr-defined]
    activity.is_stop_requested = lambda *a, **kw: False  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    jobs = _JobRecorder(enums.EnrichmentJobStatus)
    evidence = _EvidenceRecorder()
    observations = _ObservationRecorder()
    services = sys.modules["flowsint_core.core.services"]
    services.create_enrichment_job_service = lambda _s: jobs  # type: ignore[attr-defined]
    services.create_evidence_service = lambda _s: evidence  # type: ignore[attr-defined]
    services.create_observation_service = lambda _s: observations  # type: ignore[attr-defined]
    services.create_enricher_template_service = lambda _s: SimpleNamespace()  # type: ignore[attr-defined]
    services.create_vault_service = lambda _s: SimpleNamespace()  # type: ignore[attr-defined]

    celery_mod = types.ModuleType("celery")
    celery_mod.states = SimpleNamespace(FAILURE="FAILURE")  # type: ignore[attr-defined]
    sys.modules["celery"] = celery_mod

    enrichers_pkg = types.ModuleType("flowsint_enrichers")
    enrichers_pkg.ENRICHER_REGISTRY = SimpleNamespace()  # type: ignore[attr-defined]
    enrichers_pkg.load_all_enrichers = lambda: None  # type: ignore[attr-defined]
    sys.modules["flowsint_enrichers"] = enrichers_pkg

    celery_core = types.ModuleType("flowsint_core.core.celery")

    class _CeleryStub:
        def task(self, **_kwargs: Any) -> Any:
            return lambda func: func

    celery_core.celery = _CeleryStub()  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.celery"] = celery_core

    postgre = types.ModuleType("flowsint_core.core.postgre_db")
    postgre.SessionLocal = lambda: None  # type: ignore[attr-defined]
    postgre.get_db = lambda: iter([None])  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.postgre_db"] = postgre

    template_enricher = types.ModuleType("flowsint_core.core.template_enricher")
    template_enricher.TemplateEnricher = type("TemplateEnricher", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.template_enricher"] = template_enricher

    templates_types = types.ModuleType("flowsint_core.templates.types")
    templates_types.Template = type("Template", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.templates.types"] = templates_types

    enricher_base = _load_module(
        "flowsint_core.core.enricher_base", CORE / "enricher_base.py"
    )
    tasks = _load_module("flowsint_core.tasks.enricher", TASKS / "enricher.py")
    return {
        "enums": enums,
        "enricher_base": enricher_base,
        "tasks": tasks,
        "jobs": jobs,
        "evidence": evidence,
        "observations": observations,
        "job_repo_cls": _FakeJobRepo,
    }


HANDLES = _install()
Enricher = HANDLES["enricher_base"].Enricher
EnrichmentJobStatus = HANDLES["enums"].EnrichmentJobStatus


class Individual(BaseModel):
    """Individual stand-in carrying the gate fields."""

    full_name: Optional[str] = Field(
        None, json_schema_extra={"primary": True}
    )
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    investigation_role: Optional[str] = None
    enrichment_allowed: Optional[Any] = None


class Phone(BaseModel):
    """Phone stand-in."""

    value: str = Field(..., json_schema_extra={"primary": True})
    enrichment_allowed: Optional[Any] = None


PRIMARY_INPUT = {
    "full_name": "Jane Doe",
    "investigation_role": "primary_subject",
    "enrichment_allowed": True,
}


class _FakeBase(Enricher):
    InputType = Individual
    OutputType = Individual

    def __init__(self) -> None:
        super().__init__(sketch_id=SKETCH_ID, scan_id=SCAN_ID)

    @classmethod
    def name(cls) -> str:
        return "fake_enricher"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"


class TpsVerified(_FakeBase):
    """TPS run that verifies the person and writes graph nodes."""

    @classmethod
    def name(cls) -> str:
        return "individual_to_tps"

    async def scan(self, values: List[Any]) -> List[Any]:
        self.record_evidence(
            source_url=TPS_URL,
            sources_checked=["truepeoplesearch"],
            collected_at=STAMP,
            scorecard=dict(GATE),
        )
        # Simulate the graph writes a real enricher performs.
        CURRENT["nodes"] = [
            _node(PRIMARY_UUID, "Jane Doe", "individual", {
                "investigation_role": "primary_subject",
                "source_url": TPS_URL,
                "identity_verification": json.dumps(GATE),
                "collected_at": STAMP,
            }),
            _node(PHONE_UUID, "812-555-0100", "phone", {
                "source": "truepeoplesearch",
                "source_url": TPS_URL,
                "collected_at": STAMP,
            }),
            _node(RECORD_UUID, "TPS search record: Jane Doe", "document", {
                "source": "truepeoplesearch",
                "doc_type": "People Search Record",
                "source_url": TPS_URL,
                "collected_at": STAMP,
            }),
        ]
        return [
            {
                "full_name": "Jane Doe",
                "source_url": TPS_URL,
                "source": "truepeoplesearch",
                "identity_verification": json.dumps(GATE),
                "collected_at": STAMP,
            },
            {
                "value": "812-555-0100",
                "source_url": TPS_URL,
                "source": "truepeoplesearch",
                "collected_at": STAMP,
            },
            {
                "uuid": RECORD_UUID,
                "doc_type": "People Search Record",
                "title": "TPS search record: Jane Doe",
                "source_url": TPS_URL,
                "collected_at": STAMP,
            },
        ]


class TpsNoMatch(_FakeBase):
    """TPS run that checks the source and finds no verified match."""

    @classmethod
    def name(cls) -> str:
        return "individual_to_tps"

    async def scan(self, values: List[Any]) -> List[Any]:
        self.record_evidence(
            source_url=TPS_URL,
            sources_checked=["truepeoplesearch"],
            collected_at=STAMP,
        )
        self._job_outcome = {
            "status": "incomplete",
            "reason": "no verified match for Jane Doe",
            "sources_checked": ["truepeoplesearch"],
            "sources_unchecked": [],
            "suggested_prerequisites": [],
        }
        return []


class MyCaseStyle(_FakeBase):
    """Court-records run stamping case detail URLs."""

    @classmethod
    def name(cls) -> str:
        return "individual_to_mycase"

    async def scan(self, values: List[Any]) -> List[Any]:
        self.record_evidence(
            sources_checked=["indiana_mycase"], collected_at=STAMP
        )
        CURRENT["nodes"] = list(CURRENT["nodes"]) + [
            _node(CASE_UUID, "84D01-2209-DN-005902", "courtcase", {
                "source": "indiana_mycase",
                "source_url": CASE_URL,
                "collected_at": STAMP,
            }),
        ]
        return [
            {
                "case_number": "84D01-2209-DN-005902",
                "source_url": CASE_URL,
                "source": "indiana_mycase",
                "identity_verification": json.dumps(GATE),
                "collected_at": STAMP,
            }
        ]


class PhoneValidatorNegative(_FakeBase):
    """Phone validator: number checked, found invalid."""

    InputType = Phone
    OutputType = Phone

    @classmethod
    def name(cls) -> str:
        return "phone_to_validator"

    @classmethod
    def category(cls) -> str:
        return "Phone"

    @classmethod
    def key(cls) -> str:
        return "value"

    async def scan(self, values: List[Any]) -> List[Any]:
        self.record_evidence(
            source_url=THISNUMBER_URL,
            sources_checked=["thisnumber", "carrier_lookup"],
            sources_unchecked=[
                {"source": "hlr_lookup", "reason": "no key configured"}
            ],
            collected_at=STAMP,
        )
        CURRENT["nodes"] = [
            _node(PHONE_UUID, "812-555-0100", "phone", {
                "valid": False,
                "source": "phone_validator",
                "source_url": THISNUMBER_URL,
                "collected_at": STAMP,
            }),
        ]
        return [
            {
                "value": "812-555-0100",
                "valid": False,
                "source_url": THISNUMBER_URL,
                "source": "phone_validator",
                "collected_at": STAMP,
            }
        ]


class FailingEnricher(_FakeBase):
    """Enricher whose scan crashes mid-run."""

    @classmethod
    def name(cls) -> str:
        return "individual_to_tps"

    async def scan(self, values: List[Any]) -> List[Any]:
        self.record_evidence(sources_checked=["truepeoplesearch"])
        raise RuntimeError("chrome exploded")


class RunEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        # Other test modules overwrite flowsint_core stubs at
        # collection time; tasks.enricher resolves the graph
        # factory at call time, so restore this module's fakes.
        graph_pkg = sys.modules["flowsint_core.core.graph"]
        graph_pkg.GraphService = _FakeGraphService  # type: ignore[attr-defined]
        graph_pkg.create_graph_service = (  # type: ignore[attr-defined]
            lambda sketch_id=None, **kw: _FakeGraphService()
        )
        services = sys.modules["flowsint_core.core.services"]
        services.create_enrichment_job_service = (  # type: ignore[attr-defined]
            lambda _s: HANDLES["jobs"]
        )
        services.create_evidence_service = (  # type: ignore[attr-defined]
            lambda _s: HANDLES["evidence"]
        )
        services.create_observation_service = (  # type: ignore[attr-defined]
            lambda _s: HANDLES["observations"]
        )
        repos = sys.modules["flowsint_core.core.repositories"]
        repos.EnrichmentJobRepository = HANDLES["job_repo_cls"]  # type: ignore[attr-defined]
        HANDLES["jobs"].calls.clear()
        HANDLES["jobs"].merged.clear()
        HANDLES["evidence"].calls.clear()
        HANDLES["observations"].diffs.clear()
        JOB_STORE.clear()
        self.task_id = str(uuid.uuid4())
        self.job = SimpleNamespace(
            id=uuid.uuid4(),
            target_labels=["Jane Doe"],
            target_node_uuids=[PRIMARY_UUID],
            status=EnrichmentJobStatus.RUNNING,
            error=None,
        )
        JOB_STORE[self.task_id] = self.job
        CURRENT["nodes"] = [
            _node(PRIMARY_UUID, "Jane Doe", "individual", {
                "investigation_role": "primary_subject",
            }),
        ]
        CURRENT["edges"] = []

    def _run(self, enricher: Any, values: List[Any]) -> List[Any]:
        tasks = HANDLES["tasks"]
        before, nodes_before, edges_before, edge_map = tasks._graph_snapshot(
            SKETCH_ID
        )
        results = asyncio.run(enricher.execute(values=values))
        tasks._finalize_job(
            session=None,
            task_id=self.task_id,
            sketch_id=SKETCH_ID,
            owner_id=None,
            enricher_name=enricher.name(),
            results=results,
            before=before,
            counts_before=(nodes_before, edges_before),
            outcome=enricher._job_outcome,
            edges_before=edge_map,
            enricher_payload=enricher._evidence_payload,
            scan_id=SCAN_ID,
        )
        return results

    def _evidence(self) -> Dict[str, Any]:
        calls = HANDLES["evidence"].calls
        self.assertEqual(len(calls), 1)
        return calls[0]

    def test_tps_verified_evidence_links_created_nodes(self) -> None:
        enricher = TpsVerified()
        results = self._run(enricher, [dict(PRIMARY_INPUT)])
        self.assertEqual(len(results), 3)
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual(self.job.status, EnrichmentJobStatus.SUCCEEDED)

        evidence = self._evidence()
        self.assertEqual(evidence["status"], "succeeded")
        self.assertEqual(
            set(evidence["created_node_uuids"]), {PHONE_UUID, RECORD_UUID}
        )
        self.assertEqual(evidence["changed_node_uuids"], [PRIMARY_UUID])
        outcome = evidence["outcome"]
        self.assertEqual(outcome["source_url"], TPS_URL)
        self.assertIn("truepeoplesearch", outcome["sources_checked"])
        self.assertEqual(outcome["gate"]["verdict"], "verified")
        self.assertEqual(outcome["gate"]["score"], 0.91)
        self.assertEqual(outcome["collected_at"], STAMP)
        self.assertEqual(outcome["payload_ref"], RECORD_UUID)
        self.assertEqual(outcome["record_document_uuids"], [RECORD_UUID])
        # Observations reference the evidence record.
        self.assertEqual(len(HANDLES["observations"].diffs), 1)
        self.assertIsNotNone(HANDLES["observations"].diffs[0]["evidence_id"])

    def test_tps_no_match_still_leaves_evidence(self) -> None:
        enricher = TpsNoMatch()
        results = self._run(enricher, [dict(PRIMARY_INPUT)])
        self.assertEqual(results, [])
        self.assertEqual(self.job.status, EnrichmentJobStatus.INCOMPLETE)

        evidence = self._evidence()
        self.assertEqual(evidence["status"], "incomplete")
        self.assertEqual(evidence["created_node_uuids"], [])
        self.assertEqual(evidence["changed_node_uuids"], [])
        outcome = evidence["outcome"]
        self.assertEqual(outcome["reason"], "no verified match for Jane Doe")
        self.assertEqual(outcome["source_url"], TPS_URL)
        self.assertEqual(outcome["sources_checked"], ["truepeoplesearch"])
        self.assertEqual(outcome["collected_at"], STAMP)

    def test_mycase_evidence_carries_case_url_and_gate(self) -> None:
        enricher = MyCaseStyle()
        self._run(enricher, [dict(PRIMARY_INPUT)])
        self.assertEqual(self.job.status, EnrichmentJobStatus.SUCCEEDED)
        evidence = self._evidence()
        self.assertEqual(evidence["created_node_uuids"], [CASE_UUID])
        outcome = evidence["outcome"]
        self.assertEqual(outcome["source_url"], CASE_URL)
        self.assertEqual(outcome["gate"]["verdict"], "verified")
        self.assertIn("indiana_mycase", outcome["sources_checked"])

    def test_phone_validator_negative_is_succeeded_with_evidence(self) -> None:
        self.job.target_node_uuids = [PHONE_UUID]
        self.job.target_labels = ["812-555-0100"]
        CURRENT["nodes"] = [
            _node(PHONE_UUID, "812-555-0100", "phone", {}),
        ]
        enricher = PhoneValidatorNegative()
        results = self._run(enricher, [{"value": "812-555-0100"}])
        self.assertEqual(len(results), 1)
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual(self.job.status, EnrichmentJobStatus.SUCCEEDED)

        evidence = self._evidence()
        self.assertEqual(evidence["status"], "succeeded")
        self.assertEqual(evidence["created_node_uuids"], [])
        self.assertEqual(evidence["changed_node_uuids"], [PHONE_UUID])
        outcome = evidence["outcome"]
        self.assertEqual(outcome["source_url"], THISNUMBER_URL)
        self.assertIn("thisnumber", outcome["sources_checked"])
        self.assertIn("phone_validator", outcome["sources_checked"])
        self.assertEqual(
            outcome["sources_unchecked"],
            [{"source": "hlr_lookup", "reason": "no key configured"}],
        )

    def test_failing_enricher_closes_failed_with_attempt_evidence(self) -> None:
        enricher = FailingEnricher()
        results = self._run(enricher, [dict(PRIMARY_INPUT)])
        self.assertEqual(results, [])
        self.assertEqual(enricher._job_outcome["status"], "failed")
        self.assertIn("chrome exploded", enricher._job_outcome["error"])
        self.assertEqual(self.job.status, EnrichmentJobStatus.FAILED)
        self.assertIn("chrome exploded", self.job.error or "")

        evidence = self._evidence()
        self.assertEqual(evidence["status"], "failed")
        outcome = evidence["outcome"]
        self.assertIn("chrome exploded", outcome["error"])
        self.assertEqual(outcome["sources_checked"], ["truepeoplesearch"])
        self.assertIsNotNone(outcome.get("collected_at"))

    def test_gate_blocked_run_records_attempt_evidence(self) -> None:
        enricher = TpsVerified()
        results = self._run(enricher, [{"full_name": "Jane Doe"}])
        self.assertEqual(results, [])
        self.assertEqual(enricher._job_outcome["status"], "incomplete")
        self.assertEqual(self.job.status, EnrichmentJobStatus.INCOMPLETE)

        evidence = self._evidence()
        self.assertEqual(evidence["status"], "incomplete")
        self.assertEqual(evidence["outcome"]["input_gate"]["gate_blocked"], 1)
        self.assertIn("investigation-role gate", evidence["outcome"]["reason"])

    def test_failure_helper_records_delta_and_evidence(self) -> None:
        tasks = HANDLES["tasks"]
        before, _n, _e, edge_map = tasks._graph_snapshot(SKETCH_ID)
        CURRENT["nodes"] = list(CURRENT["nodes"]) + [
            _node(PHONE_UUID, "812-555-0100", "phone", {
                "source_url": TPS_URL,
                "collected_at": STAMP,
            }),
        ]
        failed = tasks._record_failure_evidence(
            session=None,
            task_id=self.task_id,
            sketch_id=SKETCH_ID,
            owner_id=None,
            enricher_name="individual_to_tps",
            error="ValueError: boom",
            before=before,
            edge_map_before=edge_map,
            enricher_payload={"sources_checked": ["truepeoplesearch"]},
            scan_id=SCAN_ID,
        )
        self.assertIsNotNone(failed)
        self.assertEqual(self.job.status, EnrichmentJobStatus.FAILED)
        evidence = self._evidence()
        self.assertEqual(evidence["status"], "failed")
        self.assertEqual(evidence["created_node_uuids"], [PHONE_UUID])
        self.assertEqual(evidence["outcome"]["error"], "ValueError: boom")
        self.assertEqual(evidence["outcome"]["source_url"], TPS_URL)

    def test_cancelled_pre_run_records_attempt(self) -> None:
        self.job.status = EnrichmentJobStatus.CANCELLED
        HANDLES["tasks"]._record_cancelled_attempt(
            session=None,
            task_id=self.task_id,
            sketch_id=SKETCH_ID,
            owner_id=None,
            enricher_name="individual_to_tps",
            scan_id=SCAN_ID,
        )
        evidence = self._evidence()
        self.assertEqual(evidence["status"], "cancelled")
        self.assertIn("Cancelled", evidence["outcome"]["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
