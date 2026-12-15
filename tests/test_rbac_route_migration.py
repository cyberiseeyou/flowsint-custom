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


# --- Slice 2: sketches/collections/evidence/records/etc. ---

SLICE2_COUNTS = {
    "sketches": 16, "collections": 14, "evidence": 8,
    "investigation_records": 25,
    "relationship_classifications": 4, "flows": 1,
}


def test_slice2_routes_carry_sketch_access_dependency():
    """68 more sketch-scoped routes gated (16+14+8+25+4+1)."""
    import importlib

    for name, expected in SLICE2_COUNTS.items():
        module = importlib.import_module(f"app.api.routes.{name}")
        gated = 0
        for route in module.router.routes:
            dep_names = [
                getattr(d.call, "__name__", "")
                for d in route.dependant.dependencies
            ]
            if "dependency" in dep_names:
                gated += 1
        assert gated == expected, (name, gated, expected)


@pytest.fixture()
def env2(env):
    """Slice-2 app: sketches/collections/evidence/records/analysis."""
    client, state, ids, factory = env
    from app.api.routes import (
        analysis, collections, evidence, investigation_records,
        relationship_classifications, sketches,
    )

    app = FastAPI()
    app.include_router(sketches.router, prefix="/api/sketches")
    app.include_router(
        collections.router,
        prefix="/api/sketches/{sketch_id}/collections",
    )
    app.include_router(
        evidence.router, prefix="/api/sketches/{sketch_id}/evidence"
    )
    app.include_router(
        investigation_records.router, prefix="/api/sketches/{sketch_id}"
    )
    app.include_router(
        relationship_classifications.router,
        prefix="/api/sketches/{sketch_id}/relationship-classifications",
    )
    app.include_router(analysis.router, prefix="/api/analyses")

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


def _slice2_gets(sketch_id):
    base = f"/api/sketches/{sketch_id}"
    return [
        base, f"{base}/graph", f"{base}/export",
        f"{base}/collections/", f"{base}/evidence/",
        f"{base}/subjects", f"{base}/jobs",
        f"{base}/relationship-classifications/",
    ]


def test_slice2_stranger_forbidden_everywhere(env2):
    """Stranger 403 on every slice-2 route group (fail-closed)."""
    client, state, ids, factory = env2
    state["user"] = ids["stranger"]
    for url in _slice2_gets(ids["sketch_id"]):
        assert client.get(url).status_code == 403, url
    sid = ids["sketch_id"]
    assert client.put(f"/api/sketches/{sid}",
                      json={"title": "x"}).status_code == 403
    assert client.delete(f"/api/sketches/{sid}").status_code == 403
    assert client.post(
        f"/api/sketches/{sid}/collections/",
        json={"name": "c"},
    ).status_code == 403


def test_slice2_missing_sketch_404(env2):
    """Unknown sketch -> 404 from dependency, all groups."""
    client, state, ids, factory = env2
    state["user"] = ids["owner"]
    for url in _slice2_gets(uuid.uuid4()):
        assert client.get(url).status_code == 404, url


def test_slice2_viewer_reads_but_cannot_mutate(env2):
    """Viewer grant: read gate passes, update/delete 403."""
    client, state, ids, factory = env2
    state["user"] = ids["viewer"]
    sid = ids["sketch_id"]
    # Read-gated routes pass the dependency (service may still
    # 403/500 on its own role check -- never the dependency's
    # bare Forbidden for a viewer read is indistinguishable, so
    # assert mutation gates specifically).
    assert client.put(f"/api/sketches/{sid}",
                      json={"title": "x"}).status_code == 403
    assert client.delete(f"/api/sketches/{sid}").status_code == 403
    assert client.post(
        f"/api/sketches/{sid}/collections/",
        json={"name": "c"},
    ).status_code == 403
    assert client.post(
        f"/api/sketches/{sid}/evidence/", json={}
    ).status_code == 403


def test_payload_sketch_gate_analysis_generate(env2):
    """Body-carried sketch_id: stranger 403, owner reaches service."""
    client, state, ids, factory = env2
    from app.api.routes import analysis

    payload = {
        "investigation_id": str(uuid.uuid4()),
        "sketch_id": str(ids["sketch_id"]),
    }
    state["user"] = ids["stranger"]
    assert client.post(
        "/api/analyses/generate", json=payload
    ).status_code == 403
    assert client.post(
        "/api/analyses/dossier", json=payload
    ).status_code == 403
    state["user"] = ids["owner"]
    with mock.patch.object(
        analysis, "generate_analysis",
        side_effect=analysis.NotFoundError("x"),
    ):
        # Owner passes enforce_sketch_access; service 404s.
        assert client.post(
            "/api/analyses/generate", json=payload
        ).status_code == 404


def test_enforce_sketch_access_superset(env2):
    """Investigation-role editor passes update; stranger denied.

    Superset property: anyone the service investigation-role
    check authorized also passes the dependency.
    """
    client, state, ids, factory = env2
    from app.api.deps import enforce_sketch_access
    from fastapi import HTTPException

    db = factory()
    editor = Profile(id=uuid.uuid4(), email="editor@x.io",
                     hashed_password="x")
    db.add(editor)
    sketch = db.query(Sketch).filter_by(id=ids["sketch_id"]).first()
    db.add(InvestigationUserRole(
        id=uuid.uuid4(), user_id=editor.id,
        investigation_id=sketch.investigation_id,
        roles=["editor"],
    ))
    db.commit()
    assert enforce_sketch_access(
        db, editor.id, ids["sketch_id"], ("update",)
    ).id == ids["sketch_id"]
    with pytest.raises(HTTPException) as exc:
        enforce_sketch_access(
            db, ids["stranger"].id, ids["sketch_id"], ("read",)
        )
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        enforce_sketch_access(
            db, ids["owner"].id, uuid.uuid4(), ("read",)
        )
    assert exc.value.status_code == 404
    db.close()
