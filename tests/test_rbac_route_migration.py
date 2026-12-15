"""Tests: require_sketch_access migration slice (review P1.2/P4.13).

29 sketch-scoped routes across activity/commands/exclusions/
lineage/obsidian_export/pathfinding/provenance/reports/undo/
global_entities now carry the dependency (GET=read, mutations=
update; obsidian zip launch=read matching its service). Routes
that had NO sketch gate (pathfinding, reports, overlaps) are
exercised end-to-end: owner passes, stranger 403, missing
sketch 404, viewer grant read-only.
Run: python -m pytest tests/test_rbac_route_migration.py -q
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("AUTH_SECRET", "test-secret-rbac-routes")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("NEO4J_URI_BOLT", "bolt://localhost:7687")
os.environ.setdefault("NEO4J_USERNAME", "neo4j")
os.environ.setdefault("NEO4J_PASSWORD", "test")
for _rel in ("flowsint-core/src", "flowsint-api",
             "flowsint-types/src"):
    _p = str(ROOT / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.api import deps  # noqa: E402
from app.api.routes import global_entities, pathfinding, reports  # noqa: E402
from flowsint_core.core.models import (  # noqa: E402
    Base, GlobalEntity, Investigation, InvestigationEntity,
    InvestigationUserRole, Profile, Sketch, SketchesProfiles,
)
from flowsint_core.core.postgre_db import get_db  # noqa: E402

SLICE_FILES = [
    "activity", "commands", "exclusions", "lineage",
    "obsidian_export", "pathfinding", "provenance", "reports",
    "undo", "global_entities",
]


def test_all_slice_routes_carry_sketch_access_dependency():
    """Every {sketch_id} route in the slice is gated (29 routes)."""
    import importlib

    gated = 0
    for name in SLICE_FILES:
        module = importlib.import_module(f"app.api.routes.{name}")
        for route in module.router.routes:
            if "{sketch_id}" not in getattr(route, "path", ""):
                continue
            dep_names = [
                getattr(d.call, "__name__", "")
                for d in route.dependant.dependencies
            ]
            assert "dependency" in dep_names, (name, route.path)
            gated += 1
    assert gated == 29


@pytest.fixture()
def env():
    """App + DB with owner/stranger/viewer and one sketch."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[
        Profile.__table__, Investigation.__table__, Sketch.__table__,
        SketchesProfiles.__table__, InvestigationUserRole.__table__,
        GlobalEntity.__table__, InvestigationEntity.__table__,
    ])
    factory = sessionmaker(bind=engine)
    db = factory()
    owner = Profile(id=uuid.uuid4(), email="owner@x.io",
                    hashed_password="x")
    stranger = Profile(id=uuid.uuid4(), email="stranger@x.io",
                       hashed_password="x")
    viewer = Profile(id=uuid.uuid4(), email="viewer@x.io",
                     hashed_password="x")
    inv = Investigation(id=uuid.uuid4(), name="c", owner_id=owner.id)
    sketch = Sketch(id=uuid.uuid4(), title="s", owner_id=owner.id,
                    investigation_id=inv.id)
    grant = SketchesProfiles(
        id=uuid.uuid4(), profile_id=viewer.id, sketch_id=sketch.id,
        role="viewer",
    )
    db.add_all([owner, stranger, viewer, inv, sketch, grant])
    db.commit()
    from types import SimpleNamespace

    ids = {
        "owner": SimpleNamespace(id=owner.id, email=owner.email),
        "stranger": SimpleNamespace(id=stranger.id,
                                    email=stranger.email),
        "viewer": SimpleNamespace(id=viewer.id, email=viewer.email),
        "sketch_id": sketch.id,
    }
    db.close()

    app = FastAPI()
    app.include_router(pathfinding.router, prefix="/api/sketches")
    app.include_router(reports.router, prefix="/api/sketches")
    app.include_router(global_entities.router,
                       prefix="/api/global-entities")
    state = {"user": ids["owner"]}

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[deps.get_current_user] = (
        lambda: state["user"]
    )
    return (TestClient(app, raise_server_exceptions=False),
            state, ids, factory)


def _paths(sketch_id):
    return [
        f"/api/sketches/{sketch_id}/pathfinding/paths"
        "?from_uuid=a&to_uuid=b",
        f"/api/sketches/{sketch_id}/pathfinding/shared-neighbors"
        "?a=x&b=y",
        f"/api/sketches/{sketch_id}/report?format=html",
        f"/api/global-entities/sketches/{sketch_id}/overlaps",
    ]


def test_stranger_forbidden_on_previously_ungated_routes(env):
    """Authenticated non-member gets 403, never graph data."""
    client, state, ids, factory = env
    state["user"] = ids["stranger"]
    for url in _paths(ids["sketch_id"]):
        assert client.get(url).status_code == 403, url


def test_missing_sketch_404(env):
    """Unknown sketch id -> 404 from the dependency."""
    client, state, ids, factory = env
    state["user"] = ids["owner"]
    for url in _paths(uuid.uuid4()):
        assert client.get(url).status_code == 404, url


def test_owner_and_viewer_can_read(env):
    """Owner and viewer-grant users pass the read gate."""
    client, state, ids, factory = env
    empty_graph = mock.Mock()
    from types import SimpleNamespace as _NS

    empty_graph.get_sketch_graph.return_value = _NS(nodes=[],
                                                    edges=[])
    with mock.patch.object(pathfinding, "create_graph_service",
                           return_value=empty_graph), \
            mock.patch.object(reports, "create_graph_service",
                              return_value=empty_graph):
        for user in (ids["owner"], ids["viewer"]):
            state["user"] = user
            for url in _paths(ids["sketch_id"]):
                assert client.get(url).status_code == 200, url


def test_viewer_cannot_pass_update_gate(env):
    """has_sketch_access: viewer read yes, update no; owner both."""
    client, state, ids, factory = env
    from app.api.deps import has_sketch_access

    db = factory()
    assert has_sketch_access(db, ids["viewer"].id, ids["sketch_id"],
                             ("read",))
    assert not has_sketch_access(db, ids["viewer"].id,
                                 ids["sketch_id"], ("update",))
    assert has_sketch_access(db, ids["owner"].id, ids["sketch_id"],
                             ("update",))
    assert not has_sketch_access(db, ids["stranger"].id,
                                 ids["sketch_id"], ("read",))
    db.close()
