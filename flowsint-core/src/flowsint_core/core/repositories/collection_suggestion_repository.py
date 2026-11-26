"""Repository for CollectionSuggestion model."""
from typing import List, Optional
from uuid import UUID

from ..enums import SuggestionStatus
from ..models import CollectionSuggestion
from .base import BaseRepository


class CollectionSuggestionRepository(BaseRepository[CollectionSuggestion]):
    model = CollectionSuggestion

    def get_by_sketch(self, sketch_id: UUID) -> List[CollectionSuggestion]:
        return (
            self._db.query(CollectionSuggestion)
            .filter(CollectionSuggestion.sketch_id == sketch_id)
            .order_by(CollectionSuggestion.created_at.desc())
            .all()
        )

    def get_pending(self, sketch_id: UUID) -> List[CollectionSuggestion]:
        """Suggestions still awaiting an investigator decision."""
        return (
            self._db.query(CollectionSuggestion)
            .filter(
                CollectionSuggestion.sketch_id == sketch_id,
                CollectionSuggestion.status == SuggestionStatus.PENDING,
            )
            .order_by(CollectionSuggestion.created_at.desc())
            .all()
        )

    def get_by_id_and_sketch(
        self, suggestion_id: UUID, sketch_id: UUID
    ) -> Optional[CollectionSuggestion]:
        return (
            self._db.query(CollectionSuggestion)
            .filter(
                CollectionSuggestion.id == suggestion_id,
                CollectionSuggestion.sketch_id == sketch_id,
            )
            .first()
        )

    def get_by_status(
        self, sketch_id: UUID, status: SuggestionStatus
    ) -> List[CollectionSuggestion]:
        return (
            self._db.query(CollectionSuggestion)
            .filter(
                CollectionSuggestion.sketch_id == sketch_id,
                CollectionSuggestion.status == status,
            )
            .order_by(CollectionSuggestion.created_at.desc())
            .all()
        )
