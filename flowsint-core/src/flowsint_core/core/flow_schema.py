"""Flow-schema normalization: stable step IDs + condition checks.

Every executable step in a saved flow (enricher and condition
nodes) carries a persistent ``data.step_id`` UUID. The editor
assigns it at node creation; this module backfills it for
flows saved before step IDs existed and repairs duplicates
(copy-pasted nodes) so execution records can reference steps
by an identity that survives renames, reordering, and
re-layout. Renaming a step changes only its display label —
never its ``step_id``.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Tuple

from .flow_conditions import validate_conditions

_STEP_NODE_TYPES = ("enricher", "condition")


def _node_data(node: Any) -> Dict[str, Any]:
    """A schema node's data dict ({} when malformed)."""
    if isinstance(node, dict) and isinstance(node.get("data"), dict):
        return node["data"]
    return {}


def is_step_node(node: Any) -> bool:
    """True for editor nodes that execute as flow steps."""
    return _node_data(node).get("type") in _STEP_NODE_TYPES


def ensure_step_ids(
    flow_schema: Any,
) -> Tuple[Dict[str, Any], bool]:
    """Assign stable step IDs to every step node lacking one.

    Args:
        flow_schema: The saved ``{"nodes": [...], "edges": [...]}``
            schema (anything else is returned untouched).

    Returns:
        ``(schema, changed)`` — the schema (mutated in place
        when it is a dict) and whether any ID was assigned or
        repaired. Duplicate IDs keep the first occurrence and
        reassign the rest, so history references stay unique.
    """
    if not isinstance(flow_schema, dict):
        return {}, False
    nodes = flow_schema.get("nodes")
    if not isinstance(nodes, list):
        return flow_schema, False
    seen: set = set()
    changed = False
    for node in nodes:
        if not is_step_node(node):
            continue
        data = _node_data(node)
        step_id = data.get("step_id")
        if not isinstance(step_id, str) or not step_id.strip():
            step_id = str(uuid.uuid4())
            data["step_id"] = step_id
            changed = True
        elif step_id in seen:
            step_id = str(uuid.uuid4())
            data["step_id"] = step_id
            changed = True
        seen.add(step_id)
    return flow_schema, changed


def validate_flow_conditions(flow_schema: Any) -> List[str]:
    """Validate every step's conditions in a flow schema.

    Args:
        flow_schema: The saved flow schema.

    Returns:
        Problems prefixed with the offending step's label/name
        (empty when the schema is valid or has no conditions).
    """
    if not isinstance(flow_schema, dict):
        return []
    problems: List[str] = []
    for node in flow_schema.get("nodes") or []:
        if not is_step_node(node):
            continue
        data = _node_data(node)
        label = (
            data.get("label")
            or data.get("class_name")
            or data.get("name")
            or node.get("id")
            or "step"
        )
        for problem in validate_conditions(data.get("conditions")):
            problems.append(f"{label}: {problem}")
    return problems
