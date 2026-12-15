"""Undo/redo routes for graph edits (Ctrl+Z / Ctrl+Shift+Z).

Mounted under /api/sketches/{sketch_id}/undo (stack + undo) and
/api/sketches/{sketch_id}/redo. Undo/redo require update
permission on the sketch's investigation and are written to the
Activity feed by the service.
"""
from typing import Optional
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
    create_undo_service,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


class UndoRequest(BaseModel):
    """Optional explicit action to undo/redo (default: stack head)."""

    action_id: Optional[str] = None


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


@router.get("/{sketch_id}/undo/stack")
def get_undo_stack(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Current undo/redo heads plus recent action history."""
    try:
        return create_undo_service(db).get_stack(sketch_id, current_user.id)
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/undo")
def undo_action(
    sketch_id: UUID,
    body: Optional[UndoRequest] = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Undo the newest in-effect graph edit."""
    try:
        return create_undo_service(db).undo(
            sketch_id, current_user.id,
            action_id=(body.action_id if body else None),
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/redo")
def redo_action(
    sketch_id: UUID,
    body: Optional[UndoRequest] = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Re-apply the next undone graph edit."""
    try:
        return create_undo_service(db).redo(
            sketch_id, current_user.id,
            action_id=(body.action_id if body else None),
        )
    except Exception as e:
        _handle_errors(e)
