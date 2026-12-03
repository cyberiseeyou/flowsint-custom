"""
Graph property serialization utilities.

This module provides utilities for serializing complex Python objects
into Neo4j-compatible primitive types, following the Single Responsibility Principle.
"""

from typing import Any, Callable, Dict, List, Optional, Type

from flowsint_types import FlowsintType
from pydantic import BaseModel, ValidationError, create_model

from flowsint_core.utils import flatten, unflatten

from .types import GraphEdge, GraphNode, NodeMetadata

# Callable that resolves a type name to a FlowsintType subclass (or None).
TypeResolver = Callable[[str], Optional[Type[FlowsintType]]]

#: Generic models built for type names no resolver knows (custom
#: types read without a DB-backed resolver). Cached per name so
#: isinstance checks stay stable within a process.
_GENERIC_MODELS: Dict[str, Type[FlowsintType]] = {}


def _generic_model_for(node_type: str) -> Type[FlowsintType]:
    """Build (or reuse) a generic model for an unresolved type.

    Stored nodes must remain readable even when the reading path
    has no DB-backed type resolver (or the type is another
    user's private type): the generic model preserves every
    property as an extra and round-trips the type name, so
    graph reads degrade to untyped data instead of failing.

    Args:
        node_type: Stored node type name.

    Returns:
        A FlowsintType subclass named after the type.
    """
    import logging
    import re

    name = re.sub(r"[^0-9a-zA-Z_]", "_", str(node_type or "Unknown"))
    if not name or name[0].isdigit():
        name = f"T_{name}"
    model = _GENERIC_MODELS.get(name)
    if model is None:
        logging.getLogger(__name__).warning(
            "Unknown type %r parsed as generic model; "
            "a DB-backed type resolver was not available",
            node_type,
        )
        model = create_model(name, __base__=FlowsintType)
        _GENERIC_MODELS[name] = model
    return model


class GraphSerializer:
    """
    Handles serialization of complex objects to Neo4j-compatible types.

    This class is responsible for converting Pydantic models, nested objects,
    and other complex types into primitive types that can be stored in Neo4j.
    """

    @staticmethod
    def _clean_empty_values(data: Dict[str, Any]) -> dict:
        """Remove empty string values from dict to avoid Pydantic validation errors."""
        cleaned = {}
        for key, value in data.items():
            if value == "" or value is None:
                continue
            if isinstance(value, dict):
                cleaned_nested = GraphSerializer._clean_empty_values(value)
                if cleaned_nested:
                    cleaned[key] = cleaned_nested
            elif isinstance(value, list):
                cleaned_list = [
                    GraphSerializer._clean_empty_values(item)
                    if isinstance(item, dict)
                    else item
                    for item in value
                    if item != "" and item is not None
                ]
                if cleaned_list:
                    cleaned[key] = cleaned_list
            else:
                cleaned[key] = value
        return cleaned

    @staticmethod
    def flatten(dict: Dict[str, Any]):
        return flatten(dict, remove_empty=False)

    @staticmethod
    def parse_flowsint_type(
        entity: Dict,
        nodeType: str,
        type_resolver: Optional[TypeResolver] = None,
    ) -> FlowsintType:
        if not type_resolver:
            from flowsint_core.core.services.type_registry_service import (
                local_type_resolver,
            )

            type_resolver = local_type_resolver
        DetectedType = type_resolver(nodeType)
        if not DetectedType:
            # Never fail a graph read because a stored node's type
            # could not be resolved (custom type read without a
            # DB-backed resolver, or another user's private type):
            # parse generically, preserving all properties. Typed
            # paths (enricher launch) pass a real resolver and are
            # unaffected.
            DetectedType = _generic_model_for(nodeType)
        properties = GraphSerializer._clean_empty_values(entity)
        try:
            return DetectedType(**properties)
        except ValidationError as e:
            # _clean_empty_values strips ""/None, which removes
            # required string fields that were legitimately empty
            # (e.g. a city-level Location with no street/ZIP yet).
            # Dropping those fields cannot fix a missing-required
            # error, and letting it raise breaks every graph read
            # for the sketch. Fill missing required string fields
            # with "" and drop only invalid non-required fields.
            props = dict(properties)
            required = {
                name
                for name, field in DetectedType.model_fields.items()
                if field.is_required()
            }
            for name in required:
                if name not in props:
                    props[name] = ""
            # Nested models (e.g. Individual.birth_place: Location)
            # lose required subfields the same way (zip="" stripped);
            # dropping the whole field would erase a valid place.
            # Repair missing nested values with "" first.
            for err in e.errors():
                loc = err.get("loc") or ()
                if len(loc) >= 2 and err.get("type") == "missing":
                    node = props
                    for part in loc[:-1]:
                        if isinstance(node, dict) and isinstance(
                            node.get(part), dict
                        ):
                            node = node[part]
                        else:
                            node = None
                            break
                    if isinstance(node, dict):
                        node.setdefault(loc[-1], "")
            try:
                return DetectedType(**props)
            except ValidationError as e2:
                invalid_fields = {err["loc"][0] for err in e2.errors()}
                for name in invalid_fields - required:
                    props.pop(name, None)
                try:
                    return DetectedType(**props)
                except ValidationError:
                    # Last resort: coerce invalid required values to str.
                    for name in invalid_fields & required:
                        props[name] = str(props.get(name) or "")
                    return DetectedType(**props)

    @staticmethod
    def graph_node_to_flowsint_type(node: GraphNode) -> FlowsintType:
        return node.nodeProperties

    @staticmethod
    def neo4j_dict_to_graph_node(
        node_dict: Dict[str, Any],
        type_resolver: Optional[TypeResolver] = None,
    ) -> GraphNode:
        """Convert a flattened Neo4j node record to a GraphNode instance.

        Unflattens the data, parses the nodeProperties into the appropriate
        FlowsintType subclass, and constructs a complete GraphNode.
        """
        data = node_dict.get("data")
        node_id = str(node_dict.get("id"))
        if not data:
            raise Exception("Could not find node data to extract.")
        # unflatten object from neo4j
        node_dict = unflatten(data)
        node_type = node_dict.get(
            "nodeType", node_dict.get("type", "")
        )  # legacy support type
        nodeLabel = str(node_dict.get("nodeLabel", node_dict.get("label", "")))
        node_properties = node_dict.get("nodeProperties", {})
        node_metadata = node_dict.get("nodeMetadata", {})

        node_properties.pop(
            "nodeLabel", None
        )  # remove nodeLabel from original pydantic
        # nodeImage belongs to the GraphNode display fields, not the
        # entity; tolerate a nested copy from older writes.
        nested_image = node_properties.pop("nodeImage", None)

        entity = GraphSerializer.parse_flowsint_type(
            node_properties, node_type, type_resolver=type_resolver
        )
        return GraphNode(
            id=node_id,
            uuid=node_dict.get("uuid"),
            nodeLabel=nodeLabel,
            nodeType=node_type,
            nodeColor=node_dict.get("nodeColor"),
            nodeSize=node_dict.get("nodeSize"),
            nodeImage=node_dict.get("nodeImage") or nested_image,
            nodeIcon=node_dict.get("nodeIcon"),
            nodeFlag=node_dict.get("nodeFlag"),
            nodeShape=node_dict.get("nodeShape"),
            x=node_dict.get("x"),
            y=node_dict.get("y"),
            nodeProperties=entity,
            nodeMetadata=node_metadata,
        )

    @staticmethod
    def flowsint_type_to_neo4j_dict(entity: FlowsintType) -> Dict[str, Any]:
        node_type = entity.__class__.__name__.lower()
        node_label = entity.nodeLabel
        node_shape = (
            "square" if node_type in ["document", "image", "bankaccount"] else "circle"
        )
        # An entity may carry a display image as an extra attribute
        # (e.g. Image nodes and Individuals with a collected photo);
        # lift it to the top-level GraphNode.nodeImage the UI reads.
        node_image = getattr(entity, "nodeImage", None)
        graph_node = GraphNode(
            id="",
            nodeColor=None,
            nodeIcon=None,
            nodeImage=str(node_image) if node_image else None,
            nodeFlag=None,
            nodeShape=node_shape,
            nodeLabel=node_label or "",
            nodeType=node_type,
            nodeProperties=entity,
            nodeMetadata=NodeMetadata(),
        )
        return GraphSerializer.graph_node_to_neo4j_dict(graph_node)

    @staticmethod
    def graph_node_to_neo4j_dict(node: GraphNode) -> Dict[str, Any]:
        """Convert a GraphNode to a flattened Neo4j-compatible dict.

        Serializes the model to JSON-compatible types and flattens nested
        structures into dot-notation keys for Neo4j property storage.
        """
        neo4j_dict = node.model_dump(mode="json", serialize_as_any=True)
        neo4j_dict_flatten = flatten(neo4j_dict, remove_empty=False)
        neo4j_dict_flatten.pop(
            "nodeProperties.nodeLabel", None
        )  # remove nodeLabel from original pydantic
        # nodeImage is a top-level GraphNode display field; an entity
        # extra of the same name must not persist inside
        # nodeProperties. Lift it when the top level is unset.
        nested_image = neo4j_dict_flatten.pop("nodeProperties.nodeImage", None)
        if not neo4j_dict_flatten.get("nodeImage") and nested_image:
            neo4j_dict_flatten["nodeImage"] = nested_image
        # Never write a null uuid into Neo4j: SET with a null value deletes
        # the property, and the repository heals a missing uuid with
        # coalesce(n.uuid, randomUUID()) on write.
        if neo4j_dict_flatten.get("uuid") is None:
            neo4j_dict_flatten.pop("uuid", None)
        return neo4j_dict_flatten

    # Edge keys that are storage/matching internals, never surfaced as
    # relationship properties.
    _EDGE_INTERNAL_KEYS = {
        "uuid", "sketch_id", "deleted_at",
        "from_type", "from_label", "to_type", "to_label", "rel_label",
    }

    @staticmethod
    def neo4j_dict_to_graph_edge(edge_dict: Dict[str, Any]) -> GraphEdge:
        """Convert a Neo4j relationship record to a GraphEdge instance."""
        edge_data = edge_dict.get("data") or {}
        properties = {
            k: v
            for k, v in edge_data.items()
            if k not in GraphSerializer._EDGE_INTERNAL_KEYS
        }
        return GraphEdge(
            id=str(edge_dict.get("id")),
            uuid=edge_data.get("uuid"),
            source=str(edge_dict.get("source")),
            target=str(edge_dict.get("target")),
            label=str(edge_dict.get("type")),
            properties=properties,
        )

    @staticmethod
    def graph_edge_to_neo4j_dict(
        from_obj: BaseModel,
        to_obj: BaseModel,
        label: str,
        properties: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build a Neo4j relationship dict for matching nodes by type and label.

        Creates a relationship descriptor that identifies source and target nodes
        by their nodeType and nodeLabel, allowing relationship creation without IDs.

        ``properties`` (e.g. provenance: collected_at, source,
        information_classification) are flattened into the dict; the
        repository writes the whole dict with ``SET r += $props``, so
        only primitive values are kept.
        """
        from_type = (
            from_obj.__class__.__name__.lower()
            if isinstance(from_obj, FlowsintType)
            else from_obj.nodeType
        )
        to_type = (
            to_obj.__class__.__name__.lower()
            if isinstance(to_obj, FlowsintType)
            else to_obj.nodeType
        )
        edge = {
            "from_type": from_type,
            "from_label": from_obj.nodeLabel,
            "to_type": to_type,
            "to_label": to_obj.nodeLabel,
            "rel_label": label,
        }
        if properties:
            for key, value in properties.items():
                if value is None or key in edge:
                    continue
                if isinstance(value, (str, int, float, bool)):
                    edge[key] = value
                elif isinstance(value, (list, tuple)) and all(
                    isinstance(v, (str, int, float, bool)) for v in value
                ):
                    edge[key] = list(value)
        return edge

    @staticmethod
    def deserialize_nodes(
        node_dicts: List[Dict[str, Any]],
        type_resolver: Optional[TypeResolver] = None,
    ) -> List[GraphNode]:
        """Convert a list of Neo4j node records to GraphNode instances."""
        return [
            GraphSerializer.neo4j_dict_to_graph_node(
                node_dict, type_resolver=type_resolver
            )
            for node_dict in node_dicts
        ]

    @staticmethod
    def serialize_nodes(nodes: List[GraphNode]) -> List[Dict[str, Any]]:
        """Convert a list of Neo4j node records to GraphNode instances."""
        return [GraphSerializer.graph_node_to_neo4j_dict(node) for node in nodes]

    @staticmethod
    def serialize_flowsint_types(nodes: List[FlowsintType]) -> List[Dict[str, Any]]:
        """Convert a list of Neo4j node records to GraphNode instances."""
        return [GraphSerializer.flowsint_type_to_neo4j_dict(node) for node in nodes]

    @staticmethod
    def deserialize_edges(edge_dicts: List[Dict[str, Any]]) -> List[GraphEdge]:
        """Convert a list of Neo4j relationship records to GraphEdge instances."""
        return [
            GraphSerializer.neo4j_dict_to_graph_edge(edge_dict)
            for edge_dict in edge_dicts
        ]
