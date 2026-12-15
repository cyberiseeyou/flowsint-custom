"""Relationship classification API routes (Advanced Collections, Phase 2).

Mounted under /api/sketches/{sketch_id}/relationship-classifications.
One classification row per relationship (durable Neo4j uuid).
POST is an upsert: classifying again updates the row in place.
"""

from typing import List
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_relationship_classification_service,
)

from app.api.deps import get_current_user, require_sketch_access
from app.api.schemas.relationship_classification import (
    ClassificationCreate,
    ClassificationRead,
    ClassificationUpdate,
)
from app.api.sketch_utils import update_sketch_timestamp

router = APIRouter()


def _handle_errors(e: Exception):
    """Map service exceptions to HTTP responses (sketches.py pattern)."""
    if isinstance(e, NotFoundError):
        raise HTTPException(status_code=404, detail=str(e))
    if isinstance(e, PermissionDeniedError):
        raise HTTPException(status_code=403, detail="Forbidden")
    if isinstance(e, ValidationError):
        raise HTTPException(status_code=400, detail=str(e))
    if isinstance(e, DatabaseError):
        raise HTTPException(status_code=500, detail=str(e))
    raise e


@router.post("/", response_model=ClassificationRead)
@update_sketch_timestamp
def classify(
    sketch_id: UUID,
    data: ClassificationCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Create or update the classification for one relationship."""
    service = create_relationship_classification_service(db)
    try:
        return service.classify(
            sketch_id=sketch_id,
            user_id=current_user.id,
            relationship_uuid=data.relationship_uuid,
            classification=data.classification,
            label=data.label,
            custom_type=data.custom_type,
            verification_status=data.verification_status,
            confidence_source=data.confidence_source,
            confidence_credibility=data.confidence_credibility,
            notes=data.notes,
            valid_from=data.valid_from,
            valid_until=data.valid_until,
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/", response_model=List[ClassificationRead])
def list_classifications(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_relationship_classification_service(db)
    try:
        return service.list_classifications(sketch_id, current_user.id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/{relationship_uuid}", response_model=ClassificationRead)
def get_classification(
    sketch_id: UUID,
    relationship_uuid: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_relationship_classification_service(db)
    try:
        return service.get_classification(sketch_id, current_user.id, relationship_uuid)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.put("/{relationship_uuid}", response_model=ClassificationRead)
@update_sketch_timestamp
def update_classification(
    sketch_id: UUID,
    relationship_uuid: str,
    data: ClassificationUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    """Update a classification; fields left out keep their values."""
    service = create_relationship_classification_service(db)
    try:
        existing = service.get_classification(
            sketch_id, current_user.id, relationship_uuid
        )
        return service.classify(
            sketch_id=sketch_id,
            user_id=current_user.id,
            relationship_uuid=relationship_uuid,
            classification=data.classification or existing.classification,
            label=data.label if data.label is not None else existing.label,
            custom_type=data.custom_type
            if data.custom_type is not None
            else existing.custom_type,
            verification_status=data.verification_status
            if data.verification_status is not None
            else existing.verification_status,
            confidence_source=data.confidence_source
            if data.confidence_source is not None
            else existing.confidence_source,
            confidence_credibility=data.confidence_credibility
            if data.confidence_credibility is not None
            else existing.confidence_credibility,
            notes=data.notes if data.notes is not None else existing.notes,
            valid_from=data.valid_from if data.valid_from is not None else existing.valid_from,
            valid_until=data.valid_until if data.valid_until is not None else existing.valid_until,
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)
