"""
Graph-related type definitions.

This module contains Pydantic models for graph nodes, edges, and related data structures.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Union

# from flowsint_types import FlowsintType
from pydantic import BaseModel, Field

GraphDict = Dict[str, Any]


class NodeMetadata(BaseModel):
    created_at: datetime = Field(default_factory=datetime.now)

    class Config:
        extra = "allow"


class GraphNode(BaseModel):
    """
    Represents object that's being manipulated in the frontend, and throughout the app.
    It represents a complete node object, close to what is stored in the neo4j db.
    """

    id: Optional[str]
    # Durable UUID stored as a Neo4j property (uuid). Unlike `id`, which is
    # the Neo4j elementId and is not stable across dump/restore, this value
    # is the permanent reference used by PostgreSQL (collections, evidence).
    uuid: Optional[str] = None
    nodeLabel: str
    nodeType: str
    nodeSize: Optional[int] = None
    nodeColor: Optional[str] = None
    nodeIcon: Optional[str] = None
    nodeImage: Optional[str] = None
    nodeFlag: Optional[str] = None
    nodeShape: Optional[str] = None

    nodeMetadata: NodeMetadata
    nodeProperties: Any

    x: Optional[float] = 100.0
    y: Optional[float] = 100.0


def node_props_dict(node: "GraphNode") -> Dict[str, Any]:
    """Return a node's properties as a plain dict.

    ``nodeProperties`` holds the deserialized FlowsintType entity
    (a pydantic object), not a dict — callers must not call
    ``.get()`` or ``dict()`` on it directly.
    """
    props = getattr(node, "nodeProperties", None)
    if props is None:
        return {}
    if isinstance(props, dict):
        return dict(props)
    if hasattr(props, "model_dump"):
        return props.model_dump(mode="json", serialize_as_any=True)
    return dict(vars(props))


class GraphEdge(BaseModel):
    id: str
    # Durable UUID stored as a Neo4j property (uuid). See GraphNode.uuid.
    uuid: Optional[str] = None
    source: str
    target: str
    label: str
    date: Optional[str] = None
    caption: Optional[str] = None
    type: Optional[str] = None
    weight: Optional[float] = None
    confidence_level: Optional[Union[float, str]] = None
    # Relationship properties stored on the Neo4j edge (provenance:
    # collected_at, source, information_classification, ...). Internal
    # keys (uuid, sketch_id, match descriptors) are filtered out on read.
    properties: Dict[str, Any] = Field(default_factory=dict)


class GraphData(BaseModel):
    nodes: List[GraphNode]
    edges: List[GraphEdge]
