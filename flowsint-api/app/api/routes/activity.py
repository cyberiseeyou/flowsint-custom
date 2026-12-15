"""AI-activity routes: live feed reads and investigator stop controls.

Mounted under /api/sketches/{sketch_id}/... alongside the other
sketch-scoped routers. The activity feed makes AI work visible
while it happens (running enrichers, chat tool calls, assistant
reasoning, post-enrichment reviews) and gives the investigator
per-job and sketch-wide stop controls.
"""
from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_activity_service,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


class StopAllRequest(BaseModel):
    """Optional investigator-supplied reason for stopping AI work."""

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


@router.get("/{sketch_id}/activity")
def get_activity(
    sketch_id: UUID,
    since: Optional[datetime] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Recent activity events plus the live running summary."""
    try:
        return create_activity_service(db).list_for_sketch(
            sketch_id, current_user.id, since=since, limit=limit
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/jobs/{job_id}/cancel")
def cancel_job(
    sketch_id: UUID,
    job_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Cancel one queued/running enrichment job."""
    try:
        return create_activity_service(db).cancel_job(
            sketch_id, job_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/ai/stop-all")
def stop_all_ai(
    sketch_id: UUID,
    payload: Optional[StopAllRequest] = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Stop all AI work on the sketch (jobs + automatic follow-ups)."""
    try:
        return create_activity_service(db).stop_all(
            sketch_id,
            current_user.id,
            reason=payload.reason if payload else None,
        )
    except Exception as e:
        _handle_errors(e)
