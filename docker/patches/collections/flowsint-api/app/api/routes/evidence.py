"""Evidence API routes (Advanced Collections, Phase 2).

Mounted under /api/sketches/{sketch_id}/evidence. Evidence records
are linked to graph nodes, relationships, or collections by durable
UUID. Unlinking never deletes the record or the target.
"""

from typing import List
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from flowsint_core.core.enums import EvidenceTargetType
from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_evidence_service,
)

from app.api.deps import get_current_user, require_sketch_access
from app.api.schemas.evidence import (
    EvidenceCreate,
    EvidenceLinkCreate,
    EvidenceLinkRead,
    EvidenceRead,
    EvidenceUpdate,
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
    if isinstance(e, ConflictError):
        raise HTTPException(status_code=409, detail=str(e))
    if isinstance(e, DatabaseError):
        raise HTTPException(status_code=500, detail=str(e))
    raise e


@router.post("/", response_model=EvidenceRead, status_code=status.HTTP_201_CREATED)
@update_sketch_timestamp
def create_record(
    sketch_id: UUID,
    data: EvidenceCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_evidence_service(db)
    try:
        return service.create_record(
            sketch_id=sketch_id,
            user_id=current_user.id,
            title=data.title,
            source_type=data.source_type,
            source_url=data.source_url,
            description=data.description,
            source_urls=data.source_urls,
            payload_ref=data.payload_ref,
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/", response_model=List[EvidenceRead])
def list_records(
    sketch_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_evidence_service(db)
    try:
        return service.list_records(sketch_id, current_user.id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/target/{target_type}/{target_uuid}", response_model=List[EvidenceRead])
def list_by_target(
    sketch_id: UUID,
    target_type: str,
    target_uuid: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    try:
        target_type_enum = EvidenceTargetType(target_type)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown target type: {target_type}")
    service = create_evidence_service(db)
    try:
        return service.list_by_target(
            sketch_id, current_user.id, target_type_enum, target_uuid
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/{evidence_id}", response_model=EvidenceRead)
def get_record(
    sketch_id: UUID,
    evidence_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_evidence_service(db)
    try:
        return service.get_record(sketch_id, current_user.id, evidence_id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.put("/{evidence_id}", response_model=EvidenceRead)
@update_sketch_timestamp
def update_record(
    sketch_id: UUID,
    evidence_id: UUID,
    data: EvidenceUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_evidence_service(db)
    try:
        return service.update_record(
            sketch_id, current_user.id, evidence_id, data.model_dump(exclude_unset=True)
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/{evidence_id}/links", response_model=List[EvidenceLinkRead])
def list_links(
    sketch_id: UUID,
    evidence_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_evidence_service(db)
    try:
        return service.list_links(sketch_id, current_user.id, evidence_id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.post(
    "/{evidence_id}/links",
    response_model=EvidenceLinkRead,
    status_code=status.HTTP_201_CREATED,
)
@update_sketch_timestamp
def link_evidence(
    sketch_id: UUID,
    evidence_id: UUID,
    data: EvidenceLinkCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_evidence_service(db)
    try:
        return service.link_evidence(
            sketch_id,
            current_user.id,
            evidence_id,
            data.target_type,
            data.target_uuid,
            data.link_type,
        )
    except (
        NotFoundError,
        PermissionDeniedError,
        ValidationError,
        ConflictError,
        DatabaseError,
    ) as e:
        _handle_errors(e)


@router.delete("/{evidence_id}/links/{target_type}/{target_uuid}", status_code=204)
@update_sketch_timestamp
def unlink_evidence(
    sketch_id: UUID,
    evidence_id: UUID,
    target_type: str,
    target_uuid: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    try:
        target_type_enum = EvidenceTargetType(target_type)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown target type: {target_type}")
    service = create_evidence_service(db)
    try:
        service.unlink_evidence(
            sketch_id, current_user.id, evidence_id, target_type_enum, target_uuid
        )
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)
