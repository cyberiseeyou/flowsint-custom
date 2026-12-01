"""Repository for Collection and CollectionMember models."""
from typing import List, Optional
from uuid import UUID

from ..enums import CollectionMemberType
from ..models import Collection, CollectionMember
from .base import BaseRepository


class CollectionRepository(BaseRepository[Collection]):
    model = Collection

    def get_by_sketch(self, sketch_id: UUID) -> List[Collection]:
        return (
            self._db.query(Collection)
            .filter(Collection.sketch_id == sketch_id)
            .order_by(Collection.created_at.asc())
            .all()
        )

    def get_top_level(self, sketch_id: UUID) -> List[Collection]:
        """Collections in a sketch with no parent (nesting roots)."""
        return (
            self._db.query(Collection)
            .filter(
                Collection.sketch_id == sketch_id,
                Collection.parent_collection_id.is_(None),
            )
            .order_by(Collection.created_at.asc())
            .all()
        )

    def get_children(self, parent_collection_id: UUID) -> List[Collection]:
        return (
            self._db.query(Collection)
            .filter(Collection.parent_collection_id == parent_collection_id)
            .order_by(Collection.created_at.asc())
            .all()
        )

    def get_by_id_and_sketch(
        self, collection_id: UUID, sketch_id: UUID
    ) -> Optional[Collection]:
        return (
            self._db.query(Collection)
            .filter(
                Collection.id == collection_id,
                Collection.sketch_id == sketch_id,
            )
            .first()
        )


class CollectionMemberRepository(BaseRepository[CollectionMember]):
    model = CollectionMember

    def get_by_collection(self, collection_id: UUID) -> List[CollectionMember]:
        return (
            self._db.query(CollectionMember)
            .filter(CollectionMember.collection_id == collection_id)
            .order_by(CollectionMember.added_at.asc())
            .all()
        )

    def get_by_member(
        self, member_id: str, member_type: Optional[CollectionMemberType] = None
    ) -> List[CollectionMember]:
        """All memberships of one graph object (by durable Neo4j uuid)."""
        query = self._db.query(CollectionMember).filter(
            CollectionMember.member_id == member_id
        )
        if member_type is not None:
            query = query.filter(CollectionMember.member_type == member_type)
        return query.all()

    def get_member(
        self,
        collection_id: UUID,
        member_type: CollectionMemberType,
        member_id: str,
    ) -> Optional[CollectionMember]:
        return (
            self._db.query(CollectionMember)
            .filter(
                CollectionMember.collection_id == collection_id,
                CollectionMember.member_type == member_type,
                CollectionMember.member_id == member_id,
            )
            .first()
        )

    def remove_member(
        self,
        collection_id: UUID,
        member_type: CollectionMemberType,
        member_id: str,
    ) -> bool:
        """Remove one member from a collection. Returns False if absent."""
        member = self.get_member(collection_id, member_type, member_id)
        if member is None:
            return False
        self.delete(member)
        return True
