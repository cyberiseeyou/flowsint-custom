from .base import ORMBase
from pydantic import UUID4, BaseModel
from typing import Optional
from datetime import datetime
from typing import List, Optional, Dict, Any


class FlowCreate(BaseModel):
    name: str
    description: Optional[str] = None
    category: Optional[List[str]] = None
    flow_schema: Optional[Dict[str, Any]] = None


class FlowRead(ORMBase):
    id: UUID4
    name: str
    description: Optional[str]
    category: Optional[List[str]]
    flow_schema: Optional[Dict[str, Any]]
    created_at: datetime
    last_updated_at: datetime
    # List enrichment (populated by GET /flows; null elsewhere):
    # derived from flow_schema + the newest visible execution.
    input_type: Optional[str] = None
    step_count: Optional[int] = None
    seeded: Optional[bool] = None
    last_execution: Optional[Dict[str, Any]] = None


class FlowStepExecutionRead(BaseModel):
    id: str
    branch_id: str
    branch_name: Optional[str]
    node_id: str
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
