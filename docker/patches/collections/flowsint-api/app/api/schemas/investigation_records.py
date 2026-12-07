"""Schemas for investigation records: subjects, jobs, merge
candidates, audit events, and observations."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, UUID4

from flowsint_core.core.enums import (
    AuditActorType,
    EnrichmentJobStatus,
    InformationClassification,
    InvestigationRole,
    MergeCandidateStatus,
)

from .base import ORMBase


class SubjectDesignate(BaseModel):
    node_uuid: str
    role: InvestigationRole
    notes: Optional[str] = None


class SubjectRead(ORMBase):
    id: UUID4
    investigation_id: Optional[UUID4] = None
    sketch_id: UUID4
    node_uuid: str
    node_label: Optional[str] = None
    role: InvestigationRole
    enrichment_allowed: bool
    designated_by: Optional[UUID4] = None
    designated_via: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class EnrichmentJobRead(ORMBase):
    id: UUID4
    investigation_id: Optional[UUID4] = None
    sketch_id: UUID4
    celery_task_id: Optional[str] = None
    enricher_name: str
    target_node_uuids: List[str] = []
    target_labels: Optional[List[str]] = None
    status: EnrichmentJobStatus
    records_returned: Optional[int] = None
    nodes_before: Optional[int] = None
    nodes_after: Optional[int] = None
    edges_before: Optional[int] = None
    edges_after: Optional[int] = None
    error: Optional[str] = None
    # Structured outcome for INCOMPLETE jobs (reason, sources
    # checked/unchecked, suggested prerequisite enrichers).
    outcome: Optional[Dict[str, Any]] = None
    created_by: Optional[UUID4] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime


class MergeCandidateCreate(BaseModel):
    node_a_uuid: str
    node_b_uuid: str
    node_a_label: Optional[str] = None
    node_b_label: Optional[str] = None
    confidence: Optional[float] = None
    matching_identifiers: List[Any] = []
    conflicting_identifiers: List[Any] = []
    reasons: List[str] = []
    decision_source: Optional[str] = None


class MergeCandidateRead(ORMBase):
    id: UUID4
    sketch_id: UUID4
    node_a_uuid: str
    node_b_uuid: str
    node_a_label: Optional[str] = None
    node_b_label: Optional[str] = None
    confidence: Optional[float] = None
    matching_identifiers: List[Any] = []
    conflicting_identifiers: List[Any] = []
    reasons: List[str] = []
    decision_source: Optional[str] = None
    status: MergeCandidateStatus
    decided_by: Optional[UUID4] = None
    decided_at: Optional[datetime] = None
    merge_operation_id: Optional[str] = None
    execution_result: Optional[dict] = None
    created_at: datetime
    updated_at: datetime


class MergeCandidateDecision(BaseModel):
    approve: bool


class MergeExecutionReport(BaseModel):
    status: str
    merge_operation_id: Optional[str] = None
    warnings: List[str] = []
    result: Optional[dict] = None


class AuditEventRead(ORMBase):
    id: UUID4
    investigation_id: Optional[UUID4] = None
    sketch_id: Optional[UUID4] = None
    actor_type: AuditActorType
    actor_id: Optional[UUID4] = None
    action: str
    target_type: Optional[str] = None
    target_id: Optional[str] = None
    details: Optional[dict] = None
    created_at: datetime


class ObservationRead(ORMBase):
    id: UUID4
    sketch_id: UUID4
    node_uuid: str
    property_name: str
    value_text: Optional[str] = None
    value_json: Optional[Any] = None
    source: str
    classification: InformationClassification
    source_reported_at: Optional[datetime] = None
    collected_at: datetime
    enrichment_job_id: Optional[UUID4] = None
    evidence_id: Optional[UUID4] = None
    created_at: datetime
