"""
Graph service for high-level graph operations.

This module provides a service layer for graph operations,
integrating repository and logging functionality.
"""

from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Protocol

from flowsint_types import FlowsintType
from pydantic import BaseModel

from .repository import Neo4jGraphRepository
from .repository_protocol import GraphRepositoryProtocol
from .serializer import GraphSerializer, TypeResolver
from .types import GraphData, GraphDict, GraphNode

# Observation source for graph writes in the current execution
# context. The chat executor sets this to "ai_assistant" so AI-made
# writes are attributed to the assistant, not the investigator.
observation_source_context: ContextVar[str] = ContextVar(
    "observation_source_context", default="investigator"
)


class LoggerProtocol(Protocol):
    """Protocol for logger implementations."""

    @staticmethod
    def graph_append(sketch_id: str, message: Dict[str, Any]) -> None:
        """Log a graph append message."""
        ...


class GraphService:
    """
    High-level service for graph operations.

    This service provides a clean interface for enricher operations,
    handling both graph persistence and logging with proper separation of concerns.

    This service can support FlowsintType input or GraphNode input.
    """

    def __init__(
        self,
        sketch_id: str,
        repository: GraphRepositoryProtocol,
        logger: Optional[LoggerProtocol] = None,
        enable_batching: bool = False,
        type_resolver: Optional[TypeResolver] = None,
    ):
        """
        Initialize the graph service.

        Args:
            sketch_id: Investigation sketch ID
            repository: Repository instance (required - dependency injection)
            logger: Optional logger instance
            enable_batching: Enable batch operations
            type_resolver: Optional callable to resolve custom types by name

        Raises:
            ValueError: If repository is not provided
        """
        if repository is None:
            raise ValueError(
                "repository is required. Use create_graph_service() factory "
                "or provide a GraphRepositoryProtocol implementation."
            )
        self._sketch_id = sketch_id
        self._repository = repository
        self._logger = logger
        self._enable_batching = enable_batching
        self._type_resolver = type_resolver
        # Source label recorded on observations for writes through this
        # service instance ("investigator" for UI/API, "ai_assistant"
        # for chat). Enricher runs record via the Celery task diff.
        self.observation_source = "investigator"
        self.record_observations = True

    def _effective_observation_source(self) -> str:
        if self.observation_source != "investigator":
            return self.observation_source
        return observation_source_context.get()

    def _after_node_write(self, element_id: Optional[str]) -> None:
        """Best-effort provenance recording after a non-batched write.

        Records observations for the node's data properties and syncs
        the primary-subject record when role properties are present.
        Never raises into the graph write path.
        """
        if not self.record_observations or not element_id:
            return
        try:
            rows = self._repository.get_nodes_by_ids([element_id], self._sketch_id)
            if not rows:
                return
            props = rows[0].get("data") or rows[0]
            node_uuid = props.get("uuid")
            if not node_uuid:
                return
            # Repository rows carry flattened storage keys
            # (nodeProperties.<name>); normalize to bare names. The
            # nested entity keys are authoritative: overlay them
            # after top-level duplicates so a stale top-level mirror
            # value can never win over the entity value.
            normalized: Dict[str, Any] = {}
            for k, v in props.items():
                if k.startswith("nodeMetadata."):
                    continue
                if not k.startswith("nodeProperties."):
                    normalized[k] = v
            for k, v in props.items():
                if k.startswith("nodeProperties."):
                    normalized[k[len("nodeProperties."):]] = v
            props = normalized
            from flowsint_core.core.services.observation_service import (
                record_node_write_observations,
            )

            record_node_write_observations(
                self._sketch_id, str(node_uuid), props,
                default_source=self._effective_observation_source(),
            )
            if "investigation_role" in props:
                self._sync_subject_record(str(node_uuid), props)
        except Exception:
            # Provenance recording must never fail a graph write.
            pass

    def _sync_subject_record(self, node_uuid: str, props: Dict[str, Any]) -> None:
        """Mirror role properties into the primary_subjects record."""
        from uuid import UUID as _UUID

        from flowsint_core.core.enums import InvestigationRole
        from flowsint_core.core.models import PrimarySubject
        from flowsint_core.core.postgre_db import SessionLocal
        from flowsint_core.core.repositories import (
            PrimarySubjectRepository,
            SketchRepository,
        )

        role_raw = str(props.get("investigation_role") or "").lower()
        try:
            role = InvestigationRole(role_raw)
        except ValueError:
            return
        allowed_raw = props.get("enrichment_allowed")
        allowed = allowed_raw is True or (
            isinstance(allowed_raw, str)
            and allowed_raw.strip().lower() in {"true", "1", "yes"}
        ) or allowed_raw == 1
        allowed = allowed and role in (
            InvestigationRole.PRIMARY_SUBJECT,
            InvestigationRole.FAMILY_MEMBER,
        )
        session = SessionLocal()
        try:
            sketch_id = _UUID(str(self._sketch_id))
            repo = PrimarySubjectRepository(session)
            record = repo.get_by_node(sketch_id, node_uuid)
            if record is None:
                sketch = SketchRepository(session).get_by_id(sketch_id)
                record = PrimarySubject(
                    investigation_id=sketch.investigation_id if sketch else None,
                    sketch_id=sketch_id,
                    node_uuid=node_uuid,
                    designated_via="graph_write",
                )
                repo.add(record)
            record.node_label = props.get("nodeLabel") or record.node_label
            record.role = role
            record.enrichment_allowed = allowed
            session.commit()
        finally:
            session.close()

    @property
    def sketch_id(self) -> str:
        """Get the sketch ID."""
        return self._sketch_id

    @property
    def repository(self) -> GraphRepositoryProtocol:
        """Get the underlying repository."""
        return self._repository

    def create_node(self, node_obj: GraphNode) -> str | None:
        """
        Create or update a node in the graph.

        Supports one signatures:
         - GraphNode object: create_node(obj)

        Args:
            node_obj: a GraphNode object
        """

        if isinstance(node_obj, FlowsintType):
            raise Exception(
                "create_node method takes a GraphNode as input. If you want to insert a node from a FlowsintType, please use create_node_from_flowsint_type method."
            )

        neo4j_node_dict: GraphDict = GraphSerializer.graph_node_to_neo4j_dict(node_obj)

        if self._enable_batching:
            self._repository.add_to_batch(
                "node",
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
        else:
            element_id = self._repository.create_node(
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
            self._after_node_write(element_id)
            return element_id

    def create_node_from_flowsint_type(self, node_obj: FlowsintType) -> str | None:
        """
        Create or update a node in the graph.

        Supports one signatures:
         - FlowsintType object: create_node(obj)

        Args:
            node_obj: a FlowsintType object
        """

        if isinstance(node_obj, GraphNode):
            raise Exception(
                "create_node_from_flowsint_type method takes a FlowsintType as input. If you want to insert a node from a GraphNode, please use create_node method."
            )

        neo4j_node_dict: GraphDict = GraphSerializer.flowsint_type_to_neo4j_dict(
            node_obj
        )

        if self._enable_batching:
            self._repository.add_to_batch(
                "node",
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
        else:
            element_id = self._repository.create_node(
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
            self._after_node_write(element_id)
            return element_id

    def get_sketch_graph(self) -> GraphData:
        graph_data = self.repository.get_sketch_graph(self.sketch_id)
        nodes = GraphSerializer.deserialize_nodes(
            graph_data.get("nodes", []), type_resolver=self._type_resolver
        )
        edges = GraphSerializer.deserialize_edges(graph_data.get("edges", []))
        return GraphData(nodes=nodes, edges=edges)

    def get_nodes_by_ids(self, node_ids: List[str]) -> List[GraphNode]:
        nodes = self.repository.get_nodes_by_ids(node_ids, self.sketch_id)
        return GraphSerializer.deserialize_nodes(
            nodes, type_resolver=self._type_resolver
        )

    def get_nodes_by_ids_for_task(self, node_ids: List[str]) -> List[BaseModel]:
        nodes = self.get_nodes_by_ids(node_ids)
        return [GraphSerializer.graph_node_to_flowsint_type(node) for node in nodes]

    def create_relationship(
        self,
        from_obj: BaseModel,
        to_obj: BaseModel,
        rel_label: str = "IS_RELATED_TO",
        properties: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Create a relationship between two nodes.

        Supports 1 signature:
         - Pydantic objects: create_relationship(obj1, obj2, "rel_label")

        Args:
            from_obj: A GraphNode object (source)
            to_obj: A GraphNode object (target)
            rel_label: Relationship label (ex: "IS_CONNECTED_TO")
            **properties: Additional relationship properties
        """

        neo4j_rel_dict: GraphDict = GraphSerializer.graph_edge_to_neo4j_dict(
            from_obj, to_obj, rel_label, properties=properties
        )

        if self._enable_batching:
            self._repository.add_to_batch(
                "relationship",
                rel_obj=neo4j_rel_dict,
                sketch_id=self._sketch_id,
            )
        else:
            self._repository.create_relationship(
                rel_obj=neo4j_rel_dict,
                sketch_id=self._sketch_id,
            )

    def create_relationship_by_element_id(
        self,
        from_element_id: str,
        to_element_id: str,
        rel_label: str = "IS_RELATED_TO",
        properties: Optional[Dict[str, Any]] = None,
    ):
        return self._repository.create_relationship_by_element_id(
            from_element_id=from_element_id,
            to_element_id=to_element_id,
            rel_label=rel_label,
            sketch_id=self._sketch_id,
            properties=properties,
        )

    def get_neighbors(self, node_id: str) -> GraphData:
        graph_data = self._repository.get_neighbors(
            node_id=node_id,
            sketch_id=self._sketch_id,
        )
        nodes = GraphSerializer.deserialize_nodes(
            graph_data.get("nodes", []), type_resolver=self._type_resolver
        )
        edges = GraphSerializer.deserialize_edges(graph_data.get("edges", []))
        return GraphData(nodes=nodes, edges=edges)

    def update_node(self, element_id: str, updates: Dict[str, Any]) -> str | None:
        flatten_updates = GraphSerializer.flatten(updates)
        """Update a node by its element ID."""
        result = self._repository.update_node(
            element_id=element_id,
            updates=flatten_updates,
            sketch_id=self._sketch_id,
        )
        self._after_node_write(element_id)
        return result

    def update_nodes_positions(self, positions: List[Dict[str, Any]]) -> int:
        """Update positions (x, y) for multiple nodes in batch."""
        return self._repository.update_nodes_positions(
            positions=positions,
            sketch_id=self._sketch_id,
        )

    def delete_nodes(self, node_ids: List[str]) -> int:
        """Delete nodes by their element IDs."""
        return self._repository.delete_nodes(
            node_ids=node_ids,
            sketch_id=self._sketch_id,
        )

    def delete_relationships(self, relationship_ids: List[str]) -> int:
        """Delete relationships by their element IDs."""
        return self._repository.delete_relationships(
            relationship_ids=relationship_ids,
            sketch_id=self._sketch_id,
        )

    def delete_all_sketch_nodes(self) -> int:
        """Delete all nodes and relationships for the sketch."""
        return self._repository.delete_all_sketch_nodes(
            sketch_id=self._sketch_id,
        )

    def update_relationship(
        self, element_id: str, properties: Dict[str, Any]
    ) -> Dict[str, Any] | None:
        """Update a relationship by its element ID."""
        return self._repository.update_relationship(
            element_id=element_id,
            rel_obj=properties,
            sketch_id=self._sketch_id,
        )

    def merge_nodes(
        self,
        old_node_ids: List[str],
        new_node_data: Dict[str, Any],
        new_node_id: str | None = None,
    ) -> str | None:
        """Merge multiple nodes into one, transferring all relationships."""
        return self._repository.merge_nodes(
            old_node_ids=old_node_ids,
            new_node_data=new_node_data,
            new_node_id=new_node_id,
            sketch_id=self._sketch_id,
        )

    def batch_create_nodes(self, nodes: List[GraphDict]) -> Dict[str, Any]:
        """Create multiple nodes in a single batch transaction."""
        return self._repository.batch_create_nodes(
            nodes=nodes,
            sketch_id=self._sketch_id,
        )

    def batch_create_edges_by_element_id(
        self, edges: List[GraphDict]
    ) -> Dict[str, Any]:
        """Create multiple edges using element IDs in a single batch transaction."""
        return self._repository.batch_create_edges_by_element_id(
            edges=edges,
            sketch_id=self._sketch_id,
        )

    def log_graph_message(self, message: str) -> None:
        """
        Log a graph operation message.

        Args:
            message: Message to log
        """
        if self._logger:
            self._logger.graph_append(self._sketch_id, {"message": message})

    def flush(self) -> None:
        """Flush any pending batch operations."""
        if self._enable_batching:
            self._repository.flush_batch()

    def query(self, cypher: str, parameters: Dict[str, Any] = None) -> list:
        """
        Execute a custom Cypher query.

        Args:
            cypher: Cypher query string
            parameters: Query parameters

        Returns:
            List of result records
        """
        return self._repository.query(cypher, parameters)

    def set_batch_size(self, size: int) -> None:
        """
        Set the batch size for operations.

        Args:
            size: Number of operations to batch
        """
        self._repository.set_batch_size(size)

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - auto-flush batch."""
        if exc_type is None:
            self.flush()


def create_graph_service(
    sketch_id: str,
    enable_batching: bool = True,
    type_resolver: Optional[TypeResolver] = None,
) -> GraphService:
    """
    Factory function to create a GraphService instance with Neo4j repository.

    This is the recommended way to create a GraphService for production use.
    For testing, inject an InMemoryGraphRepository or mock directly into GraphService.

    Args:
        sketch_id: Investigation sketch ID
        enable_batching: Enable batch operations
        type_resolver: Optional callable to resolve custom types by name

    Returns:
        Configured GraphService instance
    """
    # Import Logger here to avoid circular imports
    from flowsint_core.core.logger import Logger

    # Neo4jGraphRepository uses Neo4jConnection.get_instance() singleton
    repository = Neo4jGraphRepository()

    return GraphService(
        sketch_id=sketch_id,
        repository=repository,
        logger=Logger,
        enable_batching=enable_batching,
        type_resolver=type_resolver,
    )
