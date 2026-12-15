"""Sketch-wide command routes: resolve-all merges, geocode-all,
imagery-all, and structured export.

Mounted under /api/sketches/{sketch_id}/... alongside the activity
and investigation-record routers. The same commands back the
command palette and the AI chat tools through
``SketchCommandsService``.
"""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_sketch_commands_service,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


def _handle_errors(e: Exception):
    if isinstance(e, NotFoundError):
        raise HTTPException(status_code=404, detail=str(e))
    if isinstance(e, PermissionDeniedError):
        raise HTTPException(status_code=403, detail="Forbidden")
    if isinstance(e, ValidationError):
        raise HTTPException(status_code=400, detail=str(e))
    if isinstance(e, ConflictError):
        raise HTTPException(status_code=409, detail=str(e))
    if isinstance(e, DatabaseError):
        raise HTTPException(status_code=500, detail=str(e))
    raise HTTPException(status_code=500, detail=str(e))


@router.post("/{sketch_id}/commands/resolve-all-merges")
def resolve_all_merges(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Check every person for duplicates (candidates only)."""
    try:
        return create_sketch_commands_service(db).resolve_all_merges(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/commands/geocode-all")
def geocode_all(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Launch geocoding for every address missing coordinates."""
    try:
        return create_sketch_commands_service(db).geocode_all(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/commands/imagery-all")
def imagery_all(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Launch map-imagery capture for every street address."""
    try:
        return create_sketch_commands_service(db).imagery_all(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/commands/repair-names")
def repair_names(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Backfill-repair defective person name fields (initial+surname)."""
    try:
        return create_sketch_commands_service(db).repair_names(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/commands/derive-name-variants")
def derive_name_variants(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Derive surname variants from marriage/divorce evidence (Track J3)."""
    try:
        return create_sketch_commands_service(db).derive_name_variants(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/commands/dedup-partials")
def dedup_partials(
    sketch_id: UUID,
    dry_run: bool = Query(True),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Reconcile partial data: fuller values absorb lesser ones.

    Defaults to a dry run (plan only); pass dry_run=false to
    apply. Ambiguous partials are reported, never guessed.
    """
    try:
        return create_sketch_commands_service(db).dedup_partials(
            sketch_id, current_user.id, dry_run=dry_run
        )
    except Exception as e:
        _handle_errors(e)


@router.post("/{sketch_id}/commands/resync-properties")
def resync_properties(
    sketch_id: UUID,
    dry_run: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Recompute person properties (addresses/phones/emails) from the graph."""
    try:
        return create_sketch_commands_service(db).resync_properties(
            sketch_id, current_user.id, dry_run=dry_run
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/{sketch_id}/export/structured")
def export_structured(
    sketch_id: UUID,
    format: str = Query("json", pattern="^(json|csv)$"),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Download the structured sketch export (JSON or CSV zip)."""
    try:
        service = create_sketch_commands_service(db)
        if format == "csv":
            payload, filename = service.export_csv_zip(
                sketch_id, current_user.id
            )
            return Response(
                content=payload,
                media_type="application/zip",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"'
                },
            )
        export = service.build_export(sketch_id, current_user.id)
        filename = service.export_json_filename(sketch_id)
        return JSONResponse(
            content=export,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"'
            },
        )
    except Exception as e:
        _handle_errors(e)
