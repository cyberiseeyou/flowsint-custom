"""Wrong-person exclusion routes.

Mounted under /api/sketches/{sketch_id}/exclusions. An exclusion
records that a matched candidate is not the subject: the
verification gate blocks that fingerprint forever, and the
candidate's fan-out is soft-deleted (restorable via revoke).
"""
from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_exclusion_service,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


class CreateExclusionRequest(BaseModel):
    """Exclude a graphed node or an explicit fingerprint."""

    node_id: Optional[str] = None
    fingerprint: Optional[Dict[str, Any]] = None
    reason: Optional[str] = None


def _handle_errors(e: Exception):
    if isinstance(e, NotFoundError):
        raise HTTPException(status_code=404, detail=str(e))
    if isinstance(e, PermissionDeniedError):
        raise HTTPException(status_code=403, detail="Forbidden")
    if isinstance(e, ValidationError):
        raise HTTPException(status_code=400, detail=str(e))
    if isinstance(e, DatabaseError):
        raise HTTPException(status_code=500, detail=str(e))
    raise e


@router.get("/{sketch_id}/exclusions")
def list_exclusions(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """All wrong-person exclusions for the sketch."""
    try:
        return create_exclusion_service(db).list_exclusions(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/exclusions")
def create_exclusion(
    sketch_id: UUID,
    body: CreateExclusionRequest,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Exclude a wrong-person candidate; soft-deletes its fan-out."""
    try:
        return create_exclusion_service(db).create_exclusion(
            sketch_id,
            current_user.id,
            node_id=body.node_id,
            fingerprint=body.fingerprint,
            reason=body.reason or "",
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/exclusions/{exclusion_id}/revoke")
def revoke_exclusion(
    sketch_id: UUID,
    exclusion_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Revoke an exclusion and restore its soft-deleted snapshot."""
    try:
        return create_exclusion_service(db).revoke_exclusion(
            sketch_id, exclusion_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)
