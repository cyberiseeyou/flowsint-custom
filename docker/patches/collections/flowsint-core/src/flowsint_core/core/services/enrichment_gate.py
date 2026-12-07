"""Pure enrichment-gate logic shared by every launch path.

This module is deliberately import-free (standard library only) so
the chat tools — which are also loaded standalone in tests — can
use the exact same verdict implementation as the API services.
The database-backed service lives in ``enrichment_authorization``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Roles authorized for enrichment (relatives unrestricted).
AUTHORIZED_ROLES = ("primary_subject", "family_member")

#: Gate verdict codes (stable; surfaced in API error details).
CODE_AUTHORIZED = "authorized"
CODE_RESTRICTED_INDIVIDUAL = "restricted_individual"
CODE_IDENTIFIER_DISABLED = "identifier_enrichment_disabled"
CODE_IDENTIFIER_RESTRICTED_OWNER = "identifier_restricted_owner"
#: Track K3: the blocked person is a surname-variant duplicate of
#: an authorized subject. Guidance directs merge/add-variant,
#: never promotion.
CODE_VARIANT_DUPLICATE = "variant_duplicate"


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
    # Track K3: variant_suspect_of stamps carry the subject
    # UUID, which lives on the node, not always in properties;
    # surface it so stamp matching works on every view path.
    node_uuid = getattr(node, "uuid", None) or props.get("uuid")
    if node_uuid and not props.get("uuid"):
        props = {**props, "uuid": str(node_uuid)}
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
    props = dict(props) if isinstance(props, dict) else {}
    # Track K3: see view_from_graph_node — stamps reference the
    # subject UUID, carried on the node dict.
    if node.get("uuid") and not props.get("uuid"):
        props["uuid"] = str(node["uuid"])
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


# --- Track K3: variant-duplicate detection (local, import-free) ------
#
# A restricted person whose surname is tied to an authorized
# subject by stored variant evidence (name_variants record,
# alternate surnames, seed anchors, maiden/married linkage, an
# exact variant full_name, or a variant_suspect_of stamp) is a
# name variant of that subject modeled as a separate node.
# Blocking it with promotion guidance was the 2026-12-07 defect:
# the fix is merge / add-variant, never promotion. Distinct-
# person evidence (middle-initial or birth conflict) defeats the
# match, mirroring services/variant_duplicate.py.

_GATE_NICKNAMES = {
    "jim": "james", "jimmy": "james", "bob": "robert",
    "rob": "robert", "bill": "william", "will": "william",
    "tom": "thomas", "rick": "richard", "dick": "richard",
    "mike": "michael", "dave": "david", "joe": "joseph",
    "dan": "daniel", "chris": "christopher", "matt": "matthew",
    "mat": "mathew", "nick": "nicholas", "sam": "samuel",
    "ben": "benjamin", "alex": "alexander", "andy": "andrew",
    "ken": "kenneth", "kenny": "kenneth", "ed": "edward",
    "ted": "edward", "fred": "frederick", "greg": "gregory",
    "jeff": "jeffrey", "tim": "timothy", "jon": "jonathan",
    "jack": "john", "charlie": "charles", "chuck": "charles",
    "liz": "elizabeth", "beth": "elizabeth", "kate": "katherine",
    "katie": "katherine", "sue": "susan", "peggy": "margaret",
    "jen": "jennifer", "jenny": "jennifer", "jess": "jessica",
    "becky": "rebecca", "deb": "deborah", "kim": "kimberly",
    "cindy": "cynthia", "sandy": "sandra", "pam": "pamela",
    "barb": "barbara", "mandy": "amanda", "missy": "melissa",
    "angie": "angela", "racheal": "rachel", "shelly": "michelle",
    "tiff": "tiffany",
}


def _gate_surname_key(value: Any) -> str:
    """Last alphabetic token of a name, lowercased."""
    tokens = re.findall(r"[a-z]+", str(value or "").lower())
    return tokens[-1] if tokens else ""


def _gate_name_parts(props: Dict[str, Any]) -> Tuple[str, str, str]:
    """(first, middle_initial, surname_key) from person props."""
    first = str(props.get("first_name") or "").strip()
    full = str(props.get("full_name") or "").strip()
    tokens = re.findall(r"[A-Za-z][A-Za-z'\-]*", full)
    if not first and tokens:
        first = tokens[0]
    middle = str(props.get("middle_initial") or "").strip()
    if not middle:
        middle_name = str(props.get("middle_name") or "").strip()
        if middle_name:
            middle = middle_name[0]
    if not middle and len(tokens) >= 3:
        middle = tokens[1][0] if tokens[1] else ""
    surname = _gate_surname_key(props.get("last_name")) or _gate_surname_key(full)
    return first, middle.upper()[:1], surname


def _gate_first_agree(first_a: str, first_b: str) -> bool:
    """Nickname-aware first-name agreement (initials never agree)."""
    a = re.sub(r"[^a-z]", "", str(first_a or "").lower())
    b = re.sub(r"[^a-z]", "", str(first_b or "").lower())
    if not a or not b or len(a) == 1 or len(b) == 1:
        return False
    return _GATE_NICKNAMES.get(a, a) == _GATE_NICKNAMES.get(b, b)


def _gate_birth_key(props: Dict[str, Any]) -> str:
    """Birth month/year key ("YYYY-MM" or "YYYY"), or ""."""
    for key in ("birth_date", "birth_year", "dob", "date_of_birth"):
        text = str(props.get(key) or "").strip()
        match = re.match(r"^(\d{4})(?:-(\d{2}))?", text)
        if match:
            return f"{match.group(1)}-{match.group(2)}" if match.group(2) else match.group(1)
        match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text)
        if match:
            return f"{match.group(3)}-{int(match.group(1)):02d}"
    return ""


def _gate_birth_conflict(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """True when both birth keys are known and disagree."""
    key_a, key_b = _gate_birth_key(a), _gate_birth_key(b)
    if not key_a or not key_b:
        return False
    if key_a[:4] != key_b[:4]:
        return True
    return len(key_a) == 7 and len(key_b) == 7 and key_a != key_b


def _gate_as_list(value: Any) -> List[Any]:
    """Coerce a prop value (list, JSON string, scalar) to a list."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value] if value else []
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _gate_variant_surnames(props: Dict[str, Any]) -> Dict[str, str]:
    """{surname_key: display} alternate-surname evidence on a node."""
    _first, _mid, primary = _gate_name_parts(props)
    out: Dict[str, str] = {}

    def _add(value: Any) -> None:
        key = _gate_surname_key(value)
        if key and key != primary and key not in out:
            tokens = re.findall(r"[A-Za-z][A-Za-z'\-]*", str(value or ""))
            out[key] = tokens[-1].title() if tokens else key.title()

    def _absorb(raw: Any) -> None:
        for item in _gate_as_list(raw):
            if isinstance(item, dict):
                _add(item.get("surname") or item.get("last_name") or item.get("full_name"))
            else:
                _add(item)

    _absorb(props.get("name_variants"))
    _absorb(props.get("alternate_surnames"))
    anchors = props.get("seed_anchors")
    if isinstance(anchors, str):
        try:
            anchors = json.loads(anchors)
        except ValueError:
            anchors = None
    if isinstance(anchors, dict):
        _absorb(anchors.get("name_variants"))
        _absorb(anchors.get("alternate_surnames"))
    for key in ("maiden_name", "maiden_surname", "birth_surname", "nee",
                "married_name", "married_surname", "current_surname"):
        if props.get(key):
            _add(props.get(key))
    return out


def _gate_variant_full_names(props: Dict[str, Any]) -> List[str]:
    """Variant full_name strings stored on a node."""
    names: List[str] = []
    for item in _gate_as_list(props.get("name_variants")):
        if isinstance(item, dict) and str(item.get("full_name") or "").strip():
            names.append(str(item["full_name"]).strip())
    return names


def _variant_duplicate_subject(
    view: NodeView, views_by_id: Dict[str, NodeView]
) -> Optional[Tuple[str, str, str]]:
    """Authorized subject this restricted person duplicates, or None.

    Returns:
        (subject label, matched surname display, evidence kind)
        for the best hard-evidence match, else None.
    """
    cand_first, cand_mid, cand_surname = _gate_name_parts(view.props)
    if not cand_first or not cand_surname:
        return None
    cand_maiden = ""
    for key in ("maiden_name", "maiden_surname", "birth_surname", "nee"):
        if view.props.get(key):
            cand_maiden = _gate_surname_key(view.props.get(key))
            break
    suspect_of = str(view.props.get("variant_suspect_of") or "").strip()
    best: Optional[Tuple[str, str, str]] = None
    best_rank = 2
    for other in views_by_id.values():
        if other.node_id == view.node_id or not is_person_view(other):
            continue
        role = str(other.props.get("investigation_role") or "").strip().lower()
        if role not in AUTHORIZED_ROLES or not enrichment_allowed_strict(
            other.props.get("enrichment_allowed")
        ):
            continue
        subj_first, subj_mid, subj_surname = _gate_name_parts(other.props)
        if not subj_surname or cand_surname == subj_surname:
            continue
        if not _gate_first_agree(cand_first, subj_first):
            continue
        if cand_mid and subj_mid and cand_mid != subj_mid:
            continue  # distinct-person evidence
        if _gate_birth_conflict(view.props, other.props):
            continue  # distinct-person evidence
        matched: Optional[Tuple[str, str]] = None
        variants = _gate_variant_surnames(other.props)
        if cand_surname in variants:
            matched = (variants[cand_surname], "surname variant")
        elif cand_maiden and cand_maiden == subj_surname:
            tokens = re.findall(
                r"[A-Za-z][A-Za-z'\-]*", str(view.props.get("last_name") or view.label)
            )
            matched = (
                tokens[-1].title() if tokens else cand_surname.title(),
                "maiden/married surname pair",
            )
        else:
            cand_full = " ".join(
                p for p in (
                    _GATE_NICKNAMES.get(
                        re.sub(r"[^a-z]", "", cand_first.lower()),
                        re.sub(r"[^a-z]", "", cand_first.lower()),
                    ),
                    cand_mid.lower(),
                    cand_surname,
                ) if p
            )
            for variant_name in _gate_variant_full_names(other.props):
                v_first, v_mid, v_surname = _gate_name_parts(
                    {"full_name": variant_name}
                )
                v_full = " ".join(
                    p for p in (
                        _GATE_NICKNAMES.get(
                            re.sub(r"[^a-z]", "", v_first.lower()),
                            re.sub(r"[^a-z]", "", v_first.lower()),
                        ),
                        v_mid.lower(),
                        v_surname,
                    ) if p
                )
                if cand_full and cand_full == v_full:
                    matched = (v_surname.title(), "variant full name")
                    break
        if matched is None and suspect_of and suspect_of in (
            other.node_id, str(other.props.get("uuid") or "")
        ):
            tokens = re.findall(
                r"[A-Za-z][A-Za-z'\-]*", str(view.props.get("last_name") or view.label)
            )
            matched = (
                tokens[-1].title() if tokens else cand_surname.title(),
                "variant-suspect flag",
            )
        if matched is None:
            continue
        rank = 0 if role == "primary_subject" else 1
        if rank < best_rank:
            best = (other.label, matched[0], matched[1])
            best_rank = rank
    return best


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
        # Track K3: a surname-variant duplicate of an authorized
        # subject gets merge/add-variant guidance, never the
        # promotion guidance below.
        duplicate = _variant_duplicate_subject(view, views_by_id)
        if duplicate is not None:
            subject_label, surname, kind = duplicate
            return GateVerdict(
                view.node_id,
                view.label,
                False,
                CODE_VARIANT_DUPLICATE,
                (
                    f"enrichment is blocked for '{view.label}': this "
                    f"person matches authorized subject "
                    f"'{subject_label}' via alternate surname "
                    f"'{surname}' ({kind} evidence) — a name variant "
                    "of the same person, not a separate subject. Do "
                    "not promote this node. Merge it into "
                    f"'{subject_label}', or add '{surname}' as a name "
                    f"variant on '{subject_label}' (add_name_variant) "
                    f"and enrich '{subject_label}' under that surname."
                ),
            )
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
    if verdict.code == CODE_VARIANT_DUPLICATE:
        return (
            verdict.reason
            + " Use the Review tab merge candidates to merge this "
            "node into the subject, or add the surname as a name "
            "variant on the subject (node details), then retry on "
            "the subject."
        )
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


