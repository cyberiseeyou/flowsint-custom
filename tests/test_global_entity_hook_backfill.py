"""Tests: global-entity register_node hook + safe backfill.

Hook: GraphService._after_node_write registers identifiers
(best-effort, kill switch, skips deleted/merged, no auto-merge).
Backfill: dry-run writes nothing; --apply registers idempotently
and reports overlaps as review leads only.
Run: python -m pytest tests/test_global_entity_hook_backfill.py -q
"""
from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("AUTH_SECRET", "test-secret-global-entities")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("NEO4J_URI_BOLT", "bolt://localhost:7687")
os.environ.setdefault("NEO4J_USERNAME", "neo4j")
os.environ.setdefault("NEO4J_PASSWORD", "test")
for _rel in ("flowsint-core/src", "flowsint-types/src"):
    _p = str(ROOT / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from flowsint_core.core.graph.hooks import GlobalEntityRegistrar  # noqa: E402
from flowsint_core.core.models import (  # noqa: E402
    Base, GlobalEntity, Investigation, InvestigationEntity, Profile,
    Sketch,
)

_spec = importlib.util.spec_from_file_location(
    "backfill_global_entities",
    ROOT / "scripts/backfill_global_entities.py",
)
backfill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backfill)


@pytest.fixture()
def db_factory():
    """In-memory DB with registry + sketch tables."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[
        Profile.__table__, Investigation.__table__, Sketch.__table__,
        GlobalEntity.__table__, InvestigationEntity.__table__,
    ])
    return sessionmaker(bind=engine)


def _seed_sketch(factory):
    """Create owner/investigation/sketch; return (sketch, inv) ids."""
    db = factory()
    profile = Profile(id=uuid.uuid4(),
                      email=f"o-{uuid.uuid4().hex[:8]}@example.com",
                      hashed_password="x")
    inv = Investigation(id=uuid.uuid4(), name="c", owner_id=profile.id)
    sketch = Sketch(id=uuid.uuid4(), title="s", owner_id=profile.id,
                    investigation_id=inv.id)
    db.add_all([profile, inv, sketch])
    db.commit()
    ids = (sketch.id, inv.id)
    db.close()
    return ids


# ------------------------------------------------------------ hook
def test_registrar_registers_identifiers(db_factory):
    """Node write -> entity + sketch link rows, committed."""
    sketch_id, inv_id = _seed_sketch(db_factory)
    registrar = GlobalEntityRegistrar(session_factory=db_factory)
    registrar.register_node_write(str(sketch_id), "node-1", {
        "nodeLabel": "Jane Doe", "nodeType": "Individual",
        "full_name": "Jane Doe", "phones": ["(812) 555-0100"],
        "emails": ["Jane@Example.com"],
    })
    db = db_factory()
    kinds = {(e.identifier_kind, e.normalized_identifier)
             for e in db.query(GlobalEntity).all()}
    assert ("name", "jane doe") in kinds
    assert ("phone", "8125550100") in kinds
    assert ("email", "jane@example.com") in kinds
    links = db.query(InvestigationEntity).all()
    assert links and all(str(l.sketch_id) == str(sketch_id)
                         for l in links)
    assert all(l.investigation_id == inv_id for l in links)
    db.close()


@pytest.mark.parametrize("props", [
    {"deleted_at": "2026-12-15", "full_name": "Jane Doe",
     "nodeType": "Individual"},
    {"merged_into": "x", "full_name": "Jane Doe",
     "nodeType": "Individual"},
    {"status": "merged", "full_name": "Jane Doe",
     "nodeType": "Individual"},
])
def test_registrar_skips_deleted_and_merged(db_factory, props):
    """Deleted/merged nodes never enter the registry."""
    sketch_id, _ = _seed_sketch(db_factory)
    GlobalEntityRegistrar(session_factory=db_factory).register_node_write(
        str(sketch_id), "n", props)
    db = db_factory()
    assert db.query(GlobalEntity).count() == 0
    db.close()


def test_registrar_kill_switch_and_best_effort(db_factory, monkeypatch):
    """Env kill switch disables; DB failure never raises."""
    sketch_id, _ = _seed_sketch(db_factory)
    monkeypatch.setenv("FLOWSINT_GLOBAL_ENTITY_HOOK", "0")
    GlobalEntityRegistrar(session_factory=db_factory).register_node_write(
        str(sketch_id), "n",
        {"full_name": "Jane Doe", "nodeType": "Individual"})
    db = db_factory()
    assert db.query(GlobalEntity).count() == 0
    db.close()
    monkeypatch.delenv("FLOWSINT_GLOBAL_ENTITY_HOOK")
    broken = GlobalEntityRegistrar(
        session_factory=mock.Mock(side_effect=RuntimeError("db down")))
    broken.register_node_write(  # must not raise
        str(sketch_id), "n",
        {"full_name": "Jane Doe", "nodeType": "Individual"})


def test_graph_service_after_write_invokes_registrar():
    """_after_node_write calls registrar even w/o observations."""
    from flowsint_core.core.graph.service import GraphService

    sketch_id = str(uuid.uuid4())
    repo = mock.Mock()
    repo.get_nodes_by_ids.return_value = [{"data": {
        "uuid": "node-9", "nodeLabel": "Jane Doe",
        "nodeType": "Individual",
        "nodeProperties.full_name": "Jane Doe",
    }}]
    registrar = mock.Mock()
    service = GraphService(
        sketch_id=sketch_id, repository=repo,
        observation_recorder=mock.Mock(), subject_sync=mock.Mock(),
        global_entity_registrar=registrar,
    )
    service.record_observations = False
    service._after_node_write("4:abc")
    registrar.register_node_write.assert_called_once()
    args = registrar.register_node_write.call_args.args
    assert args[0] == sketch_id and args[1] == "node-9"
    assert args[2]["full_name"] == "Jane Doe"


# --------------------------------------------------------- backfill
def _graph(nodes):
    return lambda sid: {"nodes": nodes, "edges": []}


def _person_row(name, phone, node_uuid):
    return {"id": "4:x", "labels": ["Individual"], "data": {
        "uuid": node_uuid, "nodeLabel": name, "nodeType": "Individual",
        "nodeProperties.full_name": name,
        "nodeProperties.phones": [phone],
    }}


def test_backfill_dry_run_writes_nothing(db_factory):
    """Default dry-run: plan + leads, zero rows written."""
    sketch_id, inv_id = _seed_sketch(db_factory)
    other_id, _ = _seed_sketch(db_factory)
    graphs = {
        str(sketch_id): {"nodes": [_person_row(
            "Jane Doe", "8125550100", "a")], "edges": []},
        str(other_id): {"nodes": [_person_row(
            "Jane Doe", "(812) 555-0100", "b")], "edges": []},
    }
    db = db_factory()
    summary = backfill.run_backfill(
        db,
        [{"id": str(sketch_id), "investigation_id": str(inv_id)},
         {"id": str(other_id), "investigation_id": None}],
        lambda sid: graphs[sid],
    )
    assert summary["dry_run"] is True
    assert summary["auto_merge"] is False
    assert summary["total_identifiers"] == 4
    lead_kinds = {l["kind"] for l in summary["overlap_review_leads"]}
    assert lead_kinds == {"name", "phone"}
    assert db.query(GlobalEntity).count() == 0
    assert db.query(InvestigationEntity).count() == 0
    db.close()


def test_backfill_apply_is_idempotent(db_factory):
    """--apply registers; second run links nothing twice."""
    sketch_id, inv_id = _seed_sketch(db_factory)
    sketches = [{"id": str(sketch_id),
                 "investigation_id": str(inv_id)}]
    loader = _graph([_person_row("Jane Doe", "8125550100", "a")])
    db = db_factory()
    first = backfill.run_backfill(db, sketches, loader, apply=True)
    assert first["registered"] == 2
    entities = db.query(GlobalEntity).count()
    links = db.query(InvestigationEntity).count()
    second = backfill.run_backfill(db, sketches, loader, apply=True)
    assert second["registered"] == 2  # same identifiers re-seen
    assert db.query(GlobalEntity).count() == entities
    assert db.query(InvestigationEntity).count() == links
    db.close()


def test_backfill_skips_deleted_rows():
    """Deleted/merged graph rows are excluded from the plan."""
    row = _person_row("Jane Doe", "8125550100", "a")
    row["data"]["deleted_at"] = "2026-12-15"
    assert backfill.node_dict_from_row(row) is None
