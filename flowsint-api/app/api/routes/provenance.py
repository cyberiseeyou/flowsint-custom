"""Provenance routes for the inspector (Details | Evidence | History).

Mounted under /api/sketches/{sketch_id}/nodes/{node_id}/provenance
and /api/sketches/{sketch_id}/edges/{edge_id}/provenance. Read-only
aggregations over the graph, observations, jobs, and activity.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_provenance_service,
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
    raise e


@router.get("/{sketch_id}/nodes/{node_id}/provenance")
def get_node_provenance(
    sketch_id: UUID,
    node_id: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Provenance payload for one node (uuid or element id)."""
    try:
        return create_provenance_service(db).get_node_provenance(
            sketch_id, current_user.id, node_id
        )
    except Exception as e:
        _handle_errors(e)


@router.get("/{sketch_id}/edges/{edge_id}/provenance")
def get_edge_provenance(
    sketch_id: UUID,
    edge_id: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Provenance payload for one edge (uuid or element id)."""
    try:
        return create_provenance_service(db).get_edge_provenance(
            sketch_id, current_user.id, edge_id
        )
    except Exception as e:
        _handle_errors(e)
