"""Tests for the 2026-12-15 security-review fixes (Track SECURITY).

Covers, without a live Postgres/Neo4j/host API:

- media routes: session access requires sketch read access (403
  for a non-member, 401 anonymous), signed URLs still authorize,
  and an empty AUTH_SECRET fails closed with 503 on mint/verify
  instead of signing with a known-empty key;
- deps.require_sketch_access / has_sketch_access against an
  in-memory SQLite database with the real ORM models;
- graph repository Cypher identifier validation (labels, rel
  types, property keys) and batch edge MERGE identity being
  sketch_id only with properties in $props;
- host_api_client default (10, 120) timeout;
- JSONB variant on the named models.py columns (PostgreSQL
  dialect compiles JSONB, SQLite keeps JSON);
- docker-compose.dev.yml carries no hardcoded host paths or
  tailnet IPs.

Run: python -m pytest tests/test_security_review_fixes.py -q
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]

# Env required at import time by flowsint-core (celery config,
# auth, postgre_db engine creation). Set before importing app code.
os.environ.setdefault("AUTH_SECRET", "test-secret-for-security-tests")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DATABASE_URL", "sqlite://")

for _rel in ("flowsint-core/src", "flowsint-api", "flowsint-enrichers/src"):
    _path = str(ROOT / _rel)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.dialects import postgresql, sqlite  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.api import deps  # noqa: E402
from app.api.routes import media  # noqa: E402
from flowsint_core.core.graph.repository import (  # noqa: E402
    Neo4jGraphRepository,
    validate_cypher_identifier,
    validate_property_keys,
)
from flowsint_core.core.models import (  # noqa: E402
    AuditEvent,
    Base,
    ContradictionReview,
    EnrichmentJob,
    Investigation,
    InvestigationUserRole,
    MergeCandidate,
    Observation,
    Profile,
    Sketch,
)
from flowsint_core.core.types import Role  # noqa: E402
from flowsint_enrichers import host_api_client  # noqa: E402


# ------------------------------------------------------------------ fixtures


@pytest.fixture()
def db() -> Any:
    """In-memory SQLite session with the real schema."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture()
def people(db: Any) -> Dict[str, Any]:
    """Owner, investigation viewer, and outsider around one sketch."""
    owner = Profile(email="owner@example.com", hashed_password="x")
    viewer = Profile(email="viewer@example.com", hashed_password="x")
    outsider = Profile(email="outsider@example.com", hashed_password="x")
    investigation = Investigation(name="case", owner_id=owner.id)
    db.add_all([owner, viewer, outsider, investigation])
    db.flush()
    sketch = Sketch(
        title="sketch",
        owner_id=owner.id,
        investigation_id=investigation.id,
    )
    db.add(sketch)
    db.flush()
    db.add(
        InvestigationUserRole(
            user_id=viewer.id,
            investigation_id=investigation.id,
            roles=[Role.VIEWER],
        )
    )
    db.commit()
    return {
        "owner": owner,
        "viewer": viewer,
        "outsider": outsider,
        "sketch": sketch,
    }


# ------------------------------------------------------------- sketch access


def test_has_sketch_access_owner_viewer_outsider(
    db: Any, people: Dict[str, Any]
) -> None:
    """Owner and investigation viewer read; outsider does not."""
    sketch_id = people["sketch"].id
    assert deps.has_sketch_access(db, people["owner"].id, sketch_id)
    assert deps.has_sketch_access(db, people["viewer"].id, sketch_id)
    assert not deps.has_sketch_access(db, people["outsider"].id, sketch_id)
    # Viewer role is read-only.
    assert not deps.has_sketch_access(
        db, people["viewer"].id, sketch_id, ("update",)
    )
    # Missing sketch fails closed.
    assert not deps.has_sketch_access(db, people["owner"].id, uuid.uuid4())


def test_require_sketch_access_dependency(
    db: Any, people: Dict[str, Any]
) -> None:
    """The dependency returns the sketch or raises 403/404."""
    dependency = deps.require_sketch_access()
    sketch = dependency(
        sketch_id=people["sketch"].id,
        current_user=people["viewer"],
        db=db,
    )
    assert sketch.id == people["sketch"].id
    with pytest.raises(HTTPException) as exc:
        dependency(
            sketch_id=people["sketch"].id,
            current_user=people["outsider"],
            db=db,
        )
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        dependency(
            sketch_id=uuid.uuid4(),
            current_user=people["owner"],
            db=db,
        )
    assert exc.value.status_code == 404


def test_optional_sketch_access_anonymous_is_false(
    db: Any, people: Dict[str, Any]
) -> None:
    """No session -> no sketch access (signed URL decides)."""
    assert not deps.get_optional_sketch_access(
        sketch_id=people["sketch"].id, current_user=None, db=db
    )
    assert deps.get_optional_sketch_access(
        sketch_id=people["sketch"].id,
        current_user=people["owner"],
        db=db,
    )


# --------------------------------------------------------------------- media


@pytest.fixture()
def media_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, str]:
    """One imagery file under a temp media root."""
    sketch_id = str(uuid.uuid4())
    location = str(uuid.uuid4())
    filename = "satellite-abcdef012345.png"
    folder = tmp_path / "imagery" / sketch_id / location
    folder.mkdir(parents=True)
    (folder / filename).write_bytes(b"\x89PNG")
    monkeypatch.setattr(media, "MEDIA_ROOT", tmp_path)
    monkeypatch.setenv("AUTH_SECRET", "media-test-secret")
    return {
        "sketch_id": sketch_id,
        "location": location,
        "filename": filename,
    }


def _get_imagery(
    media_file: Dict[str, str],
    sig: Any = None,
    current_user: Any = None,
    sketch_access: bool = False,
) -> Any:
    """Call the imagery route function directly."""
    return media.get_imagery(
        sketch_id=uuid.UUID(media_file["sketch_id"]),
        location_uuid=media_file["location"],
        filename=media_file["filename"],
        sig=sig,
        current_user=current_user,
        sketch_access=sketch_access,
    )


def test_media_signed_url_authorizes_without_session(
    media_file: Dict[str, str],
) -> None:
    """Capability URL still works for <img> tags."""
    sig = media.media_signature(
        media_file["sketch_id"],
        media_file["location"],
        media_file["filename"],
    )
    response = _get_imagery(media_file, sig=sig)
    assert response.status_code == 200


def test_media_session_without_sketch_access_is_403(
    media_file: Dict[str, str],
) -> None:
    """Any authenticated user is no longer enough."""
    user = SimpleNamespace(id=uuid.uuid4())
    with pytest.raises(HTTPException) as exc:
        _get_imagery(media_file, current_user=user, sketch_access=False)
    assert exc.value.status_code == 403


def test_media_session_with_sketch_access_ok(
    media_file: Dict[str, str],
) -> None:
    """Sketch member session reads without a signature."""
    user = SimpleNamespace(id=uuid.uuid4())
    response = _get_imagery(
        media_file, current_user=user, sketch_access=True
    )
    assert response.status_code == 200


def test_media_anonymous_unsigned_is_401(
    media_file: Dict[str, str],
) -> None:
    """No signature and no session stays rejected."""
    with pytest.raises(HTTPException) as exc:
        _get_imagery(media_file)
    assert exc.value.status_code == 401


def test_media_empty_secret_fails_closed_503(
    media_file: Dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty AUTH_SECRET: mint and verify refuse with 503."""
    monkeypatch.setenv("AUTH_SECRET", "")
    with pytest.raises(HTTPException) as exc:
        media.media_signature("s", "l", "f")
    assert exc.value.status_code == 503
    with pytest.raises(HTTPException) as exc:
        media.evidence_signature("s", "n", "f")
    assert exc.value.status_code == 503
    # Verify path: a presented signature cannot be checked, so the
    # route fails closed instead of comparing against an
    # empty-key HMAC anyone could forge.
    with pytest.raises(HTTPException) as exc:
        _get_imagery(media_file, sig="0" * 32)
    assert exc.value.status_code == 503


# ---------------------------------------------------------- graph repository


class _FakeConnection:
    """Records queries instead of talking to Neo4j."""

    def __init__(self) -> None:
        self.batches: List[Any] = []
        self.queries: List[Any] = []

    def execute_batch(self, operations: Any) -> List[Any]:
        self.batches.append(operations)
        return []

    def query(self, cypher: str, params: Dict[str, Any]) -> List[Any]:
        self.queries.append((cypher, params))
        return [{"id": "1", "rel": {}, "data": {}}]

    def execute_write(self, cypher: str, params: Dict[str, Any]) -> None:
        self.queries.append((cypher, params))


def _repo() -> Any:
    """Repository wired to a fake connection."""
    return Neo4jGraphRepository(neo4j_connection=_FakeConnection())


@pytest.mark.parametrize(
    "bad",
    [
        "Individual} DETACH DELETE n //",
        "HAS SPACE",
        "9Lives",
        "label`",
        "",
        None,
        42,
    ],
)
def test_cypher_identifier_validation_rejects_injection(bad: Any) -> None:
    """Labels/rel types must be plain identifiers."""
    with pytest.raises(ValueError):
        validate_cypher_identifier(bad, "node label")


def test_cypher_identifier_validation_accepts_normal() -> None:
    """Ordinary labels and UPPER_SNAKE rel types pass."""
    assert validate_cypher_identifier("Individual", "node label") == "Individual"
    assert validate_cypher_identifier("RELATED_TO", "rel") == "RELATED_TO"


def test_property_key_validation() -> None:
    """Dotted flat keys pass; injection-shaped keys fail."""
    validate_property_keys(
        ["nodeLabel", "nodeProperties.first_name", "sketch_id"], "node"
    )
    for bad in ["a b", "a} SET n.x=1 //", "a..b", ".a", "a.", ""]:
        with pytest.raises(ValueError):
            validate_property_keys([bad], "node")


def test_build_node_query_rejects_bad_label() -> None:
    """Node MERGE cannot interpolate a crafted nodeType."""
    repo = _repo()
    with pytest.raises(ValueError):
        repo._build_node_query(
            {"nodeType": "X} DETACH DELETE n //", "nodeLabel": "y"},
            sketch_id="s1",
        )


def test_build_relationship_query_rejects_bad_rel_label() -> None:
    """Relationship MERGE cannot interpolate a crafted rel_label."""
    repo = _repo()
    with pytest.raises(ValueError):
        repo._build_relationship_query(
            {
                "from_type": "Individual",
                "from_label": "a",
                "to_type": "Individual",
                "to_label": "b",
                "rel_label": "R]->(x) DETACH DELETE x //",
            },
            sketch_id="s1",
        )


def test_batch_edges_merge_on_sketch_id_only() -> None:
    """Batch edge identity is sketch_id; props ride in $props."""
    repo = _repo()
    result = repo.batch_create_edges_by_element_id(
        [
            {
                "from_element_id": "1",
                "to_element_id": "2",
                "rel_label": "RELATED_TO",
                "source": "test",
                "confidence": 0.9,
            }
        ],
        sketch_id="sketch-1",
    )
    assert result["edges_created"] == 1
    query, params = repo._connection.batches[0][0]
    assert "MERGE (from)-[r:`RELATED_TO` {sketch_id: $sketch_id_0}]->(to)" in query
    assert "SET r += $props_0" in query
    # No property key is interpolated into the query text.
    assert "confidence:" not in query
    assert params["props_0"]["confidence"] == 0.9
    assert params["props_0"]["sketch_id"] == "sketch-1"


def test_batch_edges_reject_bad_rel_label_and_keys() -> None:
    """Crafted rel label / property key become per-edge errors."""
    repo = _repo()
    result = repo.batch_create_edges_by_element_id(
        [
            {
                "from_element_id": "1",
                "to_element_id": "2",
                "rel_label": "R`]->(x) DETACH DELETE x //",
            },
            {
                "from_element_id": "1",
                "to_element_id": "2",
                "rel_label": "RELATED_TO",
                "bad key": 1,
            },
        ],
        sketch_id="sketch-1",
    )
    assert result["edges_created"] == 0
    assert len(result["errors"]) == 2


def test_create_relationship_by_element_id_validates_label() -> None:
    """Single-edge path validates the rel label too."""
    repo = _repo()
    with pytest.raises(ValueError):
        repo.create_relationship_by_element_id(
            "1", "2", "BAD LABEL", sketch_id="s1"
        )
    repo.create_relationship_by_element_id(
        "1", "2", "RELATED_TO", sketch_id="s1",
        properties={"source": "test"},
    )
    query, params = repo._connection.queries[-1]
    assert "{sketch_id: $sketch_id}" in query
    assert params["extra_props"] == {"source": "test"}


# ------------------------------------------------------------ host API client


def test_host_api_client_default_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """post() defaults to timeout=(10, 120), caller may override."""
    monkeypatch.setenv("TPS_HOST_API_TOKEN", "token")
    captured: Dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> str:
        captured.update(kwargs)
        return "ok"

    monkeypatch.setattr(host_api_client.requests, "post", fake_post)
    assert host_api_client.post("http://host/api") == "ok"
    assert captured["timeout"] == (10, 120)
    host_api_client.post("http://host/api", timeout=5)
    assert captured["timeout"] == 5


# --------------------------------------------------------------------- JSONB


@pytest.mark.parametrize(
    "model,column",
    [
        (AuditEvent, "details"),
        (EnrichmentJob, "target_node_uuids"),
        (EnrichmentJob, "outcome"),
        (Observation, "value_json"),
        (MergeCandidate, "matching_identifiers"),
        (ContradictionReview, "verdict"),
    ],
)
def test_named_columns_are_jsonb_on_postgres(model: Any, column: str) -> None:
    """Named columns compile JSONB on PG, plain JSON on SQLite."""
    col_type = model.__table__.c[column].type
    assert col_type.compile(dialect=postgresql.dialect()) == "JSONB"
    assert col_type.compile(dialect=sqlite.dialect()) == "JSON"


# -------------------------------------------------------------------- compose


def test_compose_has_no_hardcoded_host_paths_or_ips() -> None:
    """docker-compose.dev.yml uses env vars, not one machine."""
    text = (ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")
    assert "/home/elliot" not in text
    assert "100.76.40.93" not in text
    assert "100.87.217.110" not in text
    assert "FLOWSINT_IMAGERY_HOST_PATH" in text
    assert "FLOWSINT_EVIDENCE_HOST_PATH" in text
    assert "CELERY_DATABASE_URL" in text
