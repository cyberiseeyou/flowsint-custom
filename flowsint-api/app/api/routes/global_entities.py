"""Global entities API: previously-seen lookup and sketch overlaps.

GET /api/global-entities/lookup?kind=phone&value=... — where has
this identifier been seen? GET /api/global-entities/sketches/
{sketch_id}/overlaps — entities shared with other sketches.
Overlaps are review leads; nothing merges automatically.
"""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services.global_entities import GlobalEntityService

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


@router.get("/lookup")
def lookup_entity(
    value: str = Query(..., min_length=1, max_length=300),
    kind: str = Query("auto", max_length=32),
    exclude_sketch_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Previously-seen lookup for one identifier."""
    try:
        return GlobalEntityService(db).previously_seen(
            kind, value, exclude_sketch_id=exclude_sketch_id
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Lookup failed: {e}")


@router.get("/sketches/{sketch_id}/overlaps")
def sketch_overlaps(
    sketch_id: UUID,
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Entities in this sketch that also appear in other sketches."""
    try:
        return {
            "sketch_id": str(sketch_id),
            "overlaps": GlobalEntityService(db).find_overlaps(sketch_id, limit),
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Overlaps failed: {e}")
