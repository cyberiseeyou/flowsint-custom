"""Current-address verdict API over one sketch graph.

GET /api/sketches/{sketch_id}/address-verdict?person_uuid=
Deterministic adjudication (no LLM): recency x independent
sources x source tier. Aggregators count as one recycled unit.
"""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from flowsint_core.core.graph import create_graph_service
from flowsint_core.core.models import Observation, Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services.address_verdict import (
    address_verdict_for_person,
)
from flowsint_core.core.services.lineage_service import normalize_graph

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()


@router.get("/{sketch_id}/address-verdict")
def get_address_verdict(
    sketch_id: UUID,
    person_uuid: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(require_sketch_access(("read",))),
):
    """Current-address verdict for a person (default primary subject).

    Args:
        sketch_id: Sketch containing the person.
        person_uuid: Individual node uuid; omitted selects the
            primary_subject.
        db: Database session (observations + RBAC).
        current_user: Authenticated caller.
        _sketch_access: Sketch read-access gate.

    Returns:
        Verdict payload with ranked candidates and cited sources.
    """
    try:
        graph = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        ).get_sketch_graph()
        nodes, edges = normalize_graph(graph)
        rows = (
            db.query(Observation)
            .filter(Observation.sketch_id == sketch_id)
            .all()
        )
        observations = [
            {
                "node_uuid": row.node_uuid,
                "property_name": row.property_name,
                "value_text": row.value_text,
                "value_json": row.value_json,
                "source": row.source,
                "source_reported_at": row.source_reported_at,
                "collected_at": row.collected_at,
            }
            for row in rows
        ]
        result = address_verdict_for_person(
            nodes, edges, person_uuid=person_uuid,
            observations=observations,
        )
        return {"sketch_id": str(sketch_id), **result}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(
            status_code=500, detail=f"Address verdict failed: {e}"
        )
