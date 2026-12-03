from .base import ORMBase
from pydantic import UUID4, BaseModel, Field
from typing import Optional
from datetime import datetime
from typing import List, Optional, Dict, Any


class FlowCreate(BaseModel):
    name: str
    description: Optional[str] = None
    category: Optional[List[str]] = None
    flow_schema: Optional[Dict[str, Any]] = None
    # Per-step input cap (fan-out bound). None = env/default
    # (200); 0 = unlimited.
    max_step_inputs: Optional[int] = Field(default=None, ge=0)


class FlowRead(ORMBase):
    id: UUID4
    name: str
    description: Optional[str]
    category: Optional[List[str]]
    flow_schema: Optional[Dict[str, Any]]
    max_step_inputs: Optional[int] = None
    created_at: datetime
    last_updated_at: datetime
    # List enrichment (populated by GET /flows; null elsewhere):
    # derived from flow_schema + the newest visible execution.
    input_type: Optional[str] = None
    step_count: Optional[int] = None
    seeded: Optional[bool] = None
    last_execution: Optional[Dict[str, Any]] = None
    # The cap that will actually apply at launch (flow setting
    # resolved through env/default); 0 = unlimited.
    effective_max_step_inputs: Optional[int] = None


class FlowStepExecutionRead(BaseModel):
    id: str
    branch_id: str
    branch_name: Optional[str]
    node_id: str
    # Stable step UUID + display-name snapshot (conditional
    # recipes); null on executions recorded before step IDs.
    flow_step_id: Optional[str] = None
    step_label: Optional[str] = None
    enricher_name: str
    job_id: Optional[str]
    step_index: int
    depth: int
    status: str
    cache_hit: bool
    items_in: Optional[int]
    items_out: Optional[int]
    created_node_count: Optional[int]
    created_edge_count: Optional[int]
    created_node_ids: List[str]
    input_summary: Optional[Dict[str, Any]]
    output_summary: Optional[Dict[str, Any]]
    # Inputs held back by the per-step cap (reason input_cap)
    # and the derived over-budget flag for this step.
    skipped_input_count: Optional[int] = None
    skipped_input_summary: Optional[Dict[str, Any]] = None
    # Step-condition evaluation (per-condition counts, machine
    # skip reasons, If-track route); null without conditions.
    condition_summary: Optional[Dict[str, Any]] = None
    timed_out: bool = False
    error: Optional[str]
    started_at: Optional[str]
    completed_at: Optional[str]
    duration_ms: Optional[int]


class FlowExecutionRead(BaseModel):
    id: str
    flow_id: Optional[str]
    flow_name: str
    sketch_id: str
    investigation_id: Optional[str]
    celery_task_id: Optional[str]
    status: str
    target_node_uuids: List[str]
    target_labels: List[str]
    # Effective per-step input cap snapshotted at launch.
    max_step_inputs: Optional[int] = None
    summary: Optional[Dict[str, Any]]
    error: Optional[str]
    created_by: Optional[str]
    created_at: Optional[str]
    started_at: Optional[str]
    completed_at: Optional[str]
    duration_ms: Optional[int]
    steps: Optional[List[FlowStepExecutionRead]] = None


class FlowSeedResult(BaseModel):
    name: str
    action: str
    flow_id: str


class FlowUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[List[str]] = None
    flow_schema: Optional[Dict[str, Any]] = None
    max_step_inputs: Optional[int] = Field(default=None, ge=0)
