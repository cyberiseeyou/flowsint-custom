from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, UUID4

from flowsint_core.core.enums import (
    CollectionMemberType,
    SuggestionStatus,
)

from .base import ORMBase


class CollectionCreate(BaseModel):
    name: str
    description: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    parent_collection_id: Optional[UUID4] = None


class CollectionUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None


class CollectionMove(BaseModel):
    parent_collection_id: Optional[UUID4] = None


class CollectionRead(ORMBase):
    id: UUID4
    sketch_id: UUID4
    parent_collection_id: Optional[UUID4]
    name: str
    description: Optional[str]
    color: Optional[str]
    icon: Optional[str]
    is_automatic: bool
    created_by: Optional[UUID4]
    created_at: datetime
    updated_at: datetime


class MemberAdd(BaseModel):
    member_type: CollectionMemberType
    member_id: str


class MemberRead(ORMBase):
    id: UUID4
    collection_id: UUID4
    member_type: CollectionMemberType
    member_id: str
    added_by: Optional[UUID4]
    added_at: datetime


class SuggestionRead(ORMBase):
    id: UUID4
    sketch_id: UUID4
    suggested_name: str
    rule_name: str
    member_uuids: List[Dict[str, Any]]
    confidence_source: Optional[str]
    confidence_credibility: Optional[int]
    status: SuggestionStatus
    reviewed_by: Optional[UUID4]
    created_at: datetime
