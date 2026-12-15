"""Deterministic graph layouts extracted from chat_tools.

Display palettes, node-shape helpers, and layout algorithms
(clusters, family_tree, radial, timeline, grid). chat_tools
re-exports every name here, so existing imports keep working.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict, deque
from typing import Any, Dict, List, Optional, Tuple


# -- display palettes (mirror flowsint-app node-display-settings) ----------

# Fixed cluster/row order for layouts; other types follow alphabetically.
_TYPE_ORDER = [
    "Individual", "Phone", "Email", "Username", "Location",
    "Document", "CourtCase", "SocialAccount",
]

# Colors mirror the frontend DEFAULT_COLORS (flowsint-app/src/stores/
# node-display-settings.ts), keyed by graph nodeType. CourtCase has no
# frontend entry; it gets a distinct steel indigo.
TYPE_COLORS: Dict[str, str] = {
    "Individual": "#4C8EDA",
    "Phone": "#4CB5AE",
    "Email": "#8E7CC3",
    "Username": "#8B83C1",
    "Location": "#E57373",
    "Document": "#8F9CA3",
    "CourtCase": "#5F6CAF",
    "SocialAccount": "#A76DAA",
    "Website": "#D279A6",
    "Organization": "#BCA18A",
    "Domain": "#66A892",
    "Ip": "#5AA1C8",
    "File": "#8F9CA3",
}
_DEFAULT_TYPE_COLOR = "#9B6F9B"

# Icons mirror the frontend TYPE_TO_ICON (Lucide icon names; the
# frontend validates nodeIcon against the Lucide set, so any valid
# Lucide name renders). CourtCase -> Scale.
TYPE_ICONS: Dict[str, str] = {
    "Individual": "User",
    "Phone": "Phone",
    "Email": "Mail",
    "Username": "UserPlus",
    "Location": "MapPin",
    "Document": "FileText",
    "CourtCase": "Scale",
    "SocialAccount": "Share2",
    "Website": "Globe",
    "Organization": "Building2",
    "Domain": "Globe",
    "Ip": "Network",
    "File": "File",
}
_DEFAULT_TYPE_ICON = "FileQuestion"

# by_role styling: authorized subjects stand out, restricted people recede.
ROLE_COLORS: Dict[str, str] = {
    "primary_subject": "#E03131",
    "family_member": "#74C0FC",
    "related_person": "#ADB5BD",
    "associate": "#ADB5BD",
    "witness": "#ADB5BD",
    "organization_contact": "#ADB5BD",
    "candidate_subject": "#CED4DA",
    "secondary_subject": "#ADB5BD",
}
_UNSPECIFIED_ROLE_COLOR = "#CED4DA"

_AUTHORIZED_ROLES = ("primary_subject", "family_member")


def _canonical_type(node_type: Optional[str]) -> str:
    """Lowercase graph node type.

    Graph reads return lowercase nodeType values ("individual",
    "phone", ...), while the palettes above use PascalCase display
    names. All type comparisons and palette lookups must go through
    this canonical form.
    """
    return str(node_type or "").strip().lower()


def _is_individual(node: Dict[str, Any]) -> bool:
    """True when a graph node dict is an Individual."""
    return _canonical_type(node.get("nodeType")) == "individual"


_TYPE_ORDER_LC = [t.lower() for t in _TYPE_ORDER]
_TYPE_COLORS_LC = {k.lower(): v for k, v in TYPE_COLORS.items()}
_TYPE_ICONS_LC = {k.lower(): v for k, v in TYPE_ICONS.items()}



def _props_of(node: Dict[str, Any]) -> Dict[str, Any]:
    """Return a graph node's properties as a plain dict.

    Args:
        node: A node dict from the sketch graph payload (``nds``).

    Returns:
        The ``nodeProperties`` dict, or ``{}`` when absent/not a dict.
    """
    props = node.get("nodeProperties")
    return props if isinstance(props, dict) else {}


def _node_label(node: Dict[str, Any]) -> str:
    """Return a node's display label, falling back to its id."""
    props = _props_of(node)
    return str(
        props.get("full_name") or node.get("nodeLabel") or node.get("id") or "?"
    )


def _type_rank(node_type: Optional[str]) -> Tuple[int, str]:
    """Sort key placing known types first in fixed order, others after."""
    name = _canonical_type(node_type)
    if name in _TYPE_ORDER_LC:
        return (_TYPE_ORDER_LC.index(name), "")
    return (len(_TYPE_ORDER_LC), name)


def _node_sort_key(node: Dict[str, Any]) -> Tuple[int, str, str, str]:
    """Deterministic node ordering: type rank, label, id."""
    rank, other = _type_rank(node.get("nodeType"))
    return (rank, other, _node_label(node).lower(), str(node.get("id") or ""))


def _enrichment_allowed(value: Any) -> bool:
    """True when an enrichment_allowed prop value means allowed.

    Mirrors the enricher gate semantics: boolean true, the string
    "true", or 1 all count as allowed.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value == 1


def _partial_count(props: Dict[str, Any]) -> int:
    """Count uncompleted partial (masked) identifiers on a node.

    Partials live in the ``partial_phones`` / ``partial_emails``
    props as JSON strings (or already-parsed lists). Completed
    partials are not counted: reconciliation moves them out of
    these props into ``completed_partials``.
    """
    total = 0
    for key in ("partial_phones", "partial_emails"):
        raw = props.get(key)
        if isinstance(raw, list):
            total += len(raw)
        elif isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, list):
                total += len(parsed)
    return total


_YEAR_RE = re.compile(r"\b(1[89]\d\d|20\d\d)\b")


def _extract_year(value: Any) -> Optional[int]:
    """Extract the earliest plausible year (1800-2099) from a value.

    Args:
        value: A string, number, or list of them (e.g. an ISO date,
            a year range string, or a list of years).

    Returns:
        The smallest year found, or None.
    """
    years: List[int] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            year = _extract_year(item)
            if year is not None:
                years.append(year)
    elif isinstance(value, (int, float)) and 1800 <= int(value) <= 2099:
        years.append(int(value))
    elif isinstance(value, str):
        years.extend(int(m) for m in _YEAR_RE.findall(value))
    return min(years) if years else None


def _birth_year(props: Dict[str, Any]) -> Optional[int]:
    """Return a person's birth year from birth props, if known."""
    for key in ("birth_date", "birth_year", "dob"):
        year = _extract_year(props.get(key))
        if year is not None:
            return year
    return None


def _node_year(node: Dict[str, Any]) -> Optional[int]:
    """Earliest known year for a node, for the timeline layout.

    Checks birth props, address-year props, document date props,
    and finally the collected_at stamp.
    """
    props = _props_of(node)
    for key in (
        "birth_date", "birth_year", "dob",
        "years", "year", "address_years", "start_year", "from_year",
        "date", "published_date", "filing_date", "filed_date",
        "death_date", "death_year",
    ):
        year = _extract_year(props.get(key))
        if year is not None:
            return year
    return _extract_year(props.get("collected_at"))


def degree_size(degree: int, max_degree: int) -> int:
    """Scale a node size by edge degree, clamped to 14..44.

    Args:
        degree: The node's undirected edge count.
        max_degree: The largest degree in the graph.

    Returns:
        An integer node size between 14 and 44.
    """
    if max_degree <= 0:
        return 20
    size = 14 + round(30 * (degree / max_degree))
    return max(14, min(44, size))


# Generation delta for a RELATED_TO edge's ``relationship`` prop,
# which describes the TARGET's relationship to the SOURCE (see
# osint_common.fan_out_family). Positive = target is a younger
# generation (drawn below), negative = older (drawn above).
_KINSHIP_DELTAS: Dict[str, int] = {
    "parent": -1, "mother": -1, "father": -1, "parent-in-law": -1,
    "grandparent": -2, "grandmother": -2, "grandfather": -2,
    "aunt/uncle": -1, "aunt": -1, "uncle": -1,
    "child": 1, "son": 1, "daughter": 1, "child-in-law": 1,
    "grandchild": 2, "grandson": 2, "granddaughter": 2,
    "niece/nephew": 1, "niece": 1, "nephew": 1,
    "spouse": 0, "wife": 0, "husband": 0, "former spouse": 0,
    "partner": 0, "sibling": 0, "brother": 0, "sister": 0,
    "cousin": 0, "relative": 0, "family": 0,
}


def _kinship_delta(relationship: Any) -> int:
    """Generation offset implied by a relationship label (default 0)."""
    return _KINSHIP_DELTAS.get(str(relationship or "").strip().lower(), 0)


def _adjacency(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, List[Tuple[str, Dict[str, Any]]]]:
    """Undirected adjacency: node id -> [(neighbor id, edge), ...]."""
    valid = {str(n.get("id")) for n in nodes}
    adj: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    for edge in edges:
        source, target = str(edge.get("source")), str(edge.get("target"))
        if source not in valid or target not in valid or source == target:
            continue
        adj[source].append((target, edge))
        adj[target].append((source, edge))
    return adj


def _grid_positions(
    ordered_ids: List[str], origin_x: float, origin_y: float,
    cell_w: float = 190.0, cell_h: float = 160.0,
) -> Dict[str, Tuple[float, float]]:
    """Place ids on a square-ish grid starting at the origin."""
    if not ordered_ids:
        return {}
    cols = math.ceil(math.sqrt(len(ordered_ids)))
    positions: Dict[str, Tuple[float, float]] = {}
    for index, node_id in enumerate(ordered_ids):
        row, col = divmod(index, cols)
        positions[node_id] = (origin_x + col * cell_w, origin_y + row * cell_h)
    return positions


def _layout_grid(nodes: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """Simple grid sorted by type, then label."""
    ordered = sorted(nodes, key=_node_sort_key)
    return _grid_positions([str(n.get("id")) for n in ordered], 0.0, 0.0)


def _layout_clusters(nodes: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """Group nodes by type into separated grid clusters.

    Types appear in the fixed _TYPE_ORDER (others alphabetical).
    Each cluster occupies a square region sized by sqrt(count);
    regions sit on a uniform grid pitched by the largest region.
    """
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        groups[str(node.get("nodeType") or "Other")].append(node)
    if not groups:
        return {}
    ordered_types = sorted(groups.keys(), key=_type_rank)
    # Region side per cluster: grid extent + padding.
    sides: Dict[str, float] = {}
    for node_type in ordered_types:
        cols = math.ceil(math.sqrt(len(groups[node_type])))
        sides[node_type] = cols * 190.0 + 160.0
    pitch = max(sides.values()) + 280.0
    region_cols = math.ceil(math.sqrt(len(ordered_types)))
    positions: Dict[str, Tuple[float, float]] = {}
    for index, node_type in enumerate(ordered_types):
        row, col = divmod(index, region_cols)
        origin_x, origin_y = col * pitch, row * pitch
        members = sorted(groups[node_type], key=_node_sort_key)
        positions.update(
            _grid_positions(
                [str(n.get("id")) for n in members], origin_x, origin_y
            )
        )
    return positions


def _primary_subject_ids(nodes: List[Dict[str, Any]]) -> List[str]:
    """Ids of Individuals marked primary_subject, in label order."""
    primaries = [
        n for n in nodes
        if _is_individual(n)
        and str(_props_of(n).get("investigation_role") or "").strip().lower()
        == "primary_subject"
    ]
    primaries.sort(key=_node_sort_key)
    return [str(n.get("id")) for n in primaries]


def _layout_radial(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, Tuple[float, float]]:
    """Primary subjects at center, neighbors on rings by BFS distance."""
    if not nodes:
        return {}
    node_by_id = {str(n.get("id")): n for n in nodes}
    adj = _adjacency(nodes, edges)
    centers = _primary_subject_ids(nodes)
    if not centers:
        # Fall back to the highest-degree node (label order breaks ties).
        centers = [
            max(
                node_by_id,
                key=lambda nid: (
                    len(adj.get(nid, [])),
                    _node_label(node_by_id[nid]).lower(),
                ),
            )
        ]
    distance: Dict[str, int] = {cid: 0 for cid in centers}
    queue: deque = deque(centers)
    while queue:
        current = queue.popleft()
        for neighbor, _edge in adj.get(current, []):
            if neighbor not in distance:
                distance[neighbor] = distance[current] + 1
                queue.append(neighbor)
    max_ring = max(distance.values(), default=0)
    rings: Dict[int, List[str]] = defaultdict(list)
    for node in nodes:
        nid = str(node.get("id"))
        rings[distance.get(nid, max_ring + 1)].append(nid)
    positions: Dict[str, Tuple[float, float]] = {}
    center_ids = sorted(rings.pop(0, []), key=lambda nid: _node_sort_key(node_by_id[nid]))
    if len(center_ids) == 1:
        positions[center_ids[0]] = (0.0, 0.0)
    else:
        for index, nid in enumerate(center_ids):
            angle = 2 * math.pi * index / len(center_ids)
            positions[nid] = (140.0 * math.cos(angle), 140.0 * math.sin(angle))
    for ring in sorted(rings):
        members = sorted(rings[ring], key=lambda nid: _node_sort_key(node_by_id[nid]))
        radius = 300.0 * ring
        offset = ring * 0.618  # golden-angle-ish rotation per ring
        for index, nid in enumerate(members):
            angle = offset + 2 * math.pi * index / len(members)
            positions[nid] = (radius * math.cos(angle), radius * math.sin(angle))
    return positions


def _layout_family_tree(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, Tuple[float, float]]:
    """Individuals in generation rows; other nodes clustered below.

    Generations come from a BFS out of the primary subjects over
    RELATED_TO edges, applying the kinship delta of each edge's
    ``relationship`` prop (parents above, children below, spouses
    and siblings on the same row). Individuals unreachable from a
    primary subject sit on the subject row. Non-Individual nodes
    form a type-sorted grid beneath the tree.
    """
    individuals = [n for n in nodes if _is_individual(n)]
    others = [n for n in nodes if not _is_individual(n)]
    positions: Dict[str, Tuple[float, float]] = {}
    if individuals:
        node_by_id = {str(n.get("id")): n for n in individuals}
        generation: Dict[str, int] = {}
        # Directed kinship adjacency among Individuals.
        kin: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
        for edge in edges:
            source, target = str(edge.get("source")), str(edge.get("target"))
            if source not in node_by_id or target not in node_by_id:
                continue
            if str(edge.get("label") or "").upper() != "RELATED_TO":
                continue
            props = edge.get("properties") or {}
            delta = _kinship_delta(props.get("relationship"))
            kin[source].append((target, delta))
            kin[target].append((source, -delta))
        seeds = _primary_subject_ids(individuals)
        if not seeds:
            seeds = [str(sorted(individuals, key=_node_sort_key)[0].get("id"))]
        queue: deque = deque()
        for seed in seeds:
            generation[seed] = 0
            queue.append(seed)
        while queue:
            current = queue.popleft()
            for neighbor, delta in kin.get(current, []):
                if neighbor not in generation:
                    generation[neighbor] = generation[current] + delta
                    queue.append(neighbor)
        for node in individuals:
            generation.setdefault(str(node.get("id")), 0)
        rows: Dict[int, List[str]] = defaultdict(list)
        for node in individuals:
            rows[generation[str(node.get("id"))]].append(str(node.get("id")))
        # Order rows outward from generation 0 so children line up
        # under their parents (and parents over their children).
        placed_x: Dict[str, float] = {}

        def row_order(ids: List[str], anchor_gen: int) -> List[str]:
            def key(nid: str) -> Tuple[float, str, str]:
                anchors = [
                    placed_x[other]
                    for other, _d in kin.get(nid, [])
                    if generation.get(other) == anchor_gen and other in placed_x
                ]
                anchor_x = sum(anchors) / len(anchors) if anchors else float("inf")
                return (anchor_x, _node_label(node_by_id[nid]).lower(), nid)

            return sorted(ids, key=key)

        ordered_gens = sorted(rows.keys(), key=lambda g: (abs(g), g))
        for gen in ordered_gens:
            anchor_gen = gen - 1 if gen > 0 else gen + 1 if gen < 0 else gen
            ids = row_order(rows[gen], anchor_gen)
            width = (len(ids) - 1) * 200.0
            for index, nid in enumerate(ids):
                x = index * 200.0 - width / 2.0
                placed_x[nid] = x
                positions[nid] = (x, gen * 220.0)
        max_gen = max(rows.keys()) if rows else 0
        below_y = (max_gen + 1) * 220.0 + 160.0
    else:
        below_y = 0.0
    if others:
        ordered = sorted(others, key=_node_sort_key)
        cols = max(1, math.ceil(math.sqrt(len(ordered))))
        width = (cols - 1) * 190.0
        for index, node in enumerate(ordered):
            row, col = divmod(index, cols)
            positions[str(node.get("id"))] = (
                col * 190.0 - width / 2.0,
                below_y + row * 160.0,
            )
    return positions


def _layout_timeline(nodes: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """X by earliest known year, Y by type row; undated nodes last."""
    dated: List[Tuple[int, Dict[str, Any]]] = []
    undated: List[Dict[str, Any]] = []
    for node in nodes:
        year = _node_year(node)
        if year is None:
            undated.append(node)
        else:
            dated.append((year, node))
    positions: Dict[str, Tuple[float, float]] = {}
    if not dated and not undated:
        return positions
    type_rows: Dict[str, int] = {}
    for node in sorted(nodes, key=_node_sort_key):
        node_type = str(node.get("nodeType") or "Other")
        if node_type not in type_rows:
            type_rows[node_type] = len(type_rows)
    min_year = min((year for year, _n in dated), default=0)
    max_x = 0.0
    cell_counts: Counter = Counter()
    for year, node in sorted(dated, key=lambda pair: (pair[0], _node_sort_key(pair[1]))):
        node_type = str(node.get("nodeType") or "Other")
        cell = (year, node_type)
        stagger = cell_counts[cell] * 46.0
        cell_counts[cell] += 1
        x = (year - min_year) * 130.0 + stagger
        max_x = max(max_x, x)
        positions[str(node.get("id"))] = (x, type_rows[node_type] * 170.0)
    undated_x = max_x + 320.0
    for node in sorted(undated, key=_node_sort_key):
        node_type = str(node.get("nodeType") or "Other")
        cell = ("undated", node_type)
        stagger = cell_counts[cell] * 46.0
        cell_counts[cell] += 1
        positions[str(node.get("id"))] = (
            undated_x + stagger,
            type_rows[node_type] * 170.0,
        )
    return positions


LAYOUTS = ("clusters", "family_tree", "radial", "timeline", "grid")


def compute_layout(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    layout: str,
) -> Dict[str, Tuple[float, float]]:
    """Compute deterministic (x, y) positions for every graph node.

    Args:
        nodes: Node dicts from the sketch graph payload (``nds``).
        edges: Edge dicts from the sketch graph payload (``rls``).
        layout: One of ``clusters``, ``family_tree``, ``radial``,
            ``timeline``, ``grid``.

    Returns:
        Mapping of node element id to (x, y) covering every node.

    Raises:
        ValueError: For an unknown layout name.
    """
    if layout == "clusters":
        return _layout_clusters(nodes)
    if layout == "family_tree":
        return _layout_family_tree(nodes, edges)
    if layout == "radial":
        return _layout_radial(nodes, edges)
    if layout == "timeline":
        return _layout_timeline(nodes)
    if layout == "grid":
        return _layout_grid(nodes)
    raise ValueError(
        f"unknown layout '{layout}'; valid layouts: {', '.join(LAYOUTS)}"
    )
