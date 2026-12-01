"""Route tests for the Advanced Collections API (Phase 2).

Uses the api TestClient with an in-memory SQLite db (see conftest).
The Neo4j graph is faked by monkeypatching the graph service factory
in collection_base so no live Neo4j connection is attempted.
"""

from uuid import uuid4

import pytest

from flowsint_core.core.auth import create_access_token
from flowsint_core.core.graph import GraphData, GraphEdge, GraphNode, NodeMetadata
from flowsint_core.core.models import (
    Investigation,
    InvestigationUserRole,
    Profile,
    Sketch,
)
from flowsint_core.core.types import Role


NODE_UUID = "11111111-1111-1111-1111-111111111111"
EDGE_UUID = "88888888-8888-8888-8888-888888888888"


def _graph():
    node = GraphNode(
        id="4:abc:0",
        uuid=NODE_UUID,
        nodeLabel="Malcolm Conder",
        nodeType="individual",
        nodeMetadata=NodeMetadata(),
        nodeProperties={"first_name": "Malcolm", "last_name": "Conder"},
    )
    other = GraphNode(
        id="4:def:0",
        uuid="22222222-2222-2222-2222-222222222222",
        nodeLabel="Rhonda Conder",
        nodeType="individual",
        nodeMetadata=NodeMetadata(),
        nodeProperties={"first_name": "Rhonda", "last_name": "Conder"},
    )
    edge = GraphEdge(
        id="5:abc:0",
        uuid=EDGE_UUID,
        source=node.id,
        target=other.id,
        label="RELATED_TO",
    )
    return GraphData(nodes=[node, other], edges=[edge])


class _FakeGraphService:
    def __init__(self, graph):
        self._graph = graph

    def get_sketch_graph(self):
        return self._graph


@pytest.fixture(autouse=True)
def _fake_graph(monkeypatch):
    graph = _graph()
    monkeypatch.setattr(
        "flowsint_core.core.services.collection_base.create_graph_service",
        lambda sketch_id, **kwargs: _FakeGraphService(graph),
    )


def _setup(db_session, roles=None):
    """Create owner user, investigation, sketch, role. Returns (user, sketch)."""
    user = Profile(email=f"user-{uuid4().hex[:8]}@example.com", hashed_password="x")
    db_session.add(user)
    db_session.flush()
    investigation = Investigation(
        name="Test investigation", description="", owner_id=user.id
    )
    db_session.add(investigation)
    db_session.flush()
    sketch = Sketch(
        title="Test sketch",
        description="",
        investigation_id=investigation.id,
        owner_id=user.id,
    )
    db_session.add(sketch)
    db_session.flush()
    db_session.add(
        InvestigationUserRole(
            user_id=user.id,
            investigation_id=investigation.id,
            roles=roles if roles is not None else [Role.OWNER],
        )
    )
    db_session.commit()
    return user, sketch


def _auth(user):
    return {"Authorization": f"Bearer {create_access_token({'sub': user.email})}"}


def test_create_and_get_collection(client, db_session):
    user, sketch = _setup(db_session)
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/",
        json={"name": "Conder family"},
        headers=_auth(user),
    )
    assert res.status_code == 201, res.text
    collection_id = res.json()["id"]
    assert res.json()["name"] == "Conder family"
    res = client.get(
        f"/api/sketches/{sketch.id}/collections/{collection_id}",
        headers=_auth(user),
    )
    assert res.status_code == 200
    assert res.json()["id"] == collection_id


def test_add_member_unknown_uuid_is_400(client, db_session):
    user, sketch = _setup(db_session)
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/",
        json={"name": "People"},
        headers=_auth(user),
    )
    collection_id = res.json()["id"]
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/{collection_id}/members",
        json={
            "member_type": "node",
            "member_id": "99999999-9999-9999-9999-999999999999",
        },
        headers=_auth(user),
    )
    assert res.status_code == 400, res.text


def test_add_member_known_uuid_is_201(client, db_session):
    user, sketch = _setup(db_session)
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/",
        json={"name": "People"},
        headers=_auth(user),
    )
    collection_id = res.json()["id"]
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/{collection_id}/members",
        json={"member_type": "node", "member_id": NODE_UUID},
        headers=_auth(user),
    )
    assert res.status_code == 201, res.text
    assert res.json()["member_id"] == NODE_UUID


def test_viewer_cannot_create_collection(client, db_session):
    user, sketch = _setup(db_session, roles=[Role.VIEWER])
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/",
        json={"name": "Nope"},
        headers=_auth(user),
    )
    assert res.status_code == 403, res.text


def test_unauthenticated_is_401(client, db_session):
    _, sketch = _setup(db_session)
    res = client.get(f"/api/sketches/{sketch.id}/collections/")
    assert res.status_code == 401


def test_classify_fills_label_and_rejects_bad_confidence(client, db_session):
    user, sketch = _setup(db_session)
    res = client.post(
        f"/api/sketches/{sketch.id}/relationship-classifications/",
        json={
            "relationship_uuid": EDGE_UUID,
            "classification": "family",
            "confidence_source": "B",
            "confidence_credibility": 4,
        },
        headers=_auth(user),
    )
    assert res.status_code == 200, res.text
    assert res.json()["label"] == "RELATED_TO"
    res = client.post(
        f"/api/sketches/{sketch.id}/relationship-classifications/",
        json={
            "relationship_uuid": EDGE_UUID,
            "classification": "family",
            "confidence_source": "G",
        },
        headers=_auth(user),
    )
    assert res.status_code == 400, res.text


def test_suggestions_generate_and_accept(client, db_session):
    user, sketch = _setup(db_session)
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/suggestions/generate",
        headers=_auth(user),
    )
    assert res.status_code == 201, res.text
    suggestions = res.json()
    assert len(suggestions) >= 1
    family = next(s for s in suggestions if s["rule_name"] == "family_name")
    res = client.post(
        f"/api/sketches/{sketch.id}/collections/suggestions/{family['id']}/accept",
        headers=_auth(user),
    )
    assert res.status_code == 201, res.text
    assert res.json()["is_automatic"] is True
    assert "Conder" in res.json()["name"]


def test_evidence_create_link_unlink(client, db_session):
    user, sketch = _setup(db_session)
    res = client.post(
        f"/api/sketches/{sketch.id}/evidence/",
        json={"title": "Marriage license", "source_type": "document"},
        headers=_auth(user),
    )
    assert res.status_code == 201, res.text
    evidence_id = res.json()["id"]
    res = client.post(
        f"/api/sketches/{sketch.id}/evidence/{evidence_id}/links",
        json={"target_type": "node", "target_uuid": NODE_UUID},
        headers=_auth(user),
    )
    assert res.status_code == 201, res.text
    res = client.get(
        f"/api/sketches/{sketch.id}/evidence/target/node/{NODE_UUID}",
        headers=_auth(user),
    )
    assert res.status_code == 200
    assert [r["id"] for r in res.json()] == [evidence_id]
    res = client.delete(
        f"/api/sketches/{sketch.id}/evidence/{evidence_id}/links/node/{NODE_UUID}",
        headers=_auth(user),
    )
    assert res.status_code == 204, res.text
    # The record still exists after unlinking.
    res = client.get(
        f"/api/sketches/{sketch.id}/evidence/{evidence_id}",
        headers=_auth(user),
    )
    assert res.status_code == 200
