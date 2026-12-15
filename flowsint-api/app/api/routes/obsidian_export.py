"""Obsidian export routes (T76): launch, status, zip download.

Mounted under /api/sketches/{sketch_id}/export/... The export runs
as a Celery job (``export_obsidian``); lifecycle events appear in
the sketch activity feed. Path mode writes under the server
exports root only (traversal rejected in the service).
"""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_obsidian_export_service,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


class ObsidianExportRequest(BaseModel):
    """Export launch options."""

    mode: str = "zip"
    subdir: Optional[str] = None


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


@router.post("/{sketch_id}/export/obsidian")
def launch_obsidian_export(
    sketch_id: UUID,
    payload: Optional[ObsidianExportRequest] = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))  # zip export is read-level in service; path mode re-checked there
    ),
):
    """Queue an Obsidian export job for the sketch."""
    try:
        return create_obsidian_export_service(db).launch_export(
            sketch_id,
            current_user.id,
            mode=payload.mode if payload else "zip",
            subdir=payload.subdir if payload else None,
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/{sketch_id}/export/obsidian/{task_id}")
def obsidian_export_status(
    sketch_id: UUID,
    task_id: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Status (and summary when finished) of an export job."""
    try:
        return create_obsidian_export_service(db).export_status(
            sketch_id, current_user.id, task_id
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/{sketch_id}/export/obsidian/{task_id}/download")
def obsidian_export_download(
    sketch_id: UUID,
    task_id: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Download the finished export zip."""
    try:
        zip_path = create_obsidian_export_service(db).export_download_path(
            sketch_id, current_user.id, task_id
        )
    except Exception as e:
        _handle_errors(e)
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"flowsint-obsidian-{sketch_id}.zip",
    )
