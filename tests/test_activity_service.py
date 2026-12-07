"""AI-activity service tests (feed recording + stop controls).

Covers the 2026-12-02 activity-visibility feature against the real
enums/models/repositories/activity-service/job-service modules on
an in-memory SQLite database:

- record_activity persists a row and publishes the SSE payload
  shape {"type": "activity", "event": {...}} (Redis stubbed);
- recording is fail-soft (bad sketch id / publish failure -> None,
  never raises);
- stop flag set/clear semantics (is_stop_requested, clear_stop_flag,
  manual create_job clears, clear_stop=False does not);
- job lifecycle emits job_queued/job_running/job_succeeded rows;
- mark_cancelled is terminal-idempotent and mark_succeeded cannot
  overwrite a cancellation; mark_running refuses cancelled jobs;
- ActivityService.cancel_job revokes + cancels + records, and is
  idempotent on terminal jobs; stop_all cancels only active jobs,
  sets the flag, and records who stopped what;
- list_for_sketch returns chronological events + running summary
  and enforces permissions.

Run: python -m pytest tests/test_activity_service.py -q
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
from typing import Any, Dict, List, Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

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


def _package(name: str) -> types.ModuleType:
    """Install an empty package module and return it."""
    pkg = types.ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = pkg
    return pkg


class _Role(str, enum.Enum):
    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


class _NotFoundError(Exception):
    pass


class _PermissionDeniedError(Exception):
    pass


class _BaseRepository:
    """BaseRepository double over a real SQLAlchemy session."""

    model: Any = None

    def __class_getitem__(cls, _item: Any) -> type:
        return cls

    def __init__(self, db: Any) -> None:
        self._db = db

    def add(self, obj: Any) -> None:
        self._db.add(obj)

    def get_by_id(self, obj_id: Any) -> Optional[Any]:
        return (
            self._db.query(self.model)
            .filter(self.model.id == obj_id)
            .first()
        )


class _BaseService:
    """BaseService double with real commit/refresh + permission gate.

    Permission model mirrors production: the investigation repo
    returns the caller's role row; read needs any role, update
    needs owner/editor.
    """

    def __init__(self, db: Any, **_kwargs: Any) -> None:
        self._db = db

    def _commit(self) -> None:
        self._db.commit()

    def _refresh(self, obj: Any) -> None:
        self._db.refresh(obj)

    def _check_permission(
        self, user_id: Any, investigation_id: Any, actions: List[str]
    ) -> None:
        role_row = self._investigation_repo.get_user_role(
            investigation_id, user_id
        )
        if role_row is None:
            raise _PermissionDeniedError("no role")
        roles = {str(getattr(r, "value", r)) for r in role_row.roles}
        if "update" in actions and not roles & {"owner", "editor"}:
            raise _PermissionDeniedError("read-only")


class _SketchRepository:
    """SketchRepository double over the real Sketch table."""

    def __init__(self, db: Any) -> None:
        self._db = db

    def get_by_id(self, sketch_id: Any) -> Optional[Any]:
        sketch_model = sys.modules["flowsint_core.core.models"].Sketch
        return (
            self._db.query(sketch_model)
            .filter(sketch_model.id == sketch_id)
            .first()
        )


class _InvestigationRepository:
    """InvestigationRepository double: roles from a test registry."""

    roles: Dict[Any, Any] = {}

    def __init__(self, db: Any) -> None:
        self._db = db

    def get_user_role(self, investigation_id: Any, user_id: Any) -> Any:
        roles = self.roles.get(user_id)
        if roles is None:
            return None
        return SimpleNamespace(roles=roles)


class _AuditRecorder:
    """AuditService double recording record() calls."""

    def __init__(self, db: Any = None) -> None:
        self.records: List[Dict[str, Any]] = []

    def record(self, **kwargs: Any) -> None:
        self.records.append(kwargs)



def _install_guard_stubs() -> None:
    """Graph stub + real ledger/guard modules (Track H1)."""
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
    _load_module(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    _load_module(
        "flowsint_core.core.services.execution_guard",
        CORE / "services" / "execution_guard.py",
    )

def _install_stubs() -> Dict[str, types.ModuleType]:
    """Load the real activity/job modules with stubbed neighbors."""
    _package("flowsint_core")
    _package("flowsint_core.core")
    _package("flowsint_core.core.services")
    repos_pkg = _package("flowsint_core.core.repositories")
    _package("flowsint_core.core.graph")

    enums = _load_module("flowsint_core.core.enums", CORE / "enums.py")

    core_types = types.ModuleType("flowsint_core.core.types")
    core_types.Role = _Role  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.types"] = core_types

    models = _load_module("flowsint_core.core.models", CORE / "models.py")

    repo_base = types.ModuleType("flowsint_core.core.repositories.base")
    repo_base.BaseRepository = _BaseRepository  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.repositories.base"] = repo_base

    activity_repos = _load_module(
        "flowsint_core.core.repositories.activity_repository",
        CORE / "repositories" / "activity_repository.py",
    )
    record_repos = _load_module(
        "flowsint_core.core.repositories.investigation_records_repository",
        CORE / "repositories" / "investigation_records_repository.py",
    )
    repos_pkg.ActivityRepository = activity_repos.ActivityRepository  # type: ignore[attr-defined]
    repos_pkg.SketchAiStateRepository = activity_repos.SketchAiStateRepository  # type: ignore[attr-defined]
    repos_pkg.EnrichmentJobRepository = record_repos.EnrichmentJobRepository  # type: ignore[attr-defined]
    repos_pkg.SketchRepository = _SketchRepository  # type: ignore[attr-defined]
    repos_pkg.InvestigationRepository = _InvestigationRepository  # type: ignore[attr-defined]

    base = types.ModuleType("flowsint_core.core.services.base")
    base.BaseService = _BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    exceptions.NotFoundError = _NotFoundError  # type: ignore[attr-defined]
    exceptions.PermissionDeniedError = _PermissionDeniedError  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    audit = types.ModuleType("flowsint_core.core.services.audit_service")
    audit.AuditService = _AuditRecorder  # type: ignore[attr-defined]
    audit.create_audit_service = lambda db: _AuditRecorder(db)  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    _install_guard_stubs()
    activity = _load_module(
        "flowsint_core.core.services.activity_service",
        CORE / "services" / "activity_service.py",
    )
    job_service = _load_module(
        "flowsint_core.core.services.enrichment_job_service",
        CORE / "services" / "enrichment_job_service.py",
    )
    return {"enums": enums, "models": models, "activity": activity,
            "job_service": job_service,
            "activity_repos": activity_repos,
            "record_repos": record_repos}


MODS = _install_stubs()
ActivityKind = MODS["enums"].ActivityKind
ActivityStatus = MODS["enums"].ActivityStatus
EnrichmentJobStatus = MODS["enums"].EnrichmentJobStatus
activity = MODS["activity"]
models = MODS["models"]


class ActivityServiceTests(unittest.TestCase):
    """End-to-end activity/stop semantics on in-memory SQLite."""

    def setUp(self) -> None:
        # Other test modules install their own flowsint_core stubs
        # at import time and can clobber shared sys.modules entries
        # (enums, repositories, audit...). Reload this file's whole
        # module chain so every binding points at its own doubles.
        global activity, models, ActivityKind, ActivityStatus
        global EnrichmentJobStatus
        enums = _load_module("flowsint_core.core.enums", CORE / "enums.py")
        ActivityKind = enums.ActivityKind
        ActivityStatus = enums.ActivityStatus
        EnrichmentJobStatus = enums.EnrichmentJobStatus
        core_types = sys.modules["flowsint_core.core.types"]
        core_types.Role = _Role  # type: ignore[attr-defined]
        models = _load_module("flowsint_core.core.models", CORE / "models.py")
        MODS["models"] = models
        repo_base = sys.modules["flowsint_core.core.repositories.base"]
        repo_base.BaseRepository = _BaseRepository  # type: ignore[attr-defined]
        MODS["activity_repos"] = _load_module(
            "flowsint_core.core.repositories.activity_repository",
            CORE / "repositories" / "activity_repository.py",
        )
        MODS["record_repos"] = _load_module(
            "flowsint_core.core.repositories.investigation_records_repository",
            CORE / "repositories" / "investigation_records_repository.py",
        )
        repos_pkg = sys.modules["flowsint_core.core.repositories"]
        repos_pkg.ActivityRepository = MODS["activity_repos"].ActivityRepository  # type: ignore[attr-defined]
        repos_pkg.SketchAiStateRepository = MODS["activity_repos"].SketchAiStateRepository  # type: ignore[attr-defined]
        repos_pkg.EnrichmentJobRepository = MODS["record_repos"].EnrichmentJobRepository  # type: ignore[attr-defined]
        repos_pkg.SketchRepository = _SketchRepository  # type: ignore[attr-defined]
        repos_pkg.InvestigationRepository = _InvestigationRepository  # type: ignore[attr-defined]
        audit = sys.modules["flowsint_core.core.services.audit_service"]
        audit.AuditService = _AuditRecorder  # type: ignore[attr-defined]
        audit.create_audit_service = lambda db: _AuditRecorder(db)  # type: ignore[attr-defined]
        base = sys.modules["flowsint_core.core.services.base"]
        base.BaseService = _BaseService  # type: ignore[attr-defined]
        exceptions = sys.modules["flowsint_core.core.services.exceptions"]
        exceptions.NotFoundError = _NotFoundError  # type: ignore[attr-defined]
        exceptions.PermissionDeniedError = _PermissionDeniedError  # type: ignore[attr-defined]
        _install_guard_stubs()
        activity = _load_module(
            "flowsint_core.core.services.activity_service",
            CORE / "services" / "activity_service.py",
        )
        MODS["activity"] = activity
        MODS["job_service"] = _load_module(
            "flowsint_core.core.services.enrichment_job_service",
            CORE / "services" / "enrichment_job_service.py",
        )
        engine = create_engine("sqlite://")
        tables = [
            models.Profile.__table__,
            models.Investigation.__table__,
            models.Sketch.__table__,
            models.EnrichmentJob.__table__,
            models.ActivityEvent.__table__,
            models.SketchAiState.__table__,
        ]
        models.Base.metadata.create_all(engine, tables=tables)
        self._session_factory = sessionmaker(bind=engine)
        self.db = self._session_factory()

        # record_activity opens its own session via postgre_db.
        postgre = types.ModuleType("flowsint_core.core.postgre_db")
        postgre.SessionLocal = self._session_factory  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.postgre_db"] = postgre

        # Capture Redis publishes instead of touching a real broker.
        self.published: List[Dict[str, Any]] = []
        activity._publish = (  # type: ignore[attr-defined]
            lambda sketch_id, payload: self.published.append(
                {"channel": str(sketch_id), "payload": payload}
            )
        )
        self.revoked: List[str] = []
        activity._revoke_celery_task = (  # type: ignore[attr-defined]
            lambda task_id: self.revoked.append(task_id)
            if task_id else None
        )

        self.owner_id = uuid.uuid4()
        self.viewer_id = uuid.uuid4()
        self.stranger_id = uuid.uuid4()
        _InvestigationRepository.roles = {
            self.owner_id: [_Role.OWNER],
            self.viewer_id: [_Role.VIEWER],
        }

        self.investigation_id = uuid.uuid4()
        self.sketch_id = uuid.uuid4()
        self.db.add(models.Profile(
            id=self.owner_id, email="owner@example.com",
            hashed_password="test-hash",
        ))
        self.db.add(models.Investigation(
            id=self.investigation_id, name="Test investigation",
            owner_id=self.owner_id,
        ))
        self.db.add(models.Sketch(
            id=self.sketch_id, title="Test sketch",
            investigation_id=self.investigation_id,
        ))
        self.db.commit()

        self.service = activity.create_activity_service(self.db)
        self.jobs = MODS["job_service"].create_enrichment_job_service(
            self.db
        )

    def tearDown(self) -> None:
        self.db.close()

    def _events(self) -> List[Any]:
        return (
            self.db.query(models.ActivityEvent)
            .filter(models.ActivityEvent.sketch_id == self.sketch_id)
            .order_by(models.ActivityEvent.created_at.asc())
            .all()
        )

    def _kinds(self) -> List[str]:
        return [e.kind.value for e in self._events()]

    # -- recording ---------------------------------------------------

    def test_record_activity_persists_and_publishes(self) -> None:
        payload = activity.record_activity(
            self.sketch_id,
            ActivityKind.TOOL_CALL,
            "ai_assistant",
            "AI tool call: get_graph",
            detail="sketch_id=abc",
            meta={"tool": "get_graph"},
            status=ActivityStatus.RUNNING,
        )
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["kind"], "tool_call")
        self.assertEqual(payload["status"], "running")
        self.assertEqual(payload["meta"], {"tool": "get_graph"})

        rows = self._events()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].title, "AI tool call: get_graph")

        self.assertEqual(len(self.published), 1)
        frame = self.published[0]
        self.assertEqual(frame["channel"], str(self.sketch_id))
        self.assertEqual(frame["payload"]["type"], "activity")
        self.assertEqual(frame["payload"]["event"]["id"], payload["id"])

    def test_record_activity_is_fail_soft(self) -> None:
        self.assertIsNone(activity.record_activity(
            None, ActivityKind.INFO, "system", "no sketch"
        ))
        self.assertIsNone(activity.record_activity(
            "not-a-uuid", ActivityKind.INFO, "system", "bad id"
        ))
        self.assertEqual(self._events(), [])

    # -- job lifecycle emission --------------------------------------

    def test_job_lifecycle_emits_activity(self) -> None:
        job = self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-1"],
            target_labels=["Jane Doe"],
        )
        self.jobs.attach_task(job.id, "task-1")
        self.jobs.mark_running("task-1", nodes_before=3, edges_before=2)
        self.jobs.mark_succeeded(
            "task-1", records_returned=5, nodes_after=8, edges_after=6
        )
        self.assertEqual(
            self._kinds(),
            ["job_queued", "job_running", "job_succeeded"],
        )
        succeeded = self._events()[-1]
        self.assertEqual(succeeded.actor, "individual_to_tps")
        self.assertEqual(succeeded.meta["records_returned"], 5)
        self.assertEqual(succeeded.meta["nodes_before"], 3)
        self.assertEqual(succeeded.meta["nodes_after"], 8)
        self.assertEqual(str(succeeded.job_id), str(job.id))

    def test_mark_cancelled_is_terminal_and_idempotent(self) -> None:
        job = self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-1"]
        )
        self.jobs.attach_task(job.id, "task-2")
        cancelled = self.jobs.mark_cancelled(job.id)
        self.assertEqual(cancelled.status, EnrichmentJobStatus.CANCELLED)
        self.assertIsNotNone(cancelled.completed_at)

        # A late-finishing thread cannot resurrect the job.
        self.assertIsNone(self.jobs.mark_running("task-2"))
        late = self.jobs.mark_succeeded("task-2", records_returned=9)
        self.assertEqual(late.status, EnrichmentJobStatus.CANCELLED)
        again = self.jobs.mark_cancelled(job.id)
        self.assertEqual(again.status, EnrichmentJobStatus.CANCELLED)
        self.assertNotIn("job_succeeded", self._kinds())

    # -- stop flag ----------------------------------------------------

    def test_stop_flag_set_clear_and_manual_launch_clears(self) -> None:
        self.assertFalse(activity.is_stop_requested(self.sketch_id))
        self.service.stop_all(self.sketch_id, self.owner_id)
        self.assertTrue(activity.is_stop_requested(self.sketch_id))

        # Automatic workflow launches must not undo the stop.
        self.jobs.create_job(
            self.sketch_id, "individual_to_photos", ["node-1"],
            clear_stop=False,
        )
        self.assertTrue(activity.is_stop_requested(self.sketch_id))

        # A manual launch clears it.
        self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-2"]
        )
        self.assertFalse(activity.is_stop_requested(self.sketch_id))

    # -- cancel / stop-all -------------------------------------------

    def test_cancel_job_revokes_cancels_and_records(self) -> None:
        job = self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-1"],
            target_labels=["Jane Doe"],
        )
        self.jobs.attach_task(job.id, "task-3")
        result = self.service.cancel_job(
            self.sketch_id, job.id, self.owner_id
        )
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.revoked, ["task-3"])
        self.assertIn("job_cancelled", self._kinds())
        cancelled_row = self._events()[-1]
        self.assertEqual(cancelled_row.actor, "investigator")
        self.assertEqual(
            cancelled_row.meta["cancelled_by"], str(self.owner_id)
        )

        # Idempotent: cancelling again changes nothing.
        again = self.service.cancel_job(
            self.sketch_id, job.id, self.owner_id
        )
        self.assertEqual(again["status"], "cancelled")
        self.assertEqual(self.revoked, ["task-3"])

    def test_cancel_job_rejects_foreign_job(self) -> None:
        other_sketch = uuid.uuid4()
        self.db.add(models.Sketch(
            id=other_sketch, title="Other",
            investigation_id=self.investigation_id,
        ))
        self.db.commit()
        job = self.jobs.create_job(
            other_sketch, "individual_to_tps", ["node-1"]
        )
        with self.assertRaises(_NotFoundError):
            self.service.cancel_job(self.sketch_id, job.id, self.owner_id)

    def test_stop_all_cancels_only_active_jobs(self) -> None:
        running = self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-1"]
        )
        self.jobs.attach_task(running.id, "task-4")
        self.jobs.mark_running("task-4")
        done = self.jobs.create_job(
            self.sketch_id, "individual_to_photos", ["node-1"]
        )
        self.jobs.attach_task(done.id, "task-5")
        self.jobs.mark_succeeded("task-5", records_returned=1)

        result = self.service.stop_all(
            self.sketch_id, self.owner_id, reason="wrong target"
        )
        self.assertTrue(result["stop_requested"])
        self.assertEqual(result["cancelled_job_ids"], [str(running.id)])
        self.assertEqual(self.revoked, ["task-4"])

        self.db.expire_all()
        refreshed = self.db.query(models.EnrichmentJob).filter(
            models.EnrichmentJob.id == done.id
        ).first()
        self.assertEqual(refreshed.status, EnrichmentJobStatus.SUCCEEDED)

        stop_row = self._events()[-1]
        self.assertEqual(stop_row.kind.value, "stop_requested")
        self.assertEqual(stop_row.meta["reason"], "wrong target")
        self.assertEqual(
            stop_row.meta["cancelled_job_ids"], [str(running.id)]
        )

    # -- listing + permissions ----------------------------------------

    def test_list_for_sketch_summary_and_order(self) -> None:
        job = self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-1"],
            target_labels=["Jane Doe"],
        )
        self.jobs.attach_task(job.id, "task-6")
        activity.record_activity(
            self.sketch_id, ActivityKind.AI_REASONING, "ai_assistant",
            "AI reasoning", detail="Checking the graph first.",
        )
        listing = self.service.list_for_sketch(
            self.sketch_id, self.viewer_id
        )
        self.assertTrue(listing["ai_working"])
        self.assertFalse(listing["stop_requested"])
        self.assertEqual(len(listing["running_jobs"]), 1)
        self.assertEqual(
            listing["running_jobs"][0]["enricher_name"],
            "individual_to_tps",
        )
        kinds = [e["kind"] for e in listing["events"]]
        self.assertEqual(kinds, ["job_queued", "ai_reasoning"])

    def test_permissions_enforced(self) -> None:
        with self.assertRaises(_PermissionDeniedError):
            self.service.list_for_sketch(self.sketch_id, self.stranger_id)
        with self.assertRaises(_PermissionDeniedError):
            self.service.stop_all(self.sketch_id, self.viewer_id)
        job = self.jobs.create_job(
            self.sketch_id, "individual_to_tps", ["node-1"]
        )
        with self.assertRaises(_PermissionDeniedError):
            self.service.cancel_job(self.sketch_id, job.id, self.viewer_id)
        with self.assertRaises(_NotFoundError):
            self.service.list_for_sketch(uuid.uuid4(), self.owner_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
