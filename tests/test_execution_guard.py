"""Tests for the no-rerun execution guard (Track H1, 2026-12-07).

The guard is the server-side enforcement point for Mat's rule:
any (enricher, canonical target) pair with an execution record
is refused with an ``already_executed`` payload, refusals are
Activity-logged, ledger failures fail closed, and retry is
failed-only.

Run: python tests/test_execution_guard.py
"""
from __future__ import annotations

import enum
import importlib.util
import sys
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parents[1]
CORE = (
    REPO / "docker" / "patches" / "collections" / "flowsint-core"
    / "src" / "flowsint_core" / "core"
)

PERSON = "11111111-1111-1111-1111-111111111111"
OTHER = "44444444-4444-4444-4444-444444444444"
SKETCH_ID = uuid.uuid4()


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_stubs():
    """Stub packages execution_guard imports; load the real ledger."""
    sqlalchemy = types.ModuleType("sqlalchemy")
    orm = types.ModuleType("sqlalchemy.orm")
    orm.Session = object  # type: ignore[attr-defined]
    sqlalchemy.orm = orm  # type: ignore[attr-defined]
    sys.modules.setdefault("sqlalchemy", sqlalchemy)
    sys.modules.setdefault("sqlalchemy.orm", orm)

    for pkg in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.services",
        "flowsint_core.core.graph",
    ):
        module = types.ModuleType(pkg)
        module.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg] = module

    enums = types.ModuleType("flowsint_core.core.enums")

    class ActivityKind(enum.Enum):
        INFO = "info"

    class ActivityStatus(enum.Enum):
        DONE = "done"

    class AuditActorType(enum.Enum):
        SYSTEM = "system"
        INVESTIGATOR = "investigator"
        AI_ASSISTANT = "ai_assistant"

    enums.ActivityKind = ActivityKind  # type: ignore[attr-defined]
    enums.ActivityStatus = ActivityStatus  # type: ignore[attr-defined]
    enums.AuditActorType = AuditActorType  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.enums"] = enums

    graph_types = types.ModuleType("flowsint_core.core.graph.types")
    graph_types.node_props_dict = (  # type: ignore[attr-defined]
        lambda node: dict(getattr(node, "nodeProperties", {}) or {})
    )
    sys.modules["flowsint_core.core.graph.types"] = graph_types

    _load(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    return _load(
        "flowsint_core.core.services.execution_guard",
        CORE / "services" / "execution_guard.py",
    )


EG = _install_stubs()
RL = sys.modules["flowsint_core.core.services.run_ledger"]


def _job(enricher: str, targets: List[str], status: str = "succeeded",
         updated: str = "2026-12-01T10:05:00+00:00") -> SimpleNamespace:
    return SimpleNamespace(
        id=f"job-{enricher}-{status}",
        enricher_name=enricher,
        target_node_uuids=list(targets),
        status=status,
        outcome=None,
        error=None,
        created_at="2026-12-01T10:00:00+00:00",
        updated_at=updated,
        completed_at=updated,
    )


def _graph_node(node_uuid: str, label: str, element_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        uuid=node_uuid,
        id=element_id,
        nodeLabel=label,
        nodeType="individual",
        nodeProperties={"full_name": label},
    )


class _FakeGraphService:
    def __init__(self, graph: Any):
        self._graph = graph

    def get_sketch_graph(self) -> Any:
        return self._graph


def _install_ledger_sources(jobs: List[Any], graph: Any,
                            fail: bool = False) -> Dict[str, Any]:
    """Wire fake repository/graph/activity/audit into sys.modules."""
    captured: Dict[str, Any] = {"activity": [], "audit": []}

    repositories = types.ModuleType("flowsint_core.core.repositories")

    class EnrichmentJobRepository:
        def __init__(self, db: Any):
            self._db = db

        def get_by_sketch(self, sketch_id: Any, limit: int = 100) -> List[Any]:
            if fail:
                raise RuntimeError("database is down")
            return list(jobs)

    repositories.EnrichmentJobRepository = EnrichmentJobRepository  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.repositories"] = repositories

    graph_module = types.ModuleType("flowsint_core.core.graph")
    graph_module.create_graph_service = (  # type: ignore[attr-defined]
        lambda sketch_id=None, **kw: _FakeGraphService(graph)
    )
    sys.modules["flowsint_core.core.graph"] = graph_module

    activity = types.ModuleType(
        "flowsint_core.core.services.activity_service"
    )

    def record_activity(*args: Any, **kwargs: Any) -> None:
        captured["activity"].append((args, kwargs))

    activity.record_activity = record_activity  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    audit = types.ModuleType("flowsint_core.core.services.audit_service")

    class _Audit:
        def record(self, **kwargs: Any) -> None:
            captured["audit"].append(kwargs)

    audit.create_audit_service = lambda db: _Audit()  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit
    return captured


def _graph() -> SimpleNamespace:
    return SimpleNamespace(nodes=[
        _graph_node(PERSON, "Jane Doe", "el-1"),
        _graph_node(OTHER, "John Roe", "el-2"),
    ])


class GuardLaunchTests(unittest.TestCase):
    """guard_launch refuses executed pairs on every status."""

    def test_never_executed_pair_passes(self) -> None:
        _install_ledger_sources([], _graph())
        EG.guard_launch(
            None, SKETCH_ID, "individual_to_tps", [PERSON],
            source="test",
        )

    def test_executed_pair_refused_with_payload(self) -> None:
        captured = _install_ledger_sources(
            [_job("individual_to_tps", [PERSON], status="failed")],
            _graph(),
        )
        with self.assertRaises(EG.AlreadyExecutedError) as ctx:
            EG.guard_launch(
                None, SKETCH_ID, "individual_to_tps", [PERSON],
                source="test",
            )
        payload = ctx.exception.payload
        self.assertEqual(payload["status"], "already_executed")
        self.assertEqual(payload["last_status"], "failed")
        self.assertTrue(payload["last_run_at"])
        self.assertTrue(payload["job_id"])
        self.assertTrue(payload["retryable"])
        self.assertIn("detail", payload)
        self.assertEqual(len(payload["executed"]), 1)
        # Refusal is Activity-logged and audited.
        self.assertEqual(len(captured["activity"]), 1)
        self.assertEqual(len(captured["audit"]), 1)
        self.assertEqual(
            captured["audit"][0]["action"],
            "enrichment.launch_blocked_already_executed",
        )

    def test_every_status_refuses(self) -> None:
        for status in (
            "succeeded", "failed", "incomplete",
            "cancelled", "running", "queued",
        ):
            _install_ledger_sources(
                [_job("individual_to_tps", [PERSON], status=status)],
                _graph(),
            )
            with self.assertRaises(EG.AlreadyExecutedError, msg=status):
                EG.guard_launch(
                    None, SKETCH_ID, "individual_to_tps", [PERSON],
                    source="test",
                )

    def test_multi_target_refusal_lists_all_executed(self) -> None:
        _install_ledger_sources(
            [
                _job("individual_to_tps", [PERSON]),
                _job("individual_to_tps", [OTHER], status="cancelled"),
            ],
            _graph(),
        )
        with self.assertRaises(EG.AlreadyExecutedError) as ctx:
            EG.guard_launch(
                None, SKETCH_ID, "individual_to_tps", [PERSON, OTHER],
                source="test",
            )
        self.assertEqual(len(ctx.exception.payload["executed"]), 2)

    def test_other_enricher_unaffected(self) -> None:
        _install_ledger_sources(
            [_job("individual_to_tps", [PERSON])], _graph()
        )
        EG.guard_launch(
            None, SKETCH_ID, "individual_to_photos", [PERSON],
            source="test",
        )

    def test_ledger_failure_fails_closed(self) -> None:
        _install_ledger_sources([], _graph(), fail=True)
        with self.assertRaises(EG.GuardUnavailableError):
            EG.guard_launch(
                None, SKETCH_ID, "individual_to_tps", [PERSON],
                source="test",
            )


class PartitionTests(unittest.TestCase):
    """Batch paths keep never-executed targets, skip the rest."""

    def test_partition_splits_targets(self) -> None:
        nodes = {
            PERSON: {"label": "Jane Doe", "type": "individual",
                     "props": {}},
            OTHER: {"label": "John Roe", "type": "individual",
                    "props": {}},
        }
        ledger = RL.build_ledger(
            [_job("individual_to_tps", [PERSON])], nodes, []
        )
        kept, executed = EG.partition_targets(
            ledger, {}, "individual_to_tps", [PERSON, OTHER]
        )
        self.assertEqual(kept, [OTHER])
        self.assertEqual(len(executed), 1)
        self.assertEqual(executed[0].target_uuid, PERSON)


class RetryTests(unittest.TestCase):
    """Retry is failed-only."""

    def test_failed_job_retryable(self) -> None:
        EG.assert_retryable(_job("individual_to_tps", [PERSON],
                                 status="failed"))

    def test_non_failed_jobs_refused(self) -> None:
        for status in (
            "succeeded", "incomplete", "cancelled", "running", "queued",
        ):
            with self.assertRaises(EG.RetryNotAllowedError, msg=status):
                EG.assert_retryable(
                    _job("individual_to_tps", [PERSON], status=status)
                )

    def test_retry_refusal_payload(self) -> None:
        with self.assertRaises(EG.RetryNotAllowedError) as ctx:
            EG.assert_retryable(
                _job("individual_to_tps", [PERSON], status="incomplete")
            )
        payload = ctx.exception.payload
        self.assertEqual(payload["status"], "retry_not_allowed")
        self.assertEqual(payload["last_status"], "incomplete")
        self.assertIn("Only failed jobs", payload["detail"])


class ExecutedEnrichersTests(unittest.TestCase):
    """UI marking rows carry status, date, element id, retryable."""

    def test_rows_for_sketch_and_node(self) -> None:
        _install_ledger_sources(
            [
                _job("individual_to_tps", [PERSON], status="failed"),
                _job("individual_to_photos", [OTHER]),
            ],
            _graph(),
        )
        rows = EG.executed_enrichers(None, SKETCH_ID)
        self.assertEqual(len(rows), 2)
        by_enricher = {row["enricher"]: row for row in rows}
        tps = by_enricher["individual_to_tps"]
        self.assertEqual(tps["target_element_id"], "el-1")
        self.assertEqual(tps["last_status"], "failed")
        self.assertTrue(tps["retryable"])
        self.assertFalse(by_enricher["individual_to_photos"]["retryable"])

        person_rows = EG.executed_enrichers(None, SKETCH_ID, PERSON)
        self.assertEqual(len(person_rows), 1)
        self.assertEqual(person_rows[0]["enricher"], "individual_to_tps")


if __name__ == "__main__":
    unittest.main()
