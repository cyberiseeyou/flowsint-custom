"""Derivation lineage routes (flow layout + enricher tree).

Mounted under /api/sketches/{sketch_id}/lineage and
/api/sketches/{sketch_id}/enricher-tree. Both are read-only views
over the graph + enrichment job history.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_lineage_service,
    create_timeline_service,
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
    if isinstance(e, DatabaseError):
        raise HTTPException(status_code=500, detail=str(e))
    # Surface unexpected failures with detail so the UI can
    # show what broke (and offer retry) instead of a bare 500.
    raise HTTPException(
        status_code=500, detail=f"Lineage computation failed: {e}"
    )


@router.get("/{sketch_id}/lineage")
def get_lineage(
    sketch_id: UUID,
    limit: int = Query(10000, ge=1, le=50000),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Parent map + depths for the top-down flow layout."""
    try:
        return create_lineage_service(db).get_lineage(
            sketch_id, current_user.id, limit=limit
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/{sketch_id}/timeline")
def get_timeline(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Coordinated timeline: events, lanes, highlights, activity."""
    try:
        return create_timeline_service(db).get_timeline(
            sketch_id, current_user.id
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/{sketch_id}/enricher-tree")
def get_enricher_tree(
    sketch_id: UUID,
    limit: int = Query(10000, ge=1, le=50000),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Enricher -> run/target -> created nodes tree.

    ``limit`` caps the job history considered; the response
    carries ``truncated: true`` when older jobs were cut.
    """
    try:
        return create_lineage_service(db).get_enricher_tree(
            sketch_id, current_user.id, limit=limit
        )
    except Exception as e:
        _handle_errors(e)
