"""
Sketch service for managing sketches and graph operations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..graph import GraphNode, create_graph_service
from ..graph.types import GraphData
from ..models import Sketch
from ..repositories import InvestigationRepository, SketchRepository
from .base import BaseService
from .exceptions import (
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)

if TYPE_CHECKING:
    from .type_registry_service import TypeRegistryService


class SketchService(BaseService):
    """
    Service for sketch CRUD operations and graph interactions.
    """

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        type_registry_service: Optional[TypeRegistryService] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        self._type_registry = type_registry_service

    def _get_sketch_with_permission(
        self, sketch_id: UUID, user_id: UUID, actions: List[str]
    ) -> Sketch:
        """Get sketch and verify user has permission."""
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if not sketch:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, actions)
        return sketch

    def list_sketches(self, user_id: UUID) -> List[Sketch]:
        """Get all sketches owned by a user."""
        return self._sketch_repo.get_by_owner(user_id)

    def get_by_id(self, sketch_id: UUID, user_id: UUID) -> Sketch:
        """Get a sketch by ID with permission check."""
        return self._get_sketch_with_permission(sketch_id, user_id, ["read"])

    def create(
        self,
        title: str,
        description: Optional[str],
        investigation_id: UUID,
        owner_id: UUID,
    ) -> Sketch:
        if not investigation_id:
            raise ValidationError("Investigation not found")

        self._check_permission(owner_id, investigation_id, ["create"])

        sketch = Sketch(
            title=title,
            description=description,
            investigation_id=investigation_id,
            owner_id=owner_id,
        )
        self._sketch_repo.add(sketch)
        self._commit()
        self._refresh(sketch)
        return sketch

    def update(self, sketch_id: UUID, user_id: UUID, updates: Dict[str, Any]) -> Sketch:
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        for key, value in updates.items():
            if hasattr(sketch, key):
                setattr(sketch, key, value)

        self._commit()
        self._refresh(sketch)
        return sketch

    def delete(self, sketch_id: UUID, user_id: UUID) -> None:
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["delete"])

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            graph_service.delete_all_sketch_nodes()
        except Exception as e:
            print(f"Neo4j cleanup error: {e}")
            raise DatabaseError("Failed to clean up graph data")

        self._sketch_repo.delete(sketch)
        self._commit()

    # --- Graph operations ---

    def get_graph(
        self, sketch_id: UUID, user_id: UUID, format: Optional[str] = None
    ) -> Dict[str, Any]:
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["read"])

        resolver = (
            self._type_registry.build_graph_type_resolver(user_id)
            if self._type_registry
            else None
        )
        graph_service = create_graph_service(
            sketch_id=str(sketch_id),
            enable_batching=False,
            type_resolver=resolver,
        )
        graph_data = graph_service.get_sketch_graph()

        if format == "inline":
            from flowsint_core.utils import get_inline_relationships

            return get_inline_relationships(graph_data.nodes, graph_data.edges)

        graph = graph_data.model_dump(mode="json", serialize_as_any=True)
        return {"nds": graph["nodes"], "rls": graph["edges"]}

    def add_node(
        self, sketch_id: UUID, user_id: UUID, node: GraphNode
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            node_id = graph_service.create_node(node)
        except ValidationError:
            # Structured refusals (e.g. the Track K variant-
            # duplicate guard redirect) reach the caller intact;
            # they are not database failures.
            raise
        except Exception as e:
            print(e)
            raise DatabaseError(f"Database error: {str(e)}")

        if not node_id:
            raise ValidationError("Node creation failed")

        node.id = node_id
        return {"status": "node added", "node": node}

    def add_relationship(
        self,
        sketch_id: UUID,
        user_id: UUID,
        source: str,
        target: str,
        label: str = "RELATED_TO",
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            result = graph_service.create_relationship_by_element_id(
                from_element_id=source,
                to_element_id=target,
                rel_label=label,
            )
        except Exception as e:
            print(f"Edge creation error: {e}")
            raise DatabaseError("Failed to create edge")

        if not result:
            raise ValidationError("Edge creation failed")

        return {"status": "edge added", "edge": result}

    def update_node(
        self, sketch_id: UUID, user_id: UUID, node_id: str, updates: Dict[str, Any]
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            from .undo_service import capture_node_edit_payload

            undo_payload = capture_node_edit_payload(
                graph_service, node_id, updates
            )
            updated_element_id = graph_service.update_node(
                element_id=node_id, updates=updates
            )
        except Exception as e:
            print(f"Node update error: {e}")
            raise DatabaseError("Failed to update node")

        if not updated_element_id:
            raise NotFoundError("Node not found or not accessible")

        if undo_payload:
            from .undo_service import record_undo_action_safe

            record_undo_action_safe(
                self._db, sketch_id, user_id, "node_edit",
                f"Edit node '{undo_payload.get('label') or node_id}'",
                undo_payload,
            )
        return {"status": "node updated", "node": {"id": updated_element_id}}

    def update_node_positions(
        self, sketch_id: UUID, user_id: UUID, positions: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        if not positions:
            return {"status": "no positions to update", "count": 0}

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            updated_count = graph_service.update_nodes_positions(positions=positions)
        except Exception as e:
            print(f"Position update error: {e}")
            raise DatabaseError("Failed to update node positions")

        return {"status": "positions updated", "count": updated_count}

    def delete_nodes(
        self, sketch_id: UUID, user_id: UUID, node_ids: List[str]
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            from .undo_service import capture_node_delete_payload

            undo_payload = capture_node_delete_payload(graph_service, node_ids)
            deleted_count = graph_service.delete_nodes(node_ids)
        except Exception as e:
            print(f"Node deletion error: {e}")
            raise DatabaseError("Failed to delete nodes")

        if deleted_count and undo_payload.get("nodes"):
            from .undo_service import record_undo_action_safe

            labels = ", ".join(
                str(n.get("label") or n.get("element_id"))
                for n in undo_payload["nodes"][:3]
            )
            record_undo_action_safe(
                self._db, sketch_id, user_id, "node_delete",
                f"Delete node '{labels}'"
                if len(undo_payload["nodes"]) == 1
                else f"Delete {len(undo_payload['nodes'])} nodes ({labels})",
                undo_payload,
            )
        return {"status": "nodes deleted", "count": deleted_count}

    def delete_relationships(
        self, sketch_id: UUID, user_id: UUID, relationship_ids: List[str]
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            from .undo_service import capture_edge_delete_payload

            undo_payload = capture_edge_delete_payload(
                graph_service, relationship_ids
            )
            deleted_count = graph_service.delete_relationships(relationship_ids)
        except Exception as e:
            print(f"Relationship deletion error: {e}")
            raise DatabaseError("Failed to delete relationships")

        if deleted_count and undo_payload.get("edges"):
            from .undo_service import record_undo_action_safe

            first = undo_payload["edges"][0]
            record_undo_action_safe(
                self._db, sketch_id, user_id, "edge_delete",
                f"Delete relationship '{first.get('label')}' "
                f"({first.get('source_label')} → {first.get('target_label')})"
                if len(undo_payload["edges"]) == 1
                else f"Delete {len(undo_payload['edges'])} relationships",
                undo_payload,
            )
        return {"status": "relationships deleted", "count": deleted_count}

    def update_relationship(
        self,
        sketch_id: UUID,
        user_id: UUID,
        relationship_id: str,
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            from .undo_service import capture_edge_edit_payload

            undo_payload = capture_edge_edit_payload(
                graph_service, relationship_id, dict(data or {})
            )
            result = graph_service.update_relationship(
                element_id=relationship_id, properties=data
            )
        except Exception as e:
            print(f"Relationship update error: {e}")
            raise DatabaseError("Failed to update relationship")

        if not result:
            raise NotFoundError("Relationship not found or not accessible")

        if undo_payload:
            from .undo_service import record_undo_action_safe

            if result.get("id"):
                undo_payload["element_id"] = str(result["id"])
            record_undo_action_safe(
                self._db, sketch_id, user_id, "edge_edit",
                f"Edit relationship '{undo_payload['after'].get('label')}'",
                undo_payload,
            )
        return {
            "status": "relationship updated",
            "relationship": {
                "id": result["id"],
                "label": result["type"],
                "data": result["data"],
            },
        }

    def merge_nodes(
        self,
        sketch_id: UUID,
        user_id: UUID,
        old_node_ids: List[str],
        new_node_id: str,
        node_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        from flowsint_core.utils import flatten

        self._get_sketch_with_permission(sketch_id, user_id, ["update"])

        if not old_node_ids:
            raise ValidationError("oldNodes cannot be empty")

        node_type = node_data.get("type", "Node")
        properties = {
            "type": node_type.lower(),
            "label": node_data.get("label", "Merged Node"),
        }
        flattened_data = flatten(node_data)
        properties.update(flattened_data)

        try:
            graph_service = create_graph_service(
                sketch_id=str(sketch_id), enable_batching=False
            )
            from .undo_service import capture_merge_ui_before

            undo_before = capture_merge_ui_before(graph_service, old_node_ids)
            new_node_element_id = graph_service.merge_nodes(
                old_node_ids=old_node_ids,
                new_node_data=properties,
                new_node_id=new_node_id,
            )
        except Exception as e:
            print(f"Node merge error: {e}")
            raise DatabaseError(f"Failed to merge nodes: {str(e)}")

        if not new_node_element_id:
            raise DatabaseError("Failed to merge nodes")

        try:
            from .undo_service import finalize_merge_ui_payload, record_undo_action_safe

            undo_payload = finalize_merge_ui_payload(
                graph_service, undo_before, new_node_element_id
            )
            old_labels = ", ".join(
                str(n.get("label") or n.get("element_id"))
                for n in undo_payload.get("old_nodes") or []
            )
            record_undo_action_safe(
                self._db, sketch_id, user_id, "merge_ui",
                f"Merge {old_labels} into "
                f"'{undo_payload.get('new_node_label') or 'Merged Node'}'",
                undo_payload,
            )
        except Exception as e:  # noqa: BLE001 - undo recording is best-effort
            print(f"Merge undo record skipped: {e}")
        return {
            "status": "nodes merged",
            "count": len(old_node_ids),
            "new_node_id": new_node_element_id,
        }

    def get_neighbors(
        self, sketch_id: UUID, user_id: UUID, node_id: str
    ) -> Dict[str, Any]:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])

        try:
            resolver = (
                self._type_registry.build_graph_type_resolver(user_id)
                if self._type_registry
                else None
            )
            graph_service = create_graph_service(
                sketch_id=str(sketch_id),
                type_resolver=resolver,
            )
            result = graph_service.get_neighbors(node_id)
        except Exception as e:
            print(e)
            raise DatabaseError("Failed to retrieve related nodes")

        if not result.nodes:
            raise NotFoundError("Node not found")

        return {"nds": result.nodes, "rls": result.edges}

    def export_sketch(
        self, sketch_id: UUID, user_id: UUID, format: str = "json"
    ) -> Dict[str, Any]:
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["read"])

        resolver = (
            self._type_registry.build_graph_type_resolver(user_id)
            if self._type_registry
            else None
        )
        graph_service = create_graph_service(
            sketch_id=str(sketch_id),
            enable_batching=False,
            type_resolver=resolver,
        )
        graph_data = graph_service.get_sketch_graph()

        if format == "json":
            return {
                "sketch": {
                    "id": str(sketch.id),
                    "title": sketch.title,
                    "description": sketch.description,
                },
                "nodes": [node.model_dump(mode="json") for node in graph_data.nodes],
                "edges": [edge.model_dump(mode="json") for edge in graph_data.edges],
            }
        else:
            raise ValidationError(f"Unsupported format: {format}")


def create_sketch_service(db: Session) -> SketchService:
    from ..repositories import CustomTypeRepository
    from .type_registry_service import TypeRegistryService

    return SketchService(
        db=db,
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
        type_registry_service=TypeRegistryService(
            db=db, custom_type_repo=CustomTypeRepository(db)
        ),
    )
