"""Enrichment launch authorization service.

Server-side launch authorization for enrichers and flows, built on
the pure gate logic in ``enrichment_gate``. Historically the
authorization discipline (authorized subjects only; identifiers
authorized through their owner) lived only in the AI chat tools,
so manual UI launches bypassed it. This service makes the REST
launch endpoints, flow launches, and sketch-wide batch commands
enforce identical semantics:

- Sketch access first: the caller needs an investigation role
  with update permission on the sketch.
- Per-target gate second (see ``enrichment_gate``): Individuals
  fail-closed to primary_subject/family_member with
  enrichment_allowed=true; identifiers authorize through their
  owner.

The AI service account is treated like any other caller: its
investigation roles decide sketch access and target roles decide
enrichment — identical to the chat path, where the job owner is
the launching user.
"""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..graph.types import GraphData, GraphNode
from ..repositories import InvestigationRepository, SketchRepository
from .collection_base import SketchScopedService
from .enrichment_gate import (
    GateVerdict,
    blocked_summary,
    evaluate_targets,
    gate_verdict,
    view_from_graph_node,
    views_from_graph,
)
from .exceptions import NotFoundError, PermissionDeniedError


class EnrichmentAuthorizationService(SketchScopedService):
    """Server-side launch authorization for enrichers and flows.

    Mirrors the chat tools' enrichment gate so manual UI launches,
    flow launches, and sketch-wide batch commands enforce the same
    discipline as AI-driven launches. Sketch access (investigation
    role with update permission) is checked first; the per-target
    gate runs second. The AI service account is treated like any
    other caller: its investigation roles decide sketch access,
    and target roles decide enrichment — identical to the chat
    path, where the job owner is the launching user.
    """

    def authorize_launch(
        self, sketch_id: UUID, user_id: UUID, node_ids: Sequence[str]
    ) -> List[GraphNode]:
        """Authorize an enricher/flow launch against target nodes.

        Args:
            sketch_id: Sketch the targets belong to.
            user_id: Launching user (update permission required).
            node_ids: Neo4j element ids of the target nodes.

        Returns:
            The resolved target GraphNodes, in request order.

        Raises:
            NotFoundError: Sketch or a target node does not exist.
            PermissionDeniedError: The caller lacks sketch access,
                or at least one target fails the enrichment gate
                (the whole launch is rejected, fail-closed).
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        graph = self._get_graph(sketch_id)
        nodes_by_id = {str(n.id): n for n in graph.nodes if n.id}
        missing = [str(nid) for nid in node_ids if str(nid) not in nodes_by_id]
        if missing:
            raise NotFoundError(
                "No entities found with provided IDs: " + ", ".join(missing)
            )
        views_by_id, edges = views_from_graph(graph)
        verdicts = evaluate_targets(node_ids, views_by_id, edges)
        blocked = [v for v in verdicts if not v.allowed]
        if blocked:
            raise PermissionDeniedError(blocked_summary(blocked))
        return [nodes_by_id[str(nid)] for nid in node_ids]

    def filter_authorized(
        self,
        sketch_id: UUID,
        user_id: UUID,
        targets: Sequence[GraphNode],
        graph: Optional[GraphData] = None,
    ) -> Tuple[List[GraphNode], List[GateVerdict]]:
        """Split batch targets into authorized and blocked.

        Used by sketch-wide batch commands, which skip blocked
        targets with recorded reasons instead of failing the batch.

        Args:
            sketch_id: Sketch the targets belong to.
            user_id: Requesting user (update permission required).
            targets: Candidate target nodes.
            graph: Pre-loaded graph, or None to load it.

        Returns:
            Tuple of (authorized target nodes, blocked verdicts).

        Raises:
            NotFoundError: Sketch does not exist.
            PermissionDeniedError: Caller lacks sketch access.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        if graph is None:
            graph = self._get_graph(sketch_id)
        views_by_id, edges = views_from_graph(graph)
        allowed: List[GraphNode] = []
        blocked: List[GateVerdict] = []
        for node in targets:
            verdict = gate_verdict(view_from_graph_node(node), views_by_id, edges)
            if verdict.allowed:
                allowed.append(node)
            else:
                blocked.append(verdict)
        return allowed, blocked


def create_enrichment_authorization_service(
    db: Session,
) -> EnrichmentAuthorizationService:
    """Create an EnrichmentAuthorizationService.

    Args:
        db: Database session.

    Returns:
        Service bound to the session's repositories.
    """
    return EnrichmentAuthorizationService(
        db=db,
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
    )
