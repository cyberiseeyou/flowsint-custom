"""Watchlists API: create/list/check identifier watchlists.

Watchlists are disabled by default; a check snapshots occurrences
from the global-entity registry and diffs against the baseline.
"""
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Watchlist
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services.watchlists import WatchlistService

from app.api.deps import get_current_user

router = APIRouter()


class WatchlistCreate(BaseModel):
    """Create-watchlist request body."""

    name: str = Field(..., min_length=1, max_length=300)
    identifier_kind: str = Field("name", max_length=32)
    identifiers: List[str] = Field(default_factory=list)
    investigation_id: Optional[UUID] = None
    enabled: bool = False


def _serialize(row: Watchlist) -> dict:
    """Serialize a watchlist row for the API."""
    return {
        "id": str(row.id),
        "name": row.name,
        "identifier_kind": row.identifier_kind,
        "identifiers": list(row.identifiers or []),
        "investigation_id": str(row.investigation_id) if row.investigation_id else None,
        "enabled": bool(row.enabled),
        "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.post("")
def create_watchlist(
    body: WatchlistCreate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Create a watchlist owned by the current user."""
    row = WatchlistService(db).create(
        owner_id=current_user.id,
        name=body.name,
        kind=body.identifier_kind,
        identifiers=body.identifiers,
        investigation_id=body.investigation_id,
        enabled=body.enabled,
    )
    return _serialize(row)


@router.get("")
def list_watchlists(
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """List the current user's watchlists."""
    return [_serialize(r) for r in WatchlistService(db).list_for_owner(current_user.id)]


@router.post("/{watchlist_id}/check")
def check_watchlist(
    watchlist_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Run one check now and return the occurrence diff."""
    row = (
        db.query(Watchlist)
        .filter_by(id=watchlist_id, owner_id=current_user.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return WatchlistService(db).check(row)
