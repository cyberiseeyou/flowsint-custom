"""Collections API routes (Advanced Collections, Phase 2).

Mounted under /api/sketches/{sketch_id}/collections. Collections
organize graph objects by durable Neo4j uuid without modifying
investigative facts. Suggestion endpoints live on this router too:
they propose collections for one sketch.
"""

from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from flowsint_core.core.enums import CollectionMemberType, SuggestionStatus
from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    create_collection_service,
    create_collection_suggestion_service,
)

from app.api.deps import get_current_user, require_sketch_access
from app.api.schemas.collection import (
    CollectionCreate,
    CollectionMove,
    CollectionRead,
    CollectionUpdate,
    MemberAdd,
    MemberRead,
    SuggestionRead,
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


# --- Suggestions (registered before /{collection_id} so the literal
# "suggestions" segment is not captured as a collection id). ---


@router.post(
    "/suggestions/generate",
    response_model=List[SuggestionRead],
    status_code=status.HTTP_201_CREATED,
)
@update_sketch_timestamp
def generate_suggestions(
    sketch_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_suggestion_service(db)
    try:
        return service.generate_suggestions(sketch_id, current_user.id)
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/suggestions", response_model=List[SuggestionRead])
def list_suggestions(
    sketch_id: UUID,
    status: Optional[SuggestionStatus] = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_collection_suggestion_service(db)
    try:
        return service.list_suggestions(sketch_id, current_user.id, status)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/suggestions/{suggestion_id}", response_model=SuggestionRead)
def get_suggestion(
    sketch_id: UUID,
    suggestion_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_collection_suggestion_service(db)
    try:
        return service.get_suggestion(sketch_id, current_user.id, suggestion_id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.post(
    "/suggestions/{suggestion_id}/accept",
    response_model=CollectionRead,
    status_code=status.HTTP_201_CREATED,
)
@update_sketch_timestamp
def accept_suggestion(
    sketch_id: UUID,
    suggestion_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_suggestion_service(db)
    try:
        return service.accept_suggestion(sketch_id, current_user.id, suggestion_id)
    except (
        NotFoundError,
        PermissionDeniedError,
        ValidationError,
        ConflictError,
        DatabaseError,
    ) as e:
        _handle_errors(e)


@router.post("/suggestions/{suggestion_id}/reject", response_model=SuggestionRead)
@update_sketch_timestamp
def reject_suggestion(
    sketch_id: UUID,
    suggestion_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_suggestion_service(db)
    try:
        return service.reject_suggestion(sketch_id, current_user.id, suggestion_id)
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


# --- Collections ---


@router.post(
    "/", response_model=CollectionRead, status_code=status.HTTP_201_CREATED
)
@update_sketch_timestamp
def create_collection(
    sketch_id: UUID,
    data: CollectionCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.create_collection(
            sketch_id=sketch_id,
            user_id=current_user.id,
            name=data.name,
            description=data.description,
            color=data.color,
            icon=data.icon,
            parent_collection_id=data.parent_collection_id,
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/", response_model=List[CollectionRead])
def list_collections(
    sketch_id: UUID,
    top_level_only: bool = False,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.list_collections(sketch_id, current_user.id, top_level_only)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/{collection_id}", response_model=CollectionRead)
def get_collection(
    sketch_id: UUID,
    collection_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.get_collection(sketch_id, current_user.id, collection_id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.put("/{collection_id}", response_model=CollectionRead)
@update_sketch_timestamp
def update_collection(
    sketch_id: UUID,
    collection_id: UUID,
    data: CollectionUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.update_collection(
            sketch_id,
            current_user.id,
            collection_id,
            data.model_dump(exclude_unset=True),
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.delete("/{collection_id}", status_code=204)
@update_sketch_timestamp
def delete_collection(
    sketch_id: UUID,
    collection_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_service(db)
    try:
        service.delete_collection(sketch_id, current_user.id, collection_id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.post("/{collection_id}/move", response_model=CollectionRead)
@update_sketch_timestamp
def move_collection(
    sketch_id: UUID,
    collection_id: UUID,
    data: CollectionMove,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.move_collection(
            sketch_id, current_user.id, collection_id, data.parent_collection_id
        )
    except (NotFoundError, PermissionDeniedError, ValidationError, DatabaseError) as e:
        _handle_errors(e)


@router.get("/{collection_id}/members", response_model=List[MemberRead])
def list_members(
    sketch_id: UUID,
    collection_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.list_members(sketch_id, current_user.id, collection_id)
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)


@router.post(
    "/{collection_id}/members",
    response_model=MemberRead,
    status_code=status.HTTP_201_CREATED,
)
@update_sketch_timestamp
def add_member(
    sketch_id: UUID,
    collection_id: UUID,
    data: MemberAdd,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_service(db)
    try:
        return service.add_member(
            sketch_id, current_user.id, collection_id, data.member_type, data.member_id
        )
    except (
        NotFoundError,
        PermissionDeniedError,
        ValidationError,
        ConflictError,
        DatabaseError,
    ) as e:
        _handle_errors(e)


@router.delete("/{collection_id}/members/{member_type}/{member_id}", status_code=204)
@update_sketch_timestamp
def remove_member(
    sketch_id: UUID,
    collection_id: UUID,
    member_type: str,
    member_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("update",))
    ),
):
    service = create_collection_service(db)
    try:
        member_type_enum = CollectionMemberType(member_type)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown member type: {member_type}")
    try:
        service.remove_member(
            sketch_id, current_user.id, collection_id, member_type_enum, member_id
        )
    except (NotFoundError, PermissionDeniedError, DatabaseError) as e:
        _handle_errors(e)
