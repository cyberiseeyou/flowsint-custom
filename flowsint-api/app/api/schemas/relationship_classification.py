from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, UUID4

from flowsint_core.core.enums import ClassificationKind, VerificationStatus

from .base import ORMBase


class ClassificationCreate(BaseModel):
    relationship_uuid: str
    label: Optional[str] = None
    classification: ClassificationKind
    custom_type: Optional[str] = None
    verification_status: Optional[VerificationStatus] = None
    confidence_source: Optional[str] = None
    confidence_credibility: Optional[int] = None
    notes: Optional[str] = None
    valid_from: Optional[date] = None
    valid_until: Optional[date] = None


class ClassificationUpdate(BaseModel):
    label: Optional[str] = None
    classification: Optional[ClassificationKind] = None
    custom_type: Optional[str] = None
    verification_status: Optional[VerificationStatus] = None
    confidence_source: Optional[str] = None
    confidence_credibility: Optional[int] = None
    notes: Optional[str] = None
    valid_from: Optional[date] = None
    valid_until: Optional[date] = None


class ClassificationRead(ORMBase):
    id: UUID4
    sketch_id: Optional[UUID4] = None
    relationship_uuid: str
    label: str
    classification: ClassificationKind
    custom_type: Optional[str]
    verification_status: VerificationStatus
    confidence_source: Optional[str]
    confidence_credibility: Optional[int]
    notes: Optional[str]
    valid_from: Optional[date] = None
    valid_until: Optional[date] = None
    classified_by: Optional[UUID4]
    created_at: datetime
    updated_at: datetime
