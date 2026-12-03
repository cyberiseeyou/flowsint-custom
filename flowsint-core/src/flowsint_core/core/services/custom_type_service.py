"""
Custom type service for managing user-defined types.

Custom types may extend a code-defined base type (inheritance:
the base type's enrichers become runnable through semantic
projection) and declare a visibility scope (``private`` owner-only
or ``shared`` for every user including the AI service account).
Fields map to canonical semantic meanings in the JSON schema
(``semantic`` per property); see ``custom_type_projection``.
"""

from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..custom_type_projection import (
    BASE_PRIMARY_FIELDS,
    CANONICAL_MEANINGS,
    semantic_map_from_schema,
)
from ..models import CustomType
from ..repositories import CustomTypeRepository
from .base import BaseService
from .exceptions import ConflictError, NotFoundError, ValidationError

#: Visibility scopes a custom type can declare.
VISIBILITIES = ("private", "shared")

#: Default visibility for newly created types. Mat's environment
#: is a single investigator plus the AI service account, so new
#: types are shared unless explicitly made private; pre-existing
#: rows stay private until toggled (migration default).
DEFAULT_VISIBILITY = "shared"


def canonical_base_type(base_type: Optional[str]) -> Optional[str]:
    """Canonicalize a base type name against the code registry.

    Args:
        base_type: Requested base type name, or None.

    Returns:
        The registry class name (e.g. ``Individual``), or None
        when no base was requested.

    Raises:
        ValidationError: The name is not a code-defined type.
    """
    if base_type is None or not str(base_type).strip():
        return None
    from flowsint_types import TYPE_REGISTRY

    model = TYPE_REGISTRY.get_lowercase(str(base_type).strip())
    if model is None:
        raise ValidationError(
            f"Base type '{base_type}' is not a code-defined type. "
            "Custom types can only extend code types."
        )
    return model.__name__


def validate_visibility(visibility: Optional[str]) -> str:
    """Validate a visibility scope value.

    Args:
        visibility: Requested scope, or None for the default.

    Returns:
        The validated scope string.

    Raises:
        ValidationError: The scope is not private/shared.
    """
    value = str(visibility or DEFAULT_VISIBILITY).strip().lower()
    if value not in VISIBILITIES:
        raise ValidationError(
            "Visibility must be one of: private, shared"
        )
    return value


def validate_type_name(name: str) -> str:
    """Validate a custom type name is a usable class/type key.

    Args:
        name: Requested type name.

    Returns:
        The stripped name.

    Raises:
        ValidationError: The name cannot serve as a type key.
    """
    import re

    cleaned = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", cleaned):
        raise ValidationError(
            "Type name must start with a letter and contain only "
            "letters, digits, and underscores (no spaces), e.g. "
            "PersonOfInterest."
        )
    return cleaned


def validate_semantics(json_schema: Dict[str, Any]) -> Dict[str, str]:
    """Validate semantic declarations inside a JSON schema.

    Args:
        json_schema: Custom type JSON schema.

    Returns:
        The extracted field -> meaning map.

    Raises:
        ValidationError: A property declares an unknown meaning.
    """
    properties = (json_schema or {}).get("properties") or {}
    for field, info in properties.items():
        if isinstance(info, dict) and info.get("semantic"):
            meaning = str(info["semantic"]).strip()
            if meaning not in CANONICAL_MEANINGS:
                raise ValidationError(
                    f"Field '{field}' declares unknown semantic "
                    f"meaning '{meaning}'. Valid meanings: "
                    + ", ".join(sorted(CANONICAL_MEANINGS))
                )
    return semantic_map_from_schema(json_schema)


def type_warnings(custom_type: CustomType) -> List[str]:
    """Non-blocking design warnings for a custom type.

    Args:
        custom_type: The custom type to inspect.

    Returns:
        Human-readable warnings (empty when the design is sound).
    """
    warnings: List[str] = []
    semantic_map = semantic_map_from_schema(custom_type.schema)
    base = str(getattr(custom_type, "base_type", "") or "")
    if base.lower() == "individual" and "person_name" not in (
        semantic_map.values()
    ):
        warnings.append(
            "This type extends Individual but no field is mapped to "
            "'Person name'. People-search enrichers and merge "
            "candidates need a person name to work; map the name "
            "field to enable them."
        )
    if base and not semantic_map:
        warnings.append(
            f"This type extends {base} but no fields are mapped to "
            "canonical meanings, so inherited enrichers will only "
            "see fields that already share the base schema's names. "
            "Map fields (e.g. phone, birth date) to feed them."
        )
    return warnings


class CustomTypeService(BaseService):
    """
    Service for custom type CRUD operations and validation.
    """

    def __init__(self, db: Session, custom_type_repo: CustomTypeRepository, **kwargs):
        super().__init__(db, **kwargs)
        self._custom_type_repo = custom_type_repo

    def list_custom_types(
        self, user_id: UUID, status: Optional[str] = None
    ) -> List[CustomType]:
        """List custom types visible to a user.

        Args:
            user_id: Viewing user profile id.
            status: Optional status filter.

        Returns:
            Own types plus shared published types.

        Raises:
            ValidationError: Unknown status filter.
        """
        if status and status not in ["draft", "published", "archived"]:
            raise ValidationError("Status must be one of: draft, published, archived")
        return self._custom_type_repo.list_visible(user_id, status=status)

    def get_by_id(self, custom_type_id: UUID, user_id: UUID) -> CustomType:
        """Fetch a custom type visible to a user.

        Args:
            custom_type_id: Custom type id.
            user_id: Viewing user profile id.

        Returns:
            The custom type.

        Raises:
            NotFoundError: Not visible to the user.
        """
        custom_type = self._custom_type_repo.get_visible_by_id(
            custom_type_id, user_id
        )
        if not custom_type:
            raise NotFoundError("Custom type not found")
        return custom_type

    def get_owned_by_id(self, custom_type_id: UUID, user_id: UUID) -> CustomType:
        """Fetch a custom type the user owns (management reads).

        Args:
            custom_type_id: Custom type id.
            user_id: Owner profile id.

        Returns:
            The owned custom type.

        Raises:
            NotFoundError: Not owned by the user.
        """
        custom_type = self._custom_type_repo.get_by_id_and_owner(
            custom_type_id, user_id
        )
        if not custom_type:
            raise NotFoundError("Custom type not found")
        return custom_type

    def get_schema(self, custom_type_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Return the JSON schema of a visible custom type.

        Args:
            custom_type_id: Custom type id.
            user_id: Viewing user profile id.

        Returns:
            The stored JSON schema.
        """
        custom_type = self.get_by_id(custom_type_id, user_id)
        return custom_type.schema

    def create(
        self,
        name: str,
        json_schema: Dict[str, Any],
        user_id: UUID,
        description: Optional[str] = None,
        status: str = "draft",
        category: str = "custom_types_category",
        base_type: Optional[str] = None,
        visibility: Optional[str] = None,
        validate_schema_func=None,
        calculate_checksum_func=None,
    ) -> CustomType:
        """Create a custom type.

        Args:
            name: Type name (unique per owner).
            json_schema: JSON schema with per-field ``semantic``
                declarations.
            user_id: Owner profile id.
            description: Optional description.
            status: draft/published/archived.
            category: Picker category.
            base_type: Optional code base type to extend.
            visibility: private/shared (default shared).
            validate_schema_func: Optional schema validator.
            calculate_checksum_func: Optional checksum function.

        Returns:
            The created custom type.

        Raises:
            ValidationError: Invalid base, visibility, or semantics.
            ConflictError: The owner already has a type with this name.
        """
        if validate_schema_func:
            validate_schema_func(json_schema)
        validate_semantics(json_schema)
        name = validate_type_name(name)
        canonical_base = canonical_base_type(base_type)
        scope = validate_visibility(visibility)

        checksum = (
            calculate_checksum_func(json_schema) if calculate_checksum_func else None
        )

        existing = self._custom_type_repo.get_by_name_and_owner(name, user_id)
        if existing:
            raise ConflictError(f"Custom type with name '{name}' already exists")

        db_custom_type = CustomType(
            name=name,
            owner_id=user_id,
            schema=json_schema,
            description=description,
            status=status,
            category=category,
            base_type=canonical_base,
            visibility=scope,
            checksum=checksum,
        )

        self._custom_type_repo.add(db_custom_type)
        self._commit()
        self._refresh(db_custom_type)

        return db_custom_type

    def update(
        self,
        custom_type_id: UUID,
        user_id: UUID,
        name: Optional[str] = None,
        json_schema: Optional[Dict[str, Any]] = None,
        description: Optional[str] = None,
        status: Optional[str] = None,
        category: Optional[str] = None,
        color: Optional[str] = None,
        icon: Optional[str] = None,
        base_type: Optional[str] = None,
        visibility: Optional[str] = None,
        clear_base_type: bool = False,
        validate_schema_func=None,
        calculate_checksum_func=None,
    ) -> CustomType:
        """Update an owned custom type.

        Args:
            custom_type_id: Custom type id.
            user_id: Owner profile id (updates are owner-only).
            name: New name, when changing.
            json_schema: New schema, when changing.
            description: New description, when changing.
            status: New status, when changing.
            category: New category, when changing.
            color: New color, when changing.
            icon: New icon, when changing.
            base_type: New base type, when changing.
            visibility: New visibility scope, when changing.
            clear_base_type: True to remove the base type.
            validate_schema_func: Optional schema validator.
            calculate_checksum_func: Optional checksum function.

        Returns:
            The updated custom type.

        Raises:
            NotFoundError: Not owned by the user.
            ValidationError: Invalid base, visibility, or semantics.
            ConflictError: Name collision for the owner.
        """
        custom_type = self.get_owned_by_id(custom_type_id, user_id)

        if name is not None:
            name = validate_type_name(name)
            existing = self._custom_type_repo.get_by_name_and_owner(name, user_id)
            if existing and existing.id != custom_type_id:
                raise ConflictError(f"Custom type with name '{name}' already exists")
            custom_type.name = name

        if json_schema is not None:
            if validate_schema_func:
                validate_schema_func(json_schema)
            validate_semantics(json_schema)
            custom_type.schema = json_schema
            if calculate_checksum_func:
                custom_type.checksum = calculate_checksum_func(json_schema)

        if description is not None:
            custom_type.description = description

        if status is not None:
            custom_type.status = status

        if category is not None:
            custom_type.category = category

        if icon is not None:
            custom_type.icon = icon

        if color is not None:
            custom_type.color = color

        if clear_base_type:
            custom_type.base_type = None
        elif base_type is not None:
            custom_type.base_type = canonical_base_type(base_type)

        if visibility is not None:
            custom_type.visibility = validate_visibility(visibility)

        self._commit()
        self._refresh(custom_type)

        return custom_type

    def delete(self, custom_type_id: UUID, user_id: UUID) -> None:
        """Delete an owned custom type.

        Args:
            custom_type_id: Custom type id.
            user_id: Owner profile id.
        """
        custom_type = self.get_owned_by_id(custom_type_id, user_id)
        self._custom_type_repo.delete(custom_type)
        self._commit()

    def validate_payload(
        self,
        custom_type_id: UUID,
        user_id: UUID,
        payload: Dict[str, Any],
        validate_payload_func=None,
    ) -> Tuple[bool, Optional[List[str]]]:
        """Validate a payload against a visible type's schema.

        Args:
            custom_type_id: Custom type id.
            user_id: Viewing user profile id.
            payload: Candidate node properties.
            validate_payload_func: Optional validator callable.

        Returns:
            Tuple of (valid, errors-or-None).
        """
        custom_type = self.get_by_id(custom_type_id, user_id)

        if validate_payload_func:
            return validate_payload_func(payload, custom_type.schema)

        return True, None


def semantics_catalog() -> List[Dict[str, str]]:
    """Canonical semantic meanings for editor dropdowns.

    Returns:
        List of {value, label, description} entries.
    """
    return [
        {
            "value": value,
            "label": meta["label"],
            "description": meta["description"],
        }
        for value, meta in CANONICAL_MEANINGS.items()
    ]


def base_types_catalog() -> List[Dict[str, Any]]:
    """Code types available as inheritance bases.

    Returns:
        List of {name, key, primary_field, description} entries
        for every registered code type.
    """
    from flowsint_types import TYPE_REGISTRY
    from flowsint_types.registry import load_all_types

    load_all_types()
    catalog: List[Dict[str, Any]] = []
    for name, model in sorted(TYPE_REGISTRY.all_types().items()):
        catalog.append(
            {
                "name": name,
                "key": name.lower(),
                "primary_field": BASE_PRIMARY_FIELDS.get(name.lower()),
                "description": (model.__doc__ or "").strip().split("\n")[0],
            }
        )
    return catalog


def create_custom_type_service(db: Session) -> CustomTypeService:
    """Build a CustomTypeService bound to a session.

    Args:
        db: SQLAlchemy session.

    Returns:
        The service instance.
    """
    return CustomTypeService(
        db=db,
        custom_type_repo=CustomTypeRepository(db),
    )
