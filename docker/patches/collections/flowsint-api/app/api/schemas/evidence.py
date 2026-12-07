from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, UUID4

from flowsint_core.core.enums import EvidenceTargetType

from .base import ORMBase


class EvidenceCreate(BaseModel):
    title: str
    source_type: Optional[str] = None
    source_url: Optional[str] = None
    source_urls: Optional[List[str]] = None
    payload_ref: Optional[str] = None
    description: Optional[str] = None


class EvidenceUpdate(BaseModel):
    title: Optional[str] = None
    source_type: Optional[str] = None
    source_url: Optional[str] = None
    source_urls: Optional[List[str]] = None
    payload_ref: Optional[str] = None
    description: Optional[str] = None


class EvidenceRead(ORMBase):
    id: UUID4
    sketch_id: Optional[UUID4] = None
    title: str
    source_type: Optional[str]
    source_url: Optional[str]
    # All source URLs the run consulted (source_url is primary).
    source_urls: Optional[List[str]] = None
    # Raw-payload reference: scan id, job id, or record
    # Document uuid behind this evidence.
    payload_ref: Optional[str] = None
    # Structured run outcome for auto-created evidence (status,
    # counts, sources checked/unchecked, gate scorecard,
    # reason/error); null for investigator-created records.
    outcome: Optional[Dict[str, Any]] = None
    description: Optional[str]
    collected_at: datetime
    created_by: Optional[UUID4]
    enrichment_job_id: Optional[UUID4] = None


class EvidenceLinkCreate(BaseModel):
    target_type: EvidenceTargetType
    target_uuid: str
    link_type: Optional[str] = None


class EvidenceLinkRead(ORMBase):
    id: UUID4
    evidence_id: UUID4
    target_type: EvidenceTargetType
    target_uuid: str
    link_type: Optional[str]
    created_at: datetime
