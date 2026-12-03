"""Cross-investigation entity search (Ctrl+P quick open).

GET /api/search?q=... searches node labels and property values
across every sketch in every investigation the user can read.
Permission scoping is structural (accessible investigations only).
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import create_global_search_service

from app.api.deps import get_current_user

router = APIRouter()


@router.get("")
def search_entities(
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Search entities across all investigations the user can read."""
    try:
        return create_global_search_service(db).search(
            current_user.id, q, limit=limit
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Search failed: {e}")
