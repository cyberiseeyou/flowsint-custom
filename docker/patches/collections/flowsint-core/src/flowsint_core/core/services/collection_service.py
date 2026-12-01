"""
Collection service for Advanced Collections.

Collections organize graph objects (nodes / relationships, referenced
by their durable Neo4j ``uuid``) without ever modifying investigative
facts. Deleting a collection removes only the collection and its
membership rows and promotes child collections to top-level; it never
deletes a Neo4j node, relationship, or evidence record.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import CollectionMemberType
from ..models import Collection, CollectionMember
from ..repositories import (
    CollectionMemberRepository,
    CollectionRepository,
    InvestigationRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService
from .exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


class CollectionService(SketchScopedService):
    """
    Service for collection CRUD, membership, and nesting.

    Permissions (via the investigation-role mechanism in BaseService):
    read -> any role; create/update -> Owner/Admin/Editor;
    delete -> Owner/Admin ("manage" action, same as other management
    operations; the existing "delete" action is owner-only everywhere).
    """

    def __init__(
        self,
        db: Session,
        collection_repo: CollectionRepository,
        member_repo: CollectionMemberRepository,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        graph_service_factory=None,
        **kwargs,
    ):
        super().__init__(
            db,
            sketch_repo,
            investigation_repo,
            graph_service_factory=graph_service_factory,
            **kwargs,
        )
        self._collection_repo = collection_repo
        self._member_repo = member_repo

    # --- Collections ---

    def create_collection(
        self,
        sketch_id: UUID,
        user_id: UUID,
        name: str,
        description: Optional[str] = None,
        color: Optional[str] = None,
        icon: Optional[str] = None,
        parent_collection_id: Optional[UUID] = None,
        is_automatic: bool = False,
    ) -> Collection:
        self._get_sketch_with_permission(sketch_id, user_id, ["create"])
        if not name or not name.strip():
            raise ValidationError("Collection name is required")
        if parent_collection_id is not None:
            parent = self._collection_repo.get_by_id_and_sketch(
                parent_collection_id, sketch_id
            )
            if parent is None:
                raise ValidationError("Parent collection not found in this sketch")

        collection = Collection(
            sketch_id=sketch_id,
            parent_collection_id=parent_collection_id,
            name=name.strip(),
            description=description,
            color=color,
            icon=icon,
            is_automatic=is_automatic,
            created_by=user_id,
        )
        self._collection_repo.add(collection)
        self._commit()
        self._refresh(collection)
        return collection

    def get_collection(
        self, sketch_id: UUID, user_id: UUID, collection_id: UUID
    ) -> Collection:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        return self._get_collection_or_404(sketch_id, collection_id)

    def list_collections(
        self, sketch_id: UUID, user_id: UUID, top_level_only: bool = False
    ) -> List[Collection]:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        if top_level_only:
            return self._collection_repo.get_top_level(sketch_id)
        return self._collection_repo.get_by_sketch(sketch_id)

    def _get_collection_or_404(
        self, sketch_id: UUID, collection_id: UUID
    ) -> Collection:
        collection = self._collection_repo.get_by_id_and_sketch(
            collection_id, sketch_id
        )
        if collection is None:
            raise NotFoundError("Collection not found")
        return collection

    def update_collection(
        self,
        sketch_id: UUID,
        user_id: UUID,
        collection_id: UUID,
        updates: Dict[str, Any],
    ) -> Collection:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        collection = self._get_collection_or_404(sketch_id, collection_id)
        allowed = {"name", "description", "color", "icon"}
        for key, value in updates.items():
            if key not in allowed:
                continue
            if key == "name":
                if value is not None and not str(value).strip():
                    raise ValidationError("Collection name cannot be empty")
                value = str(value).strip() if value is not None else value
            setattr(collection, key, value)
        self._commit()
        self._refresh(collection)
        return collection

    def move_collection(
        self,
        sketch_id: UUID,
        user_id: UUID,
        collection_id: UUID,
        parent_collection_id: Optional[UUID],
    ) -> Collection:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        collection = self._get_collection_or_404(sketch_id, collection_id)
        if parent_collection_id is not None:
            if parent_collection_id == collection_id:
                raise ValidationError("A collection cannot be its own parent")
            parent = self._collection_repo.get_by_id_and_sketch(
                parent_collection_id, sketch_id
            )
            if parent is None:
                raise ValidationError("Parent collection not found in this sketch")
            # Cycle check: walk the new parent's ancestors; the moved
            # collection must not appear among them.
            ancestor_id = parent_collection_id
            seen = set()
            while ancestor_id is not None:
                if ancestor_id == collection_id:
                    raise ValidationError(
                        "Move would create a cycle in the collection tree"
                    )
                if ancestor_id in seen:
                    break
                seen.add(ancestor_id)
                ancestor = self._collection_repo.get_by_id(ancestor_id)
                ancestor_id = ancestor.parent_collection_id if ancestor else None
        collection.parent_collection_id = parent_collection_id
        self._commit()
        self._refresh(collection)
        return collection

    def delete_collection(
        self, sketch_id: UUID, user_id: UUID, collection_id: UUID
    ) -> None:
        self._get_sketch_with_permission(sketch_id, user_id, ["manage"])
        collection = self._get_collection_or_404(sketch_id, collection_id)
        # Promote child collections to top-level instead of deleting
        # them (the DB FK is ON DELETE SET NULL as well; this makes the
        # behaviour explicit and deterministic across databases).
        for child in self._collection_repo.get_children(collection_id):
            child.parent_collection_id = None
        # Membership rows are removed with the collection via the
        # delete-orphan cascade. Neo4j entities, relationships, and
        # evidence records are never touched.
        self._collection_repo.delete(collection)
        self._commit()

    # --- Members ---

    def add_member(
        self,
        sketch_id: UUID,
        user_id: UUID,
        collection_id: UUID,
        member_type: CollectionMemberType,
        member_id: str,
    ) -> CollectionMember:
        self._get_sketch_with_permission(sketch_id, user_id, ["create"])
        collection = self._get_collection_or_404(sketch_id, collection_id)
        self._validate_member_uuid(sketch_id, member_type, member_id)
        existing = self._member_repo.get_member(
            collection.id, member_type, member_id
        )
        if existing is not None:
            raise ConflictError("Member is already in this collection")
        member = CollectionMember(
            collection_id=collection.id,
            member_type=member_type,
            member_id=member_id,
            added_by=user_id,
        )
        self._member_repo.add(member)
        self._commit()
        self._refresh(member)
        return member

    def remove_member(
        self,
        sketch_id: UUID,
        user_id: UUID,
        collection_id: UUID,
        member_type: CollectionMemberType,
        member_id: str,
    ) -> None:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        collection = self._get_collection_or_404(sketch_id, collection_id)
        removed = self._member_repo.remove_member(
            collection.id, member_type, member_id
        )
        if not removed:
            raise NotFoundError("Member not found in this collection")
        self._commit()

    def list_members(
        self, sketch_id: UUID, user_id: UUID, collection_id: UUID
    ) -> List[CollectionMember]:
        collection = self.get_collection(sketch_id, user_id, collection_id)
        return self._member_repo.get_by_collection(collection.id)

    def _validate_member_uuid(
        self,
        sketch_id: UUID,
        member_type: CollectionMemberType,
        member_id: str,
    ) -> None:
        """Reject UUIDs that do not exist in the sketch's Neo4j graph."""
        node_uuids, edge_uuids, _ = self._graph_uuid_sets(sketch_id)
        if member_type == CollectionMemberType.NODE:
            if member_id not in node_uuids:
                raise ValidationError(
                    f"Node {member_id} not found in sketch graph"
                )
        elif member_type == CollectionMemberType.RELATIONSHIP:
            if member_id not in edge_uuids:
                raise ValidationError(
                    f"Relationship {member_id} not found in sketch graph"
                )
        else:
            raise ValidationError(f"Unknown member type: {member_type}")


def create_collection_service(db: Session) -> CollectionService:
    return CollectionService(
        db=db,
        collection_repo=CollectionRepository(db),
        member_repo=CollectionMemberRepository(db),
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
    )
