"""
Shared base for the Advanced Collections services.

All collections work is scoped to one sketch: the caller must have a
role on the sketch's investigation, and every graph object referenced
(node, relationship) is validated against that sketch's Neo4j graph by
its durable ``uuid`` property -- never the Neo4j elementId.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..graph import GraphData, create_graph_service
from ..models import Sketch
from ..repositories import InvestigationRepository, SketchRepository
from .base import BaseService
from .exceptions import DatabaseError, NotFoundError


class SketchScopedService(BaseService):
    """
    Base service for sketch-scoped collections work.

    Provides the sketch lookup + investigation-role permission check
    (same mechanism as SketchService) and the Neo4j graph read path
    used to validate durable UUIDs. The graph service factory is
    injectable so tests can substitute a fake graph without Neo4j.
    """

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        graph_service_factory: Optional[Callable[..., Any]] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        # Resolved lazily in _get_graph so tests can monkeypatch the
        # module-level create_graph_service after construction.
        self._graph_service_factory = graph_service_factory

    def _get_sketch_with_permission(
        self, sketch_id: UUID, user_id: UUID, actions: List[str]
    ) -> Sketch:
        """Get sketch and verify user has permission (same as SketchService)."""
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if not sketch:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, actions)
        return sketch

    def _type_resolver_for_sketch(self, sketch_id: UUID):
        """Graph-parse type resolver bound to the sketch owner.

        Stored nodes must stay readable regardless of who reads
        the sketch: the resolver prefers types visible to the
        sketch owner and falls back to any published type with
        the node's type name (parse-only; see
        ``TypeRegistryService.build_graph_type_resolver``).
        Returns None when no resolver can be built (tests with
        fake repositories), preserving legacy behavior.
        """
        try:
            sketch = self._sketch_repo.get_by_id(sketch_id)
            owner_id = getattr(sketch, "owner_id", None)
            if owner_id is None:
                return None
            from .type_registry_service import (
                create_type_registry_service,
            )

            return create_type_registry_service(
                self._db
            ).build_graph_type_resolver(owner_id)
        except Exception:  # noqa: BLE001 - resolver is best-effort
            return None

    def _get_graph(self, sketch_id: UUID) -> GraphData:
        """Read the sketch's Neo4j graph (nodes + edges with durable uuids)."""
        factory = self._graph_service_factory or create_graph_service
        try:
            resolver = self._type_resolver_for_sketch(sketch_id)
            try:
                graph_service = factory(
                    sketch_id=str(sketch_id),
                    enable_batching=False,
                    type_resolver=resolver,
                )
            except TypeError:
                # Injected test factories may not accept a resolver.
                graph_service = factory(
                    sketch_id=str(sketch_id), enable_batching=False
                )
            return graph_service.get_sketch_graph()
        except Exception as e:
            raise DatabaseError(f"Failed to read sketch graph: {e}")

    def _graph_uuid_sets(
        self, sketch_id: UUID
    ) -> Tuple[Set[str], Set[str], GraphData]:
        """Return (node uuids, relationship uuids, full graph) for a sketch."""
        graph = self._get_graph(sketch_id)
        node_uuids = {n.uuid for n in graph.nodes if n.uuid}
        edge_uuids = {e.uuid for e in graph.edges if e.uuid}
        return node_uuids, edge_uuids, graph
