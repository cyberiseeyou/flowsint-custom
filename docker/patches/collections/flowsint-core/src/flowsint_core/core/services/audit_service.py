"""Audit history service.

Every consequential action in an investigation — role designations,
merge decisions, enrichment job lifecycle, graph-changing AI tool
calls — writes one AuditEvent. PostgreSQL is the durable history;
node-level audit notes remain a convenience view.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import AuditActorType
from ..models import AuditEvent
from ..repositories import AuditEventRepository, SketchRepository
from .base import BaseService


class AuditService(BaseService):
    """Append-only audit recording and sketch-scoped reads."""

    def __init__(self, db: Session, audit_repo: AuditEventRepository,
                 sketch_repo: SketchRepository, investigation_repo=None, **kwargs):
        super().__init__(db, **kwargs)
        self._audit_repo = audit_repo
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo

    def record(
        self,
        action: str,
        actor_type: AuditActorType = AuditActorType.SYSTEM,
        actor_id: Optional[UUID] = None,
        sketch_id: Optional[UUID] = None,
        investigation_id: Optional[UUID] = None,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        commit: bool = True,
    ) -> AuditEvent:
        """Append one audit event; resolves investigation from sketch."""
        if investigation_id is None and sketch_id is not None:
            sketch = self._sketch_repo.get_by_id(sketch_id)
            if sketch is not None:
                investigation_id = sketch.investigation_id
        event = AuditEvent(
            investigation_id=investigation_id,
            sketch_id=sketch_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details or {},
        )
        self._audit_repo.add(event)
        if commit:
            self._commit()
            self._refresh(event)
        return event

    def list_for_sketch(self, sketch_id: UUID, user_id: UUID,
                        limit: int = 200) -> List[AuditEvent]:
        """Audit events for a sketch the caller may read."""
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            from .exceptions import NotFoundError

            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["read"])
        return self._audit_repo.get_by_sketch(sketch_id, limit=limit)


def create_audit_service(db: Session) -> AuditService:
    from ..repositories import InvestigationRepository

    return AuditService(
        db, AuditEventRepository(db), SketchRepository(db),
        InvestigationRepository(db),
    )
