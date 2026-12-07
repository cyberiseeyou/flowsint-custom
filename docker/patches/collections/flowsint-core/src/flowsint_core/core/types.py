"""
Core type definitions.

This module contains Pydantic models for core types like events, flows, and roles.
Graph-related types are in flowsint_core.core.graph.types.
"""

import enum
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from .enums import EventLevel


class Event(BaseModel):
    id: str = Field(..., description="Unique identifier for the event")
    sketch_id: str = Field(..., description="ID of the sketch")
    type: EventLevel = Field(..., description="Type of event")
    payload: Dict[str, Any] = Field(..., description="Payload of the event")
    created_at: datetime = Field(
        default_factory=datetime.now, description="Timestamp when the event was created"
    )


class FlowNode(BaseModel):
    """Represents a node in a transformation flow with position and data."""

    id: str = Field(..., description="Unique identifier for the node", title="Node ID")
    data: Dict[str, Any] = Field(
        ..., description="Data payload associated with the node", title="Node Data"
    )
    position: Optional[Dict[str, float]] = Field(
        None, description="X and Y coordinates for node positioning", title="Position"
    )
    type: Optional[str] = Field(
        None,
        description="Type of node (e.g., input, output, process)",
        title="Node Type",
    )


class FlowEdge(BaseModel):
    """Represents an edge connecting two nodes in a transformation flow."""

    id: str = Field(..., description="Unique identifier for the edge", title="Edge ID")
    data: Optional[Dict[str, Any]] = Field(
        None, description="Data payload associated with the edge", title="Edge Data"
    )
    source: str = Field(..., description="ID of the source node", title="Source Node")
    target: str = Field(..., description="ID of the target node", title="Target Node")
    sourceHandle: Optional[str] = Field(
        None, description="Handle ID on the source node", title="Source Handle"
    )
    targetHandle: Optional[str] = Field(
        None, description="Handle ID on the target node", title="Target Handle"
    )


class FlowStep(BaseModel):
    """Represents a single step in an enrichment flow with execution status.

    Conditional recipes (Wave 3) add three things: a stable
    ``step_id`` (persistent UUID assigned by the editor, so
    execution history survives renames), an optional display
    ``label``, and ``conditions`` evaluated before execution
    (see ``flowsint_core.core.flow_conditions``). A
    ``condition`` step is an If node: it routes its inputs to
    a pass or fail track; ``route`` records which track the
    branch containing this step took (set at branch-compute
    time from the outgoing edge's handle).
    """

    nodeId: str = Field(..., description="ID of the associated node", title="Node ID")
    step_id: Optional[str] = Field(
        None,
        description="Stable step UUID (survives renames/reordering)",
        title="Step ID",
    )
    label: Optional[str] = Field(
        None, description="Investigator-facing step name", title="Step Label"
    )
    conditions: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="Step conditions evaluated before execution",
        title="Conditions",
    )
    route: Optional[Literal["pass", "fail"]] = Field(
        None,
        description="For condition steps: track this branch took",
        title="Condition Route",
    )
    params: Optional[Dict[str, Any]] = Field(
        None, description="Parameters for the step", title="Parameters"
    )
    type: Literal["type", "enricher", "condition", "error"] = Field(
        ...,
        description="Type of step - type transformation, enricher, or condition",
        title="Step Type",
    )
    inputs: Dict[str, Any] = Field(
        ..., description="Input data for this step", title="Inputs"
    )
    outputs: Dict[str, Any] = Field(
        ..., description="Output data from this step", title="Outputs"
    )
    status: Literal["pending", "processing", "completed", "error"] = Field(
        ..., description="Current execution status of the step", title="Status"
    )
    branchId: str = Field(
        ..., description="ID of the branch this step belongs to", title="Branch ID"
    )
    depth: int = Field(
        ..., description="Depth level of this step in the flow", title="Depth"
    )


class FlowBranch(BaseModel):
    """Represents a branch containing a sequence of enrichment steps."""

    id: str = Field(
        ..., description="Unique identifier for the branch", title="Branch ID"
    )
    name: str = Field(
        ..., description="Human-readable name of the branch", title="Branch Name"
    )
    steps: List[FlowStep] = Field(
        ..., description="List of steps in this branch", title="Steps"
    )


class Role(str, enum.Enum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"
