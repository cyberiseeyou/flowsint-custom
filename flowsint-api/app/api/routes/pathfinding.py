"""Pathfinding API over one sketch graph.

GET /api/sketches/{sketch_id}/pathfinding/paths?from_uuid=&to_uuid=&k=
GET /api/sketches/{sketch_id}/pathfinding/shared-neighbors?a=&b=
Traversal is undirected (investigative links connect both ways).
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from flowsint_core.core.graph import create_graph_service
from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services.lineage_service import normalize_graph
from flowsint_core.core.services.pathfinding import (
    build_adjacency,
    describe_path,
    k_shortest_paths,
    shared_neighbors,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


def _adjacency(sketch_id: UUID):
    """Load a sketch graph and build its adjacency + label map."""
    graph = create_graph_service(
        sketch_id=str(sketch_id), enable_batching=False
    ).get_sketch_graph()
    nodes, edges = normalize_graph(graph)
    labels = {n["uuid"]: n.get("label") for n in nodes}
    return build_adjacency(nodes, edges), labels


@router.get("/{sketch_id}/pathfinding/paths")
def find_paths(
    sketch_id: UUID,
    from_uuid: str = Query(..., min_length=1),
    to_uuid: str = Query(..., min_length=1),
    k: int = Query(3, ge=1, le=10),
    max_hops: int = Query(6, ge=1, le=10),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """K shortest simple paths between two nodes in a sketch."""
    try:
        adjacency, labels = _adjacency(sketch_id)
        paths = k_shortest_paths(adjacency, from_uuid, to_uuid, k, max_hops)
        return {
            "sketch_id": str(sketch_id),
            "from_uuid": from_uuid,
            "to_uuid": to_uuid,
            "paths": [
                {
                    "node_uuids": path,
                    "node_labels": [labels.get(u) for u in path],
                    "hops": describe_path(adjacency, path),
                }
                for path in paths
            ],
        }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Pathfinding failed: {e}")


@router.get("/{sketch_id}/pathfinding/shared-neighbors")
def find_shared_neighbors(
    sketch_id: UUID,
    a: str = Query(..., min_length=1),
    b: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Nodes adjacent to both given nodes (common connections)."""
    try:
        adjacency, labels = _adjacency(sketch_id)
        shared = shared_neighbors(adjacency, a, b)
        for entry in shared:
            entry["label"] = labels.get(entry["node_id"])
        return {"sketch_id": str(sketch_id), "a": a, "b": b, "shared": shared}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Shared neighbors failed: {e}")
