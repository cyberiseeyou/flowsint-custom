"""Shared helpers for Advanced Collections service tests.

Builds the minimal Postgres fixture (Profile / Investigation / Sketch /
InvestigationUserRole) directly on the in-memory SQLite db_session --
no factory_boy -- and provides a fake Neo4j graph for UUID validation.
"""

from uuid import uuid4

from flowsint_core.core.graph import GraphData, GraphEdge, GraphNode, NodeMetadata
from flowsint_core.core.models import (
    Investigation,
    InvestigationUserRole,
    Profile,
    Sketch,
)
from flowsint_core.core.types import Role


def make_sketch(db_session, roles=None):
    """Create a user, investigation, sketch, and role entry.

    Returns (user_id, sketch_id). Default role is OWNER.
    """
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
    return user.id, sketch.id


def make_node(uuid, label="Person", node_type="individual", properties=None):
    return GraphNode(
        id=f"4:{uuid}:0",
        uuid=uuid,
        nodeLabel=label,
        nodeType=node_type,
        nodeMetadata=NodeMetadata(),
        nodeProperties=properties or {},
    )


def make_edge(uuid, source, target, label="RELATED_TO"):
    return GraphEdge(
        id=f"5:{uuid}:0",
        uuid=uuid,
        source=source,
        target=target,
        label=label,
    )


class FakeGraphService:
    """Stand-in for the Neo4j graph service (no Neo4j needed)."""

    def __init__(self, graph):
        self._graph = graph

    def get_sketch_graph(self):
        return self._graph


def fake_graph_factory(graph):
    """Build a graph_service_factory returning the given GraphData."""
    return lambda sketch_id, **kwargs: FakeGraphService(graph)


def family_graph():
    """Small graph: 2 Conders + 1 other person, all at one address.

    Nodes: Malcolm + Rhonda Conder (individuals), Denise Dunkley
    (individual), 1911 Spang Ave (location). Edges: LIVES_AT from each
    person to the location, plus a RELATED_TO between the Conders.
    """
    malcolm = "11111111-1111-1111-1111-111111111111"
    rhonda = "22222222-2222-2222-2222-222222222222"
    denise = "33333333-3333-3333-3333-333333333333"
    address = "44444444-4444-4444-4444-444444444444"
    lives1 = "55555555-5555-5555-5555-555555555555"
    lives2 = "66666666-6666-6666-6666-666666666666"
    lives3 = "77777777-7777-7777-7777-777777777777"
    related = "88888888-8888-8888-8888-888888888888"
    nodes = [
        make_node(
            malcolm,
            "Malcolm Conder",
            "individual",
            {"first_name": "Malcolm", "last_name": "Conder"},
        ),
        make_node(
            rhonda,
            "Rhonda Conder",
            "individual",
            {"first_name": "Rhonda", "last_name": "Conder"},
        ),
        make_node(
            denise,
            "Denise Dunkley",
            "individual",
            {"first_name": "Denise", "last_name": "Dunkley"},
        ),
        make_node(address, "1911 Spang Ave", "location", {}),
    ]
    edges = [
        make_edge(lives1, nodes[0].id, nodes[3].id, "LIVES_AT"),
        make_edge(lives2, nodes[1].id, nodes[3].id, "LIVES_AT"),
        make_edge(lives3, nodes[2].id, nodes[3].id, "LIVES_AT"),
        make_edge(related, nodes[0].id, nodes[1].id, "RELATED_TO"),
    ]
    return GraphData(nodes=nodes, edges=edges)
