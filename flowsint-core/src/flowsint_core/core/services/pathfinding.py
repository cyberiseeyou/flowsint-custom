"""Graph pathfinding: BFS, K-shortest simple paths, shared neighbors.

Pure-Python functions over an adjacency mapping so they are unit
testable without Neo4j, plus a Cypher ``shortestPath`` query builder
for the live graph. Edges are treated as undirected for traversal
(investigative links connect both ways) unless ``directed=True``.
"""
from __future__ import annotations

import heapq
from collections import deque
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

Adjacency = Dict[str, List[Tuple[str, str]]]


def build_adjacency(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    directed: bool = False,
) -> Adjacency:
    """Build an adjacency map from normalized node/edge dicts.

    Args:
        nodes: Dicts with a ``uuid`` (or ``id``) key.
        edges: Dicts with ``source``/``target``/``label`` keys.
        directed: Keep edges one-way when True.

    Returns:
        Mapping node id -> list of (neighbor id, edge label).
    """
    adjacency: Adjacency = {}
    for node in nodes:
        key = str(node.get("uuid") or node.get("id") or "")
        if key:
            adjacency.setdefault(key, [])
    for edge in edges:
        source, target = str(edge.get("source") or ""), str(edge.get("target") or "")
        if not source or not target or source == target:
            continue
        label = str(edge.get("label") or "")
        adjacency.setdefault(source, []).append((target, label))
        adjacency.setdefault(target, [])
        if not directed:
            adjacency[target].append((source, label))
    for neighbors in adjacency.values():
        neighbors.sort()
    return adjacency


def bfs_shortest_path(
    adjacency: Mapping[str, Sequence[Tuple[str, str]]], start: str, goal: str
) -> Optional[List[str]]:
    """Return one shortest (fewest hops) path, or None if unreachable.

    Args:
        adjacency: Node id -> (neighbor, label) pairs.
        start: Source node id.
        goal: Target node id.

    Returns:
        Node ids from start to goal inclusive, or None.
    """
    if start == goal:
        return [start] if start in adjacency else None
    if start not in adjacency or goal not in adjacency:
        return None
    parent: Dict[str, Optional[str]] = {start: None}
    queue: deque[str] = deque([start])
    while queue:
        current = queue.popleft()
        for neighbor, _label in adjacency.get(current, []):
            if neighbor in parent:
                continue
            parent[neighbor] = current
            if neighbor == goal:
                path = [goal]
                while parent[path[-1]] is not None:
                    path.append(parent[path[-1]])  # type: ignore[arg-type]
                return list(reversed(path))
            queue.append(neighbor)
    return None


def k_shortest_paths(
    adjacency: Mapping[str, Sequence[Tuple[str, str]]],
    start: str,
    goal: str,
    k: int = 3,
    max_hops: int = 6,
) -> List[List[str]]:
    """Return up to ``k`` shortest simple paths (Yen-style best-first).

    Best-first search over partial paths ordered by length; a path is
    emitted when it reaches the goal. Simple paths only (no repeated
    nodes), bounded by ``max_hops`` so dense graphs terminate.

    Args:
        adjacency: Node id -> (neighbor, label) pairs.
        start: Source node id.
        goal: Target node id.
        k: Maximum number of paths to return.
        max_hops: Maximum edges per path.

    Returns:
        Paths sorted by hop count, then lexicographically.
    """
    if k <= 0 or start not in adjacency or goal not in adjacency:
        return []
    if start == goal:
        return [[start]]
    results: List[List[str]] = []
    heap: List[Tuple[int, List[str]]] = [(0, [start])]
    expansions = 0
    while heap and len(results) < k:
        _cost, path = heapq.heappop(heap)
        expansions += 1
        if expansions > 200_000:  # hard bound; dense graph safety
            break
        last = path[-1]
        if last == goal:
            results.append(path)
            continue
        if len(path) - 1 >= max_hops:
            continue
        for neighbor, _label in adjacency.get(last, []):
            if neighbor in path:
                continue
            heapq.heappush(heap, (len(path), path + [neighbor]))
    return results


def shared_neighbors(
    adjacency: Mapping[str, Sequence[Tuple[str, str]]], a: str, b: str
) -> List[Dict[str, Any]]:
    """Return nodes adjacent to both ``a`` and ``b`` with edge labels.

    Args:
        adjacency: Node id -> (neighbor, label) pairs.
        a: First node id.
        b: Second node id.

    Returns:
        Sorted list of ``{node_id, labels_from_a, labels_from_b}``.
    """
    def labels(node: str) -> Dict[str, List[str]]:
        """Map neighbor -> sorted edge labels from ``node``."""
        out: Dict[str, List[str]] = {}
        for neighbor, label in adjacency.get(node, []):
            out.setdefault(neighbor, []).append(label)
        return {key: sorted(set(vals)) for key, vals in out.items()}

    from_a, from_b = labels(a), labels(b)
    return [
        {"node_id": node, "labels_from_a": from_a[node], "labels_from_b": from_b[node]}
        for node in sorted(set(from_a) & set(from_b) - {a, b})
    ]


def describe_path(
    adjacency: Mapping[str, Sequence[Tuple[str, str]]], path: Sequence[str]
) -> List[Dict[str, Any]]:
    """Annotate a path with the edge label used at each hop.

    Args:
        adjacency: Node id -> (neighbor, label) pairs.
        path: Ordered node ids.

    Returns:
        List of ``{from, to, label}`` hop dicts.
    """
    hops: List[Dict[str, Any]] = []
    for source, target in zip(path, path[1:]):
        label = next(
            (lbl for nbr, lbl in adjacency.get(source, []) if nbr == target), ""
        )
        hops.append({"from": source, "to": target, "label": label})
    return hops


def shortest_path_cypher(max_hops: int = 6) -> str:
    """Build a scoped Cypher shortestPath query (parameters bound).

    The caller binds ``$sketch_id``, ``$from_uuid``, ``$to_uuid``.
    Scope is enforced on both endpoints and every node on the path;
    soft-deleted nodes/relationships are excluded. ``max_hops`` is
    validated and inlined because Cypher cannot parameterize the
    variable-length bound.

    Args:
        max_hops: Maximum relationship hops (1..10).

    Returns:
        Cypher query string returning path node uuids and rel types.

    Raises:
        ValueError: If max_hops is outside 1..10.
    """
    if not 1 <= int(max_hops) <= 10:
        raise ValueError("max_hops must be between 1 and 10")
    return (
        "MATCH (a {sketch_id: $sketch_id, uuid: $from_uuid}), "
        "(b {sketch_id: $sketch_id, uuid: $to_uuid}) "
        "WHERE a.deleted_at IS NULL AND b.deleted_at IS NULL "
        f"MATCH p = shortestPath((a)-[*..{int(max_hops)}]-(b)) "
        "WHERE all(n IN nodes(p) WHERE n.sketch_id = $sketch_id "
        "AND n.deleted_at IS NULL) "
        "AND all(r IN relationships(p) WHERE r.deleted_at IS NULL) "
        "RETURN [n IN nodes(p) | n.uuid] AS node_uuids, "
        "[n IN nodes(p) | n.nodeLabel] AS node_labels, "
        "[r IN relationships(p) | type(r)] AS rel_types, "
        "length(p) AS hops"
    )
