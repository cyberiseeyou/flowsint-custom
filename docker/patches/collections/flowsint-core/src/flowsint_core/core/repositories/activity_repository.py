"""Repositories for AI-activity events and the per-sketch stop flag."""
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from ..models import ActivityEvent, SketchAiState
from .base import BaseRepository


class ActivityRepository(BaseRepository[ActivityEvent]):
    """Append-only AI-activity feed rows for one sketch."""

    model = ActivityEvent

    def get_by_sketch(
        self,
        sketch_id: UUID,
        limit: int = 100,
        since: Optional[datetime] = None,
    ) -> List[ActivityEvent]:
        """Return activity rows newest-first, optionally after ``since``.

        Args:
            sketch_id: Sketch the feed belongs to.
            limit: Maximum rows to return.
            since: When given, only rows created after this time.

        Returns:
            Activity events ordered by creation time descending.
        """
        query = (
            self._db.query(ActivityEvent)
            .filter(ActivityEvent.sketch_id == sketch_id)
            .order_by(ActivityEvent.created_at.desc(), ActivityEvent.id.desc())
        )
        if since is not None:
            query = query.filter(ActivityEvent.created_at > since)
        return query.limit(limit).all()


class SketchAiStateRepository(BaseRepository[SketchAiState]):
    """The durable per-sketch AI stop flag (one row per sketch)."""

    model = SketchAiState

    def get_by_sketch(self, sketch_id: UUID) -> Optional[SketchAiState]:
        """Return the stop-flag row for a sketch, or None.

        Args:
            sketch_id: Sketch to look up.

        Returns:
            The state row, or None when no stop was ever recorded.
        """
        return (
            self._db.query(SketchAiState)
            .filter(SketchAiState.sketch_id == sketch_id)
            .first()
        )
