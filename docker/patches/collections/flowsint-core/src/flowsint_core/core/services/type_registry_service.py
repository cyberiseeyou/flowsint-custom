"""
Type registry service for managing flowsint types.
"""

from typing import Any, Dict, List, Optional, Type
from uuid import UUID, uuid4

from flowsint_types import FlowsintType
from pydantic import BaseModel, Field, TypeAdapter, create_model
from sqlalchemy.orm import Session

from ..custom_type_projection import (
    canonical_base_name,
    project_props,
    semantic_map_from_schema,
)
from ..graph.serializer import TypeResolver
from ..repositories import CustomTypeRepository
from .base import BaseService


def local_type_resolver(type_name: str) -> Type[FlowsintType] | None:
    """Resolve a type using only the local TYPE_REGISTRY (no DB).

    Useful as a fallback when no TypeRegistryService is available (tests, CLI, etc.).
    """
    from flowsint_types import TYPE_REGISTRY

    return TYPE_REGISTRY.get_lowercase(type_name)


#: JSON-schema type -> Python annotation for dynamic custom models.
_JSON_TYPE_ANNOTATIONS = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}


def _build_pydantic_model_from_schema(
    name: str,
    schema: dict,
    base_type: Optional[str] = None,
) -> Type[FlowsintType]:
    """Build a dynamic Pydantic model from a custom type JSON schema.

    When the custom type extends a code base type, the dynamic
    model subclasses that base class, so instances pass
    ``isinstance`` checks in enrichers and inherit base validators
    (phone/email normalization, label computation). System fields
    stamp the inheritance metadata onto every node so downstream
    consumers (enricher base, host scrapers, gate) can project
    without a database lookup.

    Args:
        name: Custom type name (becomes the class name).
        schema: JSON schema with properties/required/semantics.
        base_type: Canonical code base type name, or None.

    Returns:
        The dynamic FlowsintType subclass.
    """
    import json as _json

    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    semantic_map = semantic_map_from_schema(schema)

    base_class: Type[FlowsintType] = FlowsintType
    if base_type:
        from flowsint_types import TYPE_REGISTRY

        resolved = TYPE_REGISTRY.get_lowercase(base_type)
        if resolved is not None:
            base_class = resolved

    fields: Dict[str, Any] = {}
    for prop, info in properties.items():
        info = info if isinstance(info, dict) else {}
        json_type = str(info.get("type") or "string")
        if json_type == "array":
            annotation = Optional[List[str]] if prop not in required else List[str]
        else:
            py_type = _JSON_TYPE_ANNOTATIONS.get(json_type, str)
            annotation = Optional[py_type] if prop not in required else py_type
        default = ... if prop in required else None
        fields[prop] = (
            annotation,
            Field(
                default,
                description=str(info.get("description") or ""),
                title=str(info.get("title") or prop),
            ),
        )

    # Inheritance stamps: persisted on nodes so projection and
    # person treatment work without a DB lookup downstream.
    fields["custom_type_name"] = (
        Optional[str],
        Field(name, description="Custom type this node was created as"),
    )
    fields["custom_base_type"] = (
        Optional[str],
        Field(base_type, description="Code base type this type extends"),
    )
    fields["semantic_map"] = (
        Optional[str],
        Field(
            _json.dumps(semantic_map) if semantic_map else None,
            description="JSON field -> canonical meaning map",
        ),
    )

    return create_model(name, __base__=base_class, **fields)


class TypeRegistryService(BaseService):
    """
    Service for type registry operations and schema extraction.
    """

    def __init__(self, db: Session, custom_type_repo: CustomTypeRepository, **kwargs):
        super().__init__(db, **kwargs)
        self._custom_type_repo = custom_type_repo

    def resolve_type(self, type_name: str, user_id: UUID) -> Type[FlowsintType] | None:
        """Resolve a type name to a FlowsintType class.

        Checks the local TYPE_REGISTRY first, then custom types
        visible to the user (own published, or shared published —
        the AI service account resolves shared types too).

        Args:
            type_name: Type name in any case.
            user_id: User whose visibility scope applies.

        Returns:
            The type class, or None when unresolvable.
        """
        from flowsint_types import TYPE_REGISTRY

        model = TYPE_REGISTRY.get_lowercase(type_name)
        if model:
            return model

        custom_type = self._custom_type_repo.get_visible_published_by_name(
            name=type_name, user_id=user_id
        )
        if not custom_type:
            return None
        return _build_pydantic_model_from_schema(
            custom_type.name,
            custom_type.schema,
            base_type=getattr(custom_type, "base_type", None),
        )

    def resolve_custom_type(self, type_name: str, user_id: UUID):
        """Resolve the visible custom type row for a name, if any.

        Args:
            type_name: Type name in any case.
            user_id: User whose visibility scope applies.

        Returns:
            The CustomType row, or None for code/unknown types.
        """
        from flowsint_types import TYPE_REGISTRY

        if TYPE_REGISTRY.get_lowercase(type_name):
            return None
        return self._custom_type_repo.get_visible_published_by_name(
            name=type_name, user_id=user_id
        )

    def effective_type(self, type_name: str, user_id: UUID) -> str:
        """Canonical effective type for gate/applicability decisions.

        Code types are their own effective type; a custom type's
        effective type is its base type (or itself when it extends
        nothing).

        Args:
            type_name: Type name in any case.
            user_id: User whose visibility scope applies.

        Returns:
            Lowercase effective type name.
        """
        custom_type = self.resolve_custom_type(type_name, user_id)
        if custom_type is not None:
            base = canonical_base_name(getattr(custom_type, "base_type", None))
            return base or canonical_base_name(type_name)
        return canonical_base_name(type_name)

    def effective_type_map(self, user_id: UUID) -> Dict[str, str]:
        """Map of custom type name -> effective base type (lowercase).

        Args:
            user_id: User whose visibility scope applies.

        Returns:
            ``{custom_name_lower: base_lower}`` for visible
            published custom types that extend a base.
        """
        mapping: Dict[str, str] = {}
        for custom_type in self._custom_type_repo.list_visible_published(user_id):
            base = canonical_base_name(getattr(custom_type, "base_type", None))
            if base:
                mapping[custom_type.name.lower()] = base
        return mapping

    def project_entity_dict(
        self, entity: Dict[str, Any], user_id: UUID
    ) -> Dict[str, Any]:
        """Project one serialized entity onto its base schema.

        The authoritative type definition (base + semantic map)
        comes from the database when the entity's custom type is
        visible; stamped props are the fallback.

        Args:
            entity: Serialized node dict.
            user_id: User whose visibility scope applies.

        Returns:
            Projected dict (unchanged for code-type entities).
        """
        entity = dict(entity or {})
        type_name = (
            entity.get("custom_type_name")
            or entity.get("nodeType")
            or entity.get("node_type")
            or ""
        )
        custom_type = None
        if type_name:
            custom_type = self._custom_type_repo.get_visible_published_by_name(
                name=str(type_name), user_id=user_id
            )
        if custom_type is None and not entity.get("custom_base_type"):
            return entity
        if custom_type is not None:
            return project_props(
                entity,
                getattr(custom_type, "base_type", None),
                semantic_map_from_schema(custom_type.schema),
                custom_type.name,
            )
        from ..custom_type_projection import project_serialized_entity

        return project_serialized_entity(entity)

    def project_entities_for_enricher(
        self,
        entities: List[Dict[str, Any]],
        enricher_input_type: Optional[str],
        user_id: UUID,
    ) -> List[Dict[str, Any]]:
        """Project entities whose effective type matches an enricher.

        Args:
            entities: Serialized node dicts.
            enricher_input_type: The enricher's InputType name.
            user_id: Launching user (visibility scope).

        Returns:
            Entity dicts with matching custom-type entities
            projected onto the base schema.
        """
        if not enricher_input_type:
            return entities
        wanted = canonical_base_name(enricher_input_type)
        projected: List[Dict[str, Any]] = []
        for entity in entities:
            entity = dict(entity or {})
            type_name = str(
                entity.get("custom_type_name")
                or entity.get("nodeType")
                or entity.get("node_type")
                or ""
            )
            effective = (
                self.effective_type(type_name, user_id)
                if type_name
                else canonical_base_name(entity.get("custom_base_type"))
            )
            if effective == wanted and (
                entity.get("custom_base_type") or type_name
            ):
                projected.append(self.project_entity_dict(entity, user_id))
            else:
                projected.append(entity)
        return projected

    def build_type_resolver(self, user_id: UUID) -> TypeResolver:
        """Return a TypeResolver callable bound to a specific user.

        Usage:
            resolver = type_registry_service.build_type_resolver(user_id)
            graph_service = create_graph_service(sketch_id, type_resolver=resolver)
        """

        def resolver(type_name: str) -> Type[FlowsintType] | None:
            return self.resolve_type(type_name, user_id)

        return resolver

    def build_graph_type_resolver(self, user_id: UUID) -> TypeResolver:
        """Resolver for reading stored graphs (parse-only fallback).

        Visible types resolve first (own wins). When a stored
        node's type is not visible to ``user_id`` — e.g. another
        user's private type used in a shared sketch — fall back
        to the earliest published type with that name so graph
        reads never fail with "Unknown type". The fallback is
        parse-only: it never feeds type lists, pickers, or
        enricher applicability.

        Args:
            user_id: User whose visibility scope applies first.

        Returns:
            A TypeResolver callable for graph reads.
        """

        def resolver(type_name: str) -> Type[FlowsintType] | None:
            model = self.resolve_type(type_name, user_id)
            if model is not None:
                return model
            try:
                custom_type = (
                    self._custom_type_repo.get_published_by_name_any(
                        type_name
                    )
                )
            except Exception:  # noqa: BLE001 - parse fallback only
                return None
            if not custom_type:
                return None
            return _build_pydantic_model_from_schema(
                custom_type.name,
                custom_type.schema,
                base_type=getattr(custom_type, "base_type", None),
            )

        return resolver

    def get_type(self, user_id: UUID, type_name: str) -> Dict[str, Any] | None:
        from flowsint_types.registry import get_type as get_type_from_registry

        model = get_type_from_registry(type_name, case_sensitive=True)

        if model:
            return self._extract_input_schema(model, label_key="nodeLabel")
        else:
            custom_type = self._custom_type_repo.get_visible_by_name(
                name=type_name, user_id=user_id
            )
            if not custom_type:
                return None
            return self._custom_type_schema(custom_type, user_id)

    def detect_type(self, text: str) -> Dict[str, Any]:
        """Detect the type of a given text input.

        Iterates over all registered types and calls their detect() classmethod.
        Returns the detected type name and its required (primary) fields.
        Falls back to Phrase if no type matches.
        """
        from flowsint_types.registry import TYPE_REGISTRY, load_all_types

        load_all_types()

        text = text.strip()
        if not text:
            return self._build_detection_result("Phrase", text)

        for type_name, type_cls in TYPE_REGISTRY.all_types().items():
            if type_name == "Phrase":
                continue
            try:
                if hasattr(type_cls, "detect") and type_cls.detect(text):
                    return self._build_detection_result(type_name, text)
            except Exception:
                continue

        return self._build_detection_result("Phrase", text)

    def _build_detection_result(self, type_name: str, value: str) -> Dict[str, Any]:
        """Build a detection result with type info and primary field pre-filled."""
        from flowsint_types.registry import get_type

        type_cls = get_type(type_name, case_sensitive=True)
        if not type_cls:
            return {"type": type_name, "fields": [], "value": value}

        adapter = TypeAdapter(type_cls)
        schema = adapter.json_schema()
        properties = schema.get("properties", {})

        fields = []
        for prop, info in properties.items():
            if prop == "nodeLabel":
                continue
            is_primary = info.get("primary", False)
            field = {
                "name": prop,
                "label": info.get("title", prop),
                "description": info.get("description", ""),
                "required": self._is_required(info),
                "primary": is_primary,
                "value": value if is_primary else None,
            }
            fields.append(field)

        return {
            "type": type_name,
            "key": type_name.lower(),
            "fields": fields,
        }

    def get_types_list(self, user_id: UUID) -> List[Dict[str, Any]]:
        from flowsint_types.registry import get_type

        category_definitions = self._get_category_definitions()

        types = []
        for category in category_definitions:
            category_copy = category.copy()
            children_schemas = []

            for child_def in category["children"]:
                type_name, label_key, icon = child_def
                model = get_type(type_name, case_sensitive=True)

                if model:
                    children_schemas.append(
                        self._extract_input_schema(
                            model, label_key=label_key, icon=icon
                        )
                    )
                else:
                    print(f"Warning: Type {type_name} not found in TYPE_REGISTRY")

            category_copy["children"] = children_schemas
            types.append(category_copy)

        custom_types = self._custom_type_repo.list_visible_published(user_id)

        if custom_types:
            custom_types_children = []
            for custom_type in custom_types:
                custom_type_obj = self._custom_type_schema(custom_type, user_id)

                if custom_type.category == "custom_types_category":
                    custom_types_children.append(custom_type_obj)
                else:
                    for t in types:
                        if t["type"] == custom_type.category:
                            t["children"].append(custom_type_obj)

            types.append(
                {
                    "id": uuid4(),
                    "type": "custom_types_category",
                    "key": "custom_types",
                    "icon": "custom",
                    "label": "Custom types",
                    "fields": [],
                    "children": custom_types_children,
                }
            )

        return types

    def _custom_type_schema(self, custom_type: Any, user_id: UUID) -> Dict[str, Any]:
        """Picker/detail schema for one custom type.

        Carries inheritance metadata (base type, visibility,
        per-field semantic meanings) so the UI can badge derived
        types and the details panel can explain mapped fields.

        Args:
            custom_type: CustomType ORM row.
            user_id: Viewing user (for the owner flag).

        Returns:
            Type schema dict in the types-list shape.
        """
        schema = custom_type.schema or {}
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        semantic_map = semantic_map_from_schema(schema)
        label_key = (
            next(
                (
                    field
                    for field, meaning in semantic_map.items()
                    if meaning == "person_name"
                ),
                None,
            )
            or (required[0] if required else None)
            or (list(properties.keys())[0] if properties else "value")
        )
        return {
            "id": custom_type.id,
            "type": custom_type.name,
            "key": custom_type.name.lower(),
            "label_key": label_key,
            "icon": custom_type.icon or "custom",
            "color": custom_type.color,
            "label": custom_type.name,
            "description": custom_type.description or "",
            "fields": [
                {
                    "name": prop,
                    "label": info.get("title", prop)
                    if isinstance(info, dict)
                    else prop,
                    "description": info.get("description", "")
                    if isinstance(info, dict)
                    else "",
                    "type": "text",
                    "required": prop in required,
                    "semantic": semantic_map.get(prop),
                }
                for prop, info in properties.items()
            ],
            "custom": True,
            "base_type": getattr(custom_type, "base_type", None),
            "visibility": getattr(custom_type, "visibility", "private")
            or "private",
            "semantic_map": semantic_map,
            "is_owner": custom_type.owner_id == user_id,
        }

    def _get_category_definitions(self) -> List[Dict[str, Any]]:
        """Get the category definitions for types."""
        return [
            {
                "id": uuid4(),
                "type": "global",
                "key": "global_category",
                "icon": "phrase",
                "label": "Global",
                "fields": [],
                "children": [
                    ("Phrase", "text", None),
                    ("Location", "address", None),
                ],
            },
            {
                "id": uuid4(),
                "type": "person",
                "key": "person_category",
                "icon": "individual",
                "label": "Identities & Entities",
                "fields": [],
                "children": [
                    ("Individual", "full_name", None),
                    ("Username", "value", "username"),
                    ("Organization", "name", None),
                ],
            },
            {
                "id": uuid4(),
                "type": "organization",
                "key": "organization_category",
                "icon": "organization",
                "label": "Organization",
                "fields": [],
                "children": [
                    ("Organization", "name", None),
                ],
            },
            {
                "id": uuid4(),
                "type": "contact_category",
                "key": "contact",
                "icon": "phone",
                "label": "Communication & Contact",
                "fields": [],
                "children": [
                    ("Phone", "number", None),
                    ("Email", "email", None),
                    ("Username", "value", None),
                    ("SocialAccount", "username", "socialaccount"),
                    ("Message", "content", "message"),
                ],
            },
            {
                "id": uuid4(),
                "type": "network_category",
                "key": "network",
                "icon": "domain",
                "label": "Network",
                "fields": [],
                "children": [
                    ("ASN", "number", None),
                    ("CIDR", "network", None),
                    ("Domain", "domain", None),
                    ("Website", "url", None),
                    ("Ip", "address", None),
                    ("Port", "number", None),
                    ("DNSRecord", "name", "dnsrecord"),
                    ("SSLCertificate", "subject", "sslcertificate"),
                    ("WebTracker", "name", "webtracker"),
                ],
            },
            {
                "id": uuid4(),
                "type": "security_category",
                "key": "security",
                "icon": "credential",
                "label": "Security & Access",
                "fields": [],
                "children": [
                    ("Credential", "username", "credential"),
                    ("Session", "session_id", "session"),
                    ("Device", "device_id", "device"),
                    ("Malware", "name", "malware"),
                    ("Weapon", "name", "weapon"),
                ],
            },
            {
                "id": uuid4(),
                "type": "files_category",
                "key": "files",
                "icon": "file",
                "label": "Files & Documents",
                "fields": [],
                "children": [
                    ("Document", "title", "document"),
                    ("File", "filename", "file"),
                    ("Image", "url", "image"),
                ],
            },
            {
                "id": uuid4(),
                "type": "financial_category",
                "key": "financial",
                "icon": "creditcard",
                "label": "Financial Data",
                "fields": [],
                "children": [
                    ("BankAccount", "account_number", "creditcard"),
                    ("CreditCard", "card_number", "creditcard"),
                ],
            },
            {
                "id": uuid4(),
                "type": "leak_category",
                "key": "leaks",
                "icon": "breach",
                "label": "Leaks",
                "fields": [],
                "children": [
                    ("Leak", "name", "breach"),
                ],
            },
            {
                "id": uuid4(),
                "type": "crypto_category",
                "key": "crypto",
                "icon": "cryptowallet",
                "label": "Crypto",
                "fields": [],
                "children": [
                    ("CryptoWallet", "address", "cryptowallet"),
                    ("CryptoWalletTransaction", "hash", "cryptowallet"),
                    ("CryptoNFT", "name", "cryptowallet"),
                ],
            },
        ]

    def _extract_input_schema(
        self, model: Type[BaseModel], label_key: str, icon: Optional[str] = None
    ) -> Dict[str, Any]:
        """Extract input schema from a Pydantic model."""
        adapter = TypeAdapter(model)
        schema = adapter.json_schema()
        type_name = model.__name__
        details = schema

        return {
            "id": uuid4(),
            "type": type_name,
            "key": type_name.lower(),
            "label_key": label_key,
            "icon": icon or type_name.lower(),
            "label": type_name,
            "description": details.get("description", ""),
            "fields": [
                self._resolve_field(prop, details=info, schema=schema)
                for prop, info in details.get("properties", {}).items()
                if prop != "nodeLabel"
            ],
        }

    def _resolve_field(
        self, prop: str, details: dict, schema: dict = None
    ) -> Dict[str, Any]:
        """Resolve a field definition from schema."""
        field = {
            "name": prop,
            "label": details.get("title", prop),
            "description": details.get("description", ""),
            "type": "text",
        }

        if self._has_enum(details):
            field["type"] = "select"
            field["options"] = [
                {"label": label, "value": label}
                for label in self._get_enum_values(details)
            ]
        elif self._is_string_list(details):
            field["type"] = "list"

        field["required"] = self._is_required(details)
        return field

    def _is_string_list(self, schema: dict) -> bool:
        """Check if a field schema represents a List[str] type."""
        any_of = schema.get("anyOf", [])
        for entry in any_of:
            if (
                isinstance(entry, dict)
                and entry.get("type") == "array"
                and isinstance(entry.get("items"), dict)
                and entry["items"].get("type") == "string"
            ):
                return True
        # Direct array (non-optional)
        if (
            schema.get("type") == "array"
            and isinstance(schema.get("items"), dict)
            and schema["items"].get("type") == "string"
        ):
            return True
        return False

    def _has_enum(self, schema: dict) -> bool:
        any_of = schema.get("anyOf", [])
        return any(isinstance(entry, dict) and "enum" in entry for entry in any_of)

    def _is_required(self, schema: dict) -> bool:
        any_of = schema.get("anyOf", [])
        return not any(entry == {"type": "null"} for entry in any_of)

    def _get_enum_values(self, schema: dict) -> list:
        enum_values = []
        for entry in schema.get("anyOf", []):
            if isinstance(entry, dict) and "enum" in entry:
                enum_values.extend(entry["enum"])
        return enum_values


def create_type_registry_service(db: Session) -> TypeRegistryService:
    return TypeRegistryService(
        db=db,
        custom_type_repo=CustomTypeRepository(db),
    )
