"""Pure enrichment-gate logic shared by every launch path.

This module is deliberately import-free (standard library only) so
the chat tools — which are also loaded standalone in tests — can
use the exact same verdict implementation as the API services.
The database-backed service lives in ``enrichment_authorization``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Roles authorized for enrichment (relatives unrestricted).
AUTHORIZED_ROLES = ("primary_subject", "family_member")

#: Gate verdict codes (stable; surfaced in API error details).
CODE_AUTHORIZED = "authorized"
CODE_RESTRICTED_INDIVIDUAL = "restricted_individual"
CODE_IDENTIFIER_DISABLED = "identifier_enrichment_disabled"
CODE_IDENTIFIER_RESTRICTED_OWNER = "identifier_restricted_owner"


@dataclass(frozen=True)
class NodeView:
    """Normalized view of one graph node for gate evaluation.

    Attributes:
        node_id: Neo4j element id (graph ``id``).
        node_type: Canonical lowercase node type.
        label: Display label.
        props: Node properties as a plain dict.
        effective_type: Canonical type after custom-type
            inheritance (a ``PersonOfInterest`` node extending
            ``Individual`` has effective type ``individual``).
            Empty means "same as node_type"; the
            ``custom_base_type`` prop stamp is the fallback.
    """

    node_id: str
    node_type: str
    label: str
    props: Dict[str, Any] = field(default_factory=dict)
    effective_type: str = ""


def effective_type_of(view: NodeView) -> str:
    """Resolve a view's effective (post-inheritance) type.

    Args:
        view: Normalized node view.

    Returns:
        Lowercase effective type name.
    """
    if view.effective_type:
        return canonical_type(view.effective_type)
    stamped = canonical_type(view.props.get("custom_base_type"))
    if stamped:
        return stamped
    return view.node_type


def is_person_view(view: NodeView) -> bool:
    """True when a view is a person (Individual or derived).

    Args:
        view: Normalized node view.

    Returns:
        True for Individuals and Individual-derived custom types.
    """
    return effective_type_of(view) == "individual"


@dataclass(frozen=True)
class GateVerdict:
    """Authorization verdict for one enrichment target.

    Attributes:
        node_id: Neo4j element id of the target.
        label: Display label of the target.
        allowed: True when enrichment may proceed.
        code: One of the ``CODE_*`` constants.
        reason: Investigator-readable explanation (empty when
            allowed).
    """

    node_id: str
    label: str
    allowed: bool
    code: str
    reason: str = ""


def canonical_type(node_type: Optional[str]) -> str:
    """Return the canonical lowercase form of a node type.

    Args:
        node_type: Raw node type string (any case), or None.

    Returns:
        Lowercased, stripped type name ("" when absent).
    """
    return str(node_type or "").strip().lower()


def enrichment_allowed_strict(value: Any) -> bool:
    """True when an ``enrichment_allowed`` prop value means allowed.

    Boolean true, the string "true", or 1 count as allowed;
    everything else (including a missing value) does not. This is
    the strict reading used for Individuals.

    Args:
        value: Raw ``enrichment_allowed`` property value.

    Returns:
        True only for explicit true values.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value == 1


def enrichment_explicitly_disallowed(value: Any) -> bool:
    """True when ``enrichment_allowed`` is explicitly false.

    Args:
        value: Raw ``enrichment_allowed`` property value.

    Returns:
        True for boolean False or the string "false".
    """
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() == "false"


def _props_of_graph_node(node: Any) -> Dict[str, Any]:
    """Return a GraphNode's properties as a plain dict.

    Mirrors ``graph.types.node_props_dict`` without importing it,
    keeping this module import-free.

    Args:
        node: Graph node object from the graph service.

    Returns:
        Properties dict ({} when absent).
    """
    props = getattr(node, "nodeProperties", None)
    if props is None:
        return {}
    if isinstance(props, dict):
        return dict(props)
    if hasattr(props, "model_dump"):
        return props.model_dump(mode="json", serialize_as_any=True)
    return dict(vars(props))


def view_from_graph_node(node: Any, effective_type: str = "") -> NodeView:
    """Build a NodeView from a GraphNode.

    Args:
        node: Graph node object from the graph service.
        effective_type: Post-inheritance type override (from the
            type registry); the node's ``custom_base_type`` stamp
            is used when empty.

    Returns:
        Normalized view with properties as a plain dict.
    """
    props = _props_of_graph_node(node)
    label = str(props.get("full_name") or node.nodeLabel or node.id or "?")
    return NodeView(
        node_id=str(node.id or ""),
        node_type=canonical_type(node.nodeType),
        label=label,
        props=props,
        effective_type=canonical_type(effective_type)
        or canonical_type(props.get("custom_base_type")),
    )


def view_from_raw_dict(node: Dict[str, Any]) -> NodeView:
    """Build a NodeView from a raw graph-payload node dict.

    Args:
        node: Node dict from the sketch graph payload (``nds``).

    Returns:
        Normalized view; properties come from ``nodeProperties``.
    """
    props = node.get("nodeProperties")
    props = props if isinstance(props, dict) else {}
    label = str(props.get("full_name") or node.get("nodeLabel") or node.get("id") or "?")
    return NodeView(
        node_id=str(node.get("id") or ""),
        node_type=canonical_type(node.get("nodeType")),
        label=label,
        props=props,
        effective_type=canonical_type(props.get("custom_base_type")),
    )


def views_from_graph(
    graph: Any,
    effective_types: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, NodeView], List[Tuple[str, str]]]:
    """Normalize a GraphData into views plus edge endpoint pairs.

    Args:
        graph: Graph nodes and edges from the graph service.
        effective_types: Optional ``{node_type_lower:
            effective_lower}`` inheritance map from the type
            registry; node prop stamps are the fallback.

    Returns:
        Tuple of (views keyed by element id, (source, target)
        edge pairs).
    """
    effective_types = effective_types or {}
    views = {}
    for node in graph.nodes:
        override = effective_types.get(canonical_type(node.nodeType), "")
        view = view_from_graph_node(node, effective_type=override)
        views[view.node_id] = view
    edges = [(str(e.source), str(e.target)) for e in graph.edges]
    return views, edges


def individual_neighbors(
    node_id: str,
    views_by_id: Dict[str, NodeView],
    edges: Sequence[Tuple[str, str]],
) -> List[Tuple[str, bool]]:
    """Return (label, authorized) for each Individual adjacent to a node.

    Args:
        node_id: Element id of the node whose owners are wanted.
        views_by_id: All node views keyed by element id.
        edges: Edge endpoint pairs (source, target).

    Returns:
        One entry per adjacent Individual, deduplicated.
    """
    neighbors: List[Tuple[str, bool]] = []
    seen: set = set()
    for source, target in edges:
        other_id: Optional[str] = None
        if source == node_id:
            other_id = target
        elif target == node_id:
            other_id = source
        if not other_id or other_id in seen:
            continue
        seen.add(other_id)
        other = views_by_id.get(other_id)
        if other is None or not is_person_view(other):
            continue
        role = str(other.props.get("investigation_role") or "").strip().lower()
        authorized = (
            role in AUTHORIZED_ROLES
            and enrichment_allowed_strict(other.props.get("enrichment_allowed"))
        )
        neighbors.append((other.label, authorized))
    return neighbors


def gate_verdict(
    view: NodeView,
    views_by_id: Dict[str, NodeView],
    edges: Sequence[Tuple[str, str]],
) -> GateVerdict:
    """Evaluate the enrichment gate for one target node.

    Args:
        view: Normalized target node.
        views_by_id: All node views keyed by element id.
        edges: Edge endpoint pairs (source, target).

    Returns:
        The verdict; ``allowed`` True means enrichment may proceed.
    """
    if is_person_view(view):
        role = str(view.props.get("investigation_role") or "").strip().lower()
        if enrichment_allowed_strict(
            view.props.get("enrichment_allowed")
        ) and role in AUTHORIZED_ROLES:
            return GateVerdict(view.node_id, view.label, True, CODE_AUTHORIZED)
        return GateVerdict(
            view.node_id,
            view.label,
            False,
            CODE_RESTRICTED_INDIVIDUAL,
            (
                f"enrichment is blocked for '{view.label}': "
                f"investigation_role is '{role or 'unspecified'}' and "
                f"enrichment_allowed is "
                f"{view.props.get('enrichment_allowed')!r}. Only "
                "primary_subject and family_member with "
                "enrichment_allowed=true can be enriched."
            ),
        )
    if enrichment_explicitly_disallowed(view.props.get("enrichment_allowed")):
        return GateVerdict(
            view.node_id,
            view.label,
            False,
            CODE_IDENTIFIER_DISABLED,
            (
                f"enrichment is blocked for '{view.label}': "
                "enrichment_allowed is explicitly false on this node."
            ),
        )
    owners = individual_neighbors(view.node_id, views_by_id, edges)
    if owners and not any(authorized for _name, authorized in owners):
        names = ", ".join(name for name, _authorized in owners)
        return GateVerdict(
            view.node_id,
            view.label,
            False,
            CODE_IDENTIFIER_RESTRICTED_OWNER,
            (
                f"enrichment is blocked for '{view.label}': it belongs "
                f"to restricted person(s) ({names}) who are not "
                "authorized for enrichment."
            ),
        )
    return GateVerdict(view.node_id, view.label, True, CODE_AUTHORIZED)


def evaluate_targets(
    target_ids: Iterable[str],
    views_by_id: Dict[str, NodeView],
    edges: Sequence[Tuple[str, str]],
) -> List[GateVerdict]:
    """Evaluate the gate for each requested target id.

    Args:
        target_ids: Element ids of the requested targets.
        views_by_id: All node views keyed by element id.
        edges: Edge endpoint pairs (source, target).

    Returns:
        One verdict per target id found in ``views_by_id``;
        unknown ids are skipped (callers validate existence).
    """
    verdicts: List[GateVerdict] = []
    for target_id in target_ids:
        view = views_by_id.get(str(target_id))
        if view is not None:
            verdicts.append(gate_verdict(view, views_by_id, edges))
    return verdicts


def investigator_reason(verdict: GateVerdict) -> str:
    """Render a blocked verdict for the investigator-facing API.

    Appends promotion guidance pointing at the UI surfaces (the
    Review tab / node details), as opposed to the chat tools'
    guidance, which points at the ``set_investigation_role`` tool.

    Args:
        verdict: A blocked verdict.

    Returns:
        The core reason plus UI promotion guidance when applicable.
    """
    if verdict.code == CODE_RESTRICTED_INDIVIDUAL:
        return (
            verdict.reason
            + " Promote this person (Review tab or node details) "
            "if they are an investigation subject or family of "
            "one, then retry."
        )
    if verdict.code == CODE_IDENTIFIER_RESTRICTED_OWNER:
        return (
            verdict.reason
            + " Promote the owner if they are an investigation "
            "subject or family of one, then retry."
        )
    return verdict.reason


def blocked_summary(verdicts: Sequence[GateVerdict]) -> str:
    """Render blocked verdicts as one readable error detail.

    Args:
        verdicts: Verdicts including at least one blocked target.

    Returns:
        Semicolon-joined investigator reasons for blocked targets.
    """
    return "; ".join(investigator_reason(v) for v in verdicts if not v.allowed)


