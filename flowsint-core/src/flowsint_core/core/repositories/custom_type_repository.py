"""Repository for CustomType model.

Visibility scope: a custom type is ``private`` (visible only to
its owner) or ``shared`` (visible to every user, including the AI
service account, once published). The ``*_visible*`` queries
implement that scope; the owner-only queries remain for
management operations (update/delete stay owner-only).
"""
from typing import List, Optional
from uuid import UUID

from sqlalchemy import func, or_

from ..models import CustomType
from .base import BaseRepository


class CustomTypeRepository(BaseRepository[CustomType]):
    """Custom type persistence with visibility-scoped reads."""

    model = CustomType

    def get_by_owner(
        self, owner_id: UUID, status: Optional[str] = None
    ) -> List[CustomType]:
        """List one owner's custom types, newest first.

        Args:
            owner_id: Owner profile id.
            status: Optional status filter.

        Returns:
            The owner's custom types.
        """
        query = self._db.query(CustomType).filter(CustomType.owner_id == owner_id)
        if status:
            query = query.filter(CustomType.status == status)
        return query.order_by(CustomType.created_at.desc()).all()

    def get_by_id_and_owner(
        self, custom_type_id: UUID, owner_id: UUID
    ) -> Optional[CustomType]:
        """Fetch a custom type owned by the given user.

        Args:
            custom_type_id: Custom type id.
            owner_id: Owner profile id.

        Returns:
            The custom type, or None.
        """
        return (
            self._db.query(CustomType)
            .filter(
                CustomType.id == custom_type_id,
                CustomType.owner_id == owner_id,
            )
            .first()
        )

    def get_by_name_and_owner(
        self, name: str, owner_id: UUID
    ) -> Optional[CustomType]:
        """Fetch a custom type by exact name for one owner.

        Args:
            name: Custom type name.
            owner_id: Owner profile id.

        Returns:
            The custom type, or None.
        """
        return (
            self._db.query(CustomType)
            .filter(CustomType.owner_id == owner_id, CustomType.name == name)
            .first()
        )

    def get_published_by_owner(self, owner_id: UUID) -> List[CustomType]:
        """List one owner's published custom types.

        Args:
            owner_id: Owner profile id.

        Returns:
            Published custom types owned by the user.
        """
        return (
            self._db.query(CustomType)
            .filter(
                CustomType.owner_id == owner_id,
                CustomType.status == "published",
            )
            .all()
        )

    def get_published_by_name_and_owner(
        self, name: str, owner_id: UUID
    ) -> Optional[CustomType]:
        """Fetch an owner's published custom type by name (any case).

        Args:
            name: Custom type name.
            owner_id: Owner profile id.

        Returns:
            The custom type, or None.
        """
        return (
            self._db.query(CustomType)
            .filter(
                CustomType.owner_id == owner_id,
                CustomType.status == "published",
                func.lower(CustomType.name) == name.lower(),
            )
            .first()
        )

    # -- Visibility-scoped reads -------------------------------------
    # A type is visible to a user when the user owns it (any
    # status) or it is shared and published.

    def _visible_filter(self, user_id: UUID):
        """SQLAlchemy filter for types visible to a user."""
        return or_(
            CustomType.owner_id == user_id,
            (CustomType.visibility == "shared")
            & (CustomType.status == "published"),
        )

    def list_visible(
        self, user_id: UUID, status: Optional[str] = None
    ) -> List[CustomType]:
        """List custom types visible to a user.

        Own types (any status) plus other users' shared published
        types. A status filter applies to own types; shared types
        only appear when the filter admits ``published``.

        Args:
            user_id: Viewing user profile id.
            status: Optional status filter.

        Returns:
            Visible custom types, newest first.
        """
        query = self._db.query(CustomType).filter(self._visible_filter(user_id))
        if status:
            query = query.filter(CustomType.status == status)
        return query.order_by(CustomType.created_at.desc()).all()

    def get_visible_by_id(
        self, custom_type_id: UUID, user_id: UUID
    ) -> Optional[CustomType]:
        """Fetch a custom type visible to a user by id.

        Args:
            custom_type_id: Custom type id.
            user_id: Viewing user profile id.

        Returns:
            The custom type, or None when not visible.
        """
        return (
            self._db.query(CustomType)
            .filter(
                CustomType.id == custom_type_id,
                self._visible_filter(user_id),
            )
            .first()
        )

    def get_visible_published_by_name(
        self, name: str, user_id: UUID
    ) -> Optional[CustomType]:
        """Resolve a published custom type by name for a user.

        The user's own type wins name collisions; otherwise the
        earliest shared published type with that name resolves, so
        resolution is deterministic across users.

        Args:
            name: Custom type name (any case).
            user_id: Viewing user profile id.

        Returns:
            The resolved custom type, or None.
        """
        return (
            self._db.query(CustomType)
            .filter(
                CustomType.status == "published",
                func.lower(CustomType.name) == name.lower(),
                self._visible_filter(user_id),
            )
            .order_by(
                (CustomType.owner_id != user_id).asc(),
                CustomType.created_at.asc(),
            )
            .first()
        )

    def get_visible_by_name(
        self, name: str, user_id: UUID
    ) -> Optional[CustomType]:
        """Resolve any visible custom type by name for a user.

        Like :meth:`get_visible_published_by_name` but own drafts
        also resolve (used by type detail reads).

        Args:
            name: Custom type name (any case).
            user_id: Viewing user profile id.

        Returns:
            The resolved custom type, or None.
        """
        return (
            self._db.query(CustomType)
            .filter(
                func.lower(CustomType.name) == name.lower(),
                self._visible_filter(user_id),
            )
            .order_by(
                (CustomType.owner_id != user_id).asc(),
                CustomType.created_at.asc(),
            )
            .first()
        )

    def get_published_by_name_any(self, name: str) -> Optional[CustomType]:
        """Earliest published type with this name, any owner/scope.

        Graph-parse fallback only: a node already stored in a
        sketch must remain readable even when its type is another
        user's private type (the node data is already visible to
        sketch members; this never feeds type lists or pickers).

        Args:
            name: Custom type name (case-insensitive).

        Returns:
            The earliest-created published match, or None.
        """
        return (
            self._db.query(CustomType)
            .filter(
                func.lower(CustomType.name) == name.lower(),
                CustomType.status == "published",
            )
            .order_by(CustomType.created_at.asc())
            .first()
        )

    def list_visible_published(self, user_id: UUID) -> List[CustomType]:
        """List published custom types visible to a user.

        Args:
            user_id: Viewing user profile id.

        Returns:
            Published visible custom types (own first, then
            earliest-created), deduplicated by lowercase name so
            the type picker never shows two types with one name.
        """
        rows = (
            self._db.query(CustomType)
            .filter(
                CustomType.status == "published",
                self._visible_filter(user_id),
            )
            .order_by(
                (CustomType.owner_id != user_id).asc(),
                CustomType.created_at.asc(),
            )
            .all()
        )
        seen = set()
        deduped: List[CustomType] = []
        for row in rows:
            key = row.name.lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
        return deduped
