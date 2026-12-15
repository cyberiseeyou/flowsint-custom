"""Tests: individual_to_merge caller identity via sketch owner.

The hardened host API requires X-Flowsint-Token; the Celery
enricher resolves identity from the sketch owner in Postgres,
fail-closed and audit-logged. Run:
python -m pytest tests/test_merge_enricher_identity.py -q
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("AUTH_SECRET", "test-secret-for-merge-identity")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("NEO4J_URI_BOLT", "bolt://localhost:7687")
os.environ.setdefault("NEO4J_USERNAME", "neo4j")
os.environ.setdefault("NEO4J_PASSWORD", "test")
for _rel in ("flowsint-core/src", "flowsint-enrichers/src",
             "flowsint-types/src"):
    _p = str(ROOT / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pytest  # noqa: E402
from jose import jwt  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from flowsint_core.core import postgre_db  # noqa: E402
from flowsint_core.core.auth import ALGORITHM, AUTH_SECRET  # noqa: E402
from flowsint_core.core.models import (  # noqa: E402
    AuditEvent, Base, Investigation, Profile, Sketch,
)
from flowsint_enrichers.individual import individual_to_merge as mod  # noqa: E402


@pytest.fixture()
def db_factory(monkeypatch):
    """In-memory DB wired into postgre_db.SessionLocal."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    tables = [Profile.__table__, Investigation.__table__,
              Sketch.__table__, AuditEvent.__table__]
    Base.metadata.create_all(engine, tables=tables)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(postgre_db, "SessionLocal", factory)
    return factory


def _seed(factory, owner_email="owner@example.com", with_owner=True):
    """Create profile/investigation/sketch; return sketch id str."""
    db = factory()
    profile = Profile(id=uuid.uuid4(), email=owner_email,
                      hashed_password="x")
    inv = Investigation(id=uuid.uuid4(), name="case",
                        owner_id=profile.id if with_owner else None)
    sketch = Sketch(id=uuid.uuid4(), title="s",
                    owner_id=profile.id if with_owner else None,
                    investigation_id=inv.id)
    db.add_all([profile, inv, sketch])
    db.commit()
    sid = str(sketch.id)
    db.close()
    return sid


def test_owner_identity_mints_token_and_audits(db_factory):
    """Owner lookup yields JWT (sub=email) + one AuditEvent."""
    sid = _seed(db_factory)
    identity, error = mod._resolve_sketch_owner_identity(sid)
    assert error is None and identity is not None
    assert identity["email"] == "owner@example.com"
    claims = jwt.decode(identity["headers"]["X-Flowsint-Token"],
                        AUTH_SECRET, algorithms=[ALGORITHM],
                        options={"verify_aud": False})
    assert claims["sub"] == "owner@example.com"
    assert claims["purpose"] == "host_merge"
    db = db_factory()
    events = db.query(AuditEvent).all()
    assert len(events) == 1
    assert events[0].action == "merge_enricher_caller_identity"
    assert str(events[0].sketch_id) == sid
    assert events[0].details["source"] == "sketch_owner_db_lookup"
    db.close()


@pytest.mark.parametrize("sid", [None, "", "not-a-uuid", str(uuid.uuid4())])
def test_fail_closed_bad_or_missing_sketch(db_factory, sid):
    """No sketch / unknown sketch -> error, no identity."""
    identity, error = mod._resolve_sketch_owner_identity(sid)
    assert identity is None and error


def test_fail_closed_sketch_without_owner(db_factory):
    """Ownerless sketch -> error (never impersonate anyone)."""
    sid = _seed(db_factory, with_owner=False)
    identity, error = mod._resolve_sketch_owner_identity(sid)
    assert identity is None and "no owner" in error


def test_run_on_host_forwards_headers_and_email(db_factory):
    """_run_on_host sends X-Flowsint-Token + legacy email field."""
    sid = _seed(db_factory)
    enricher = mod.IndividualToMergeEnricher(sketch_id=sid)
    with mock.patch.object(
        mod, "host_api_post", return_value=(200, {"merges": []})
    ) as post:
        outcome, error = enricher._run_on_host(sid, "4:abc")
    assert error is None and outcome == {"merges": []}
    args, kwargs = post.call_args
    assert args[0] == "/trigger-merge"
    assert args[1]["requester_email"] == "owner@example.com"
    assert kwargs["headers"]["X-Flowsint-Token"]


def test_run_on_host_never_calls_host_without_identity(db_factory):
    """Unknown sketch -> host not called, error surfaces."""
    enricher = mod.IndividualToMergeEnricher(sketch_id=str(uuid.uuid4()))
    with mock.patch.object(mod, "host_api_post") as post:
        outcome, error = enricher._run_on_host(enricher.sketch_id, None)
    assert outcome is None and error
    post.assert_not_called()


def test_overlay_copy_matches_package():
    """enrichers/ overlay copy stays byte-identical."""
    pkg = (ROOT / "flowsint-enrichers/src/flowsint_enrichers"
           "/individual/individual_to_merge.py").read_bytes()
    overlay = (ROOT / "enrichers/individual"
               "/individual_to_merge.py").read_bytes()
    assert pkg == overlay
