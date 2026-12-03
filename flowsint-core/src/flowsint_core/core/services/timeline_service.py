"""Coordinated timeline read model for a sketch.

The timeline service assembles the structured events, swimlanes,
briefing highlights, and node/edge activity intervals that power
the timeline panel's brush-to-graph coordination. All derivation
is deterministic and lives in ``analysis_generation``; this service
only loads the graph, observations, and relationship
classifications under the sketch permission check.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List
from uuid import UUID

from sqlalchemy.orm import Session

from ..models import RelationshipClassification
from ..repositories import (
    InvestigationRepository,
    ObservationRepository,
    SketchRepository,
)
from .analysis_generation import (
    build_timeline_activity,
    build_timeline_events,
    build_timeline_highlights,
    build_timeline_lanes,
)
from .collection_base import SketchScopedService
from .provenance_service import _normalize_classification, _normalize_observation


class TimelineService(SketchScopedService):
    """Read-only timeline aggregation for one sketch."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        observation_repo: ObservationRepository,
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
        self._observation_repo = observation_repo

    def _classifications(self, sketch_id: UUID) -> Dict[str, Dict[str, Any]]:
        """Relationship classifications keyed by relationship uuid.

        Args:
            sketch_id: The sketch whose classifications to load.

        Returns:
            Normalized classification dicts by relationship uuid.
        """
        rows = (
            self._db.query(RelationshipClassification)
            .filter(RelationshipClassification.sketch_id == sketch_id)
            .all()
        )
        return {
            str(row.relationship_uuid): _normalize_classification(row)
            for row in rows
        }

    def get_timeline(self, sketch_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Build the coordinated timeline payload for a sketch.

        Args:
            sketch_id: The sketch to build the timeline for.
            user_id: The requesting user (read permission required).

        Returns:
            Payload with ``events``, ``lanes``, ``highlights``,
            ``activity`` intervals, historical ``bounds``, and
            ``primary_node_ids`` (brush anchors that stay lit).
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        graph = self._get_graph(sketch_id)
        dumped = graph.model_dump(mode="json", serialize_as_any=True)
        nodes: List[Dict[str, Any]] = dumped.get("nodes") or []
        edges: List[Dict[str, Any]] = dumped.get("edges") or []

        observation_rows = self._observation_repo.get_by_sketch(sketch_id, limit=5000)
        observations = []
        for row in observation_rows:
            normalized = _normalize_observation(row)
            normalized["node_uuid"] = str(getattr(row, "node_uuid", "") or "")
            observations.append(normalized)

        events = build_timeline_events(nodes, edges, observations)
        activity = build_timeline_activity(
            nodes, edges, events, observations, self._classifications(sketch_id)
        )
        lanes = build_timeline_lanes(events, nodes)
        highlights = build_timeline_highlights(events)

        historical = [e for e in events if e.get("historical", True)]
        bounds = None
        if historical:
            bounds = {
                "start": min(str(e["start"]) for e in historical),
                "end": max(str(e["end"]) for e in historical),
            }
        primary_node_ids = [
            str(n.get("id"))
            for n in nodes
            if str((n.get("nodeProperties") or {}).get("investigation_role") or "")
            == "primary_subject"
            and n.get("id")
        ]
        return {
            "sketch_id": str(sketch_id),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "events": events,
            "lanes": lanes,
            "highlights": highlights,
            "activity": activity,
            "bounds": bounds,
            "primary_node_ids": primary_node_ids,
            "counts": {
                "events": len(events),
                "historical_events": len(historical),
                "highlights": len(highlights),
                "lanes": len(lanes),
            },
        }


def create_timeline_service(db: Session) -> TimelineService:
    """Factory mirroring the other sketch-scoped services.

    Args:
        db: The database session.

    Returns:
        A TimelineService bound to ``db``.
    """
    return TimelineService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        ObservationRepository(db),
    )
