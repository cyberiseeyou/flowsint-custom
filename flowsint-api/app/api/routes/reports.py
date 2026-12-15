"""Report export API for one sketch.

GET /api/sketches/{sketch_id}/report?format=graphml|stix|html|pdf
Returns the export as a downloadable response.
"""
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from flowsint_core.core.graph import create_graph_service
from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services.lineage_service import normalize_graph
from flowsint_core.core.services.report_export import (
    to_graphml,
    to_html_report,
    to_pdf_report,
    to_stix_bundle,
)

from app.api.deps import get_current_user, require_sketch_access

router = APIRouter()

_FORMATS = {
    "graphml": ("application/xml", "graphml"),
    "stix": ("application/json", "json"),
    "html": ("text/html", "html"),
    "pdf": ("application/pdf", "pdf"),
}


@router.get("/{sketch_id}/report")
def export_report(
    sketch_id: UUID,
    format: str = Query("html", pattern="^(graphml|stix|html|pdf)$"),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Export a sketch graph as GraphML, STIX 2.1, HTML, or PDF."""
    try:
        graph = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        ).get_sketch_graph()
        nodes, edges = normalize_graph(graph)
        title = f"Flowsint sketch {sketch_id}"
        if format == "graphml":
            body = to_graphml(nodes, edges, title).encode()
        elif format == "stix":
            body = json.dumps(to_stix_bundle(nodes, edges, title), indent=2).encode()
        elif format == "pdf":
            body = to_pdf_report(nodes, edges, title)
        else:
            body = to_html_report(nodes, edges, title).encode()
        media_type, ext = _FORMATS[format]
        return Response(
            content=body,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="sketch-{sketch_id}.{ext}"'
            },
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Export failed: {e}")
