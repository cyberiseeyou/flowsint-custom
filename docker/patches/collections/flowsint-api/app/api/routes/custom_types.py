"""API routes for custom types management.

Custom types may extend a code base type (inheritance) and carry
a visibility scope (private/shared). Reads honor visibility;
writes stay owner-only. Two catalog endpoints feed the schema
studio: ``/semantics`` (canonical field meanings) and
``/base-types`` (code types available as bases).
"""

from typing import Any, Dict, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from flowsint_core.core.models import Profile
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    ConflictError,
    NotFoundError,
    ValidationError,
    create_custom_type_service,
)
from flowsint_core.core.services.custom_type_service import (
    base_types_catalog,
    semantics_catalog,
    type_warnings,
)
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.schemas.custom_type import (
    CustomTypeCreate,
    CustomTypeRead,
    CustomTypeUpdate,
    CustomTypeValidatePayload,
    CustomTypeValidateResponse,
)
from app.utils.custom_types import (
    calculate_schema_checksum,
    validate_json_schema,
    validate_payload_against_schema,
)

router = APIRouter()


def _read(custom_type: Any, user_id: UUID) -> CustomTypeRead:
    """Build a read response with owner flag and design warnings.

    Args:
        custom_type: CustomType ORM row.
        user_id: Requesting user profile id.

    Returns:
        The serialized custom type.
    """
    data: Dict[str, Any] = {
        "id": custom_type.id,
        "name": custom_type.name,
        "owner_id": custom_type.owner_id,
        "color": custom_type.color,
        "icon": custom_type.icon,
        "schema": custom_type.schema,
        "status": custom_type.status,
        "category": custom_type.category,
        "base_type": getattr(custom_type, "base_type", None),
        "visibility": getattr(custom_type, "visibility", "private")
        or "private",
        "checksum": custom_type.checksum,
        "description": custom_type.description,
        "created_at": custom_type.created_at,
        "updated_at": custom_type.updated_at,
        "is_owner": custom_type.owner_id == user_id,
        "warnings": type_warnings(custom_type),
    }
    return CustomTypeRead(**data)


@router.get("/semantics")
def get_semantics(
    current_user: Profile = Depends(get_current_user),
):
    """List canonical semantic meanings for field mapping."""
    return semantics_catalog()


@router.get("/base-types")
def get_base_types(
    current_user: Profile = Depends(get_current_user),
):
    """List code types a custom type can extend."""
    return base_types_catalog()


@router.post("", response_model=CustomTypeRead, status_code=status.HTTP_201_CREATED)
def create_custom_type(
    custom_type: CustomTypeCreate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Create a new custom type."""
    service = create_custom_type_service(db)
    try:
        created = service.create(
            name=custom_type.name,
            json_schema=custom_type.json_schema,
            user_id=current_user.id,
            description=custom_type.description,
            status=custom_type.status,
            category=custom_type.category,
            base_type=custom_type.base_type,
            visibility=custom_type.visibility,
            validate_schema_func=validate_json_schema,
            calculate_checksum_func=calculate_schema_checksum,
        )
        return _read(created, current_user.id)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ConflictError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("", response_model=List[CustomTypeRead])
def list_custom_types(
    status: str = None,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """List custom types visible to the current user."""
    service = create_custom_type_service(db)
    try:
        rows = service.list_custom_types(current_user.id, status)
        return [_read(row, current_user.id) for row in rows]
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{id}", response_model=CustomTypeRead)
def get_custom_type(
    id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Get a specific custom type by ID (visibility-scoped)."""
    service = create_custom_type_service(db)
    try:
        return _read(service.get_by_id(id, current_user.id), current_user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Custom type not found")


@router.get("/{id}/schema")
def get_custom_type_schema(
    id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Get the raw JSON Schema for a custom type."""
    service = create_custom_type_service(db)
    try:
        return service.get_schema(id, current_user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Custom type not found")


@router.put("/{id}", response_model=CustomTypeRead)
def update_custom_type(
    id: UUID,
    update_data: CustomTypeUpdate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Update a custom type (owner only)."""
    service = create_custom_type_service(db)
    try:
        updated = service.update(
            custom_type_id=id,
            user_id=current_user.id,
            name=update_data.name,
            icon=update_data.icon,
            color=update_data.color,
            json_schema=update_data.json_schema,
            description=update_data.description,
            status=update_data.status,
            category=update_data.category,
            base_type=update_data.base_type or None,
            visibility=update_data.visibility,
            clear_base_type=update_data.base_type == "",
            validate_schema_func=validate_json_schema,
            calculate_checksum_func=calculate_schema_checksum,
        )
        return _read(updated, current_user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Custom type not found")
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ConflictError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_custom_type(
    id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Delete a custom type (owner only)."""
    service = create_custom_type_service(db)
    try:
        service.delete(id, current_user.id)
        return None
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Custom type not found")


@router.post("/{id}/validate", response_model=CustomTypeValidateResponse)
def validate_payload(
    id: UUID,
    payload_data: CustomTypeValidatePayload,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Validate a payload against a custom type's schema."""
    service = create_custom_type_service(db)
    try:
        is_valid, errors = service.validate_payload(
            id,
            current_user.id,
            payload_data.payload,
            validate_payload_func=validate_payload_against_schema,
        )
        return CustomTypeValidateResponse(
            valid=is_valid,
            errors=errors if not is_valid else None,
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Custom type not found")
