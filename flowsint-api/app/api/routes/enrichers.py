from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from flowsint_core.core.celery import celery
from flowsint_core.core.graph import create_graph_service
from flowsint_core.core.models import Profile
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    NotFoundError,
    PermissionDeniedError,
    create_enrichment_authorization_service,
    create_enricher_catalog_service,
    create_enrichment_job_service,
    create_enricher_service,
    create_enricher_template_service,
)
from flowsint_core.core.services.type_registry_service import create_type_registry_service
from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import enforce_sketch_access, get_current_user

load_all_enrichers()


class launchEnricherPayload(BaseModel):
    node_ids: List[str]
    sketch_id: str


router = APIRouter()


@router.get("")
def get_enrichers(
    category: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Get all enrichers, optionally filtered by category."""
    enricher_service = create_enricher_service(db)
    return enricher_service.get_all_enrichers(
        category, current_user.id, ENRICHER_REGISTRY
    )


@router.get("/registry")
def get_enricher_registry(
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Browsable enricher catalog for the registry browser.

    Each entry carries registry metadata plus OPSEC posture,
    structured enricher guidance (purpose, required inputs,
    expected outputs, when to use / not use, prerequisites),
    source (host/core/template), required-key status for the
    current user, and run statistics from enrichment jobs.
    """
    catalog_service = create_enricher_catalog_service(db)
    return catalog_service.build_catalog(current_user.id, ENRICHER_REGISTRY)


@router.get("/registry/metadata")
def get_enricher_registry_metadata(
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Catalog coverage metadata: registry vs catalog counts.

    Documents launch-list exclusions (e.g. ``n8n_connector``,
    present in the catalog with guidance but launched via
    workflow configuration) so registry/catalog counts agree.
    """
    catalog_service = create_enricher_catalog_service(db)
    return catalog_service.catalog_metadata(ENRICHER_REGISTRY)


@router.get("/{enricher_name}/detail")
def get_enricher_detail(
    enricher_name: str,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """One catalog entry with recent runs (registry detail view)."""
    catalog_service = create_enricher_catalog_service(db)
    try:
        return catalog_service.get_detail(
            enricher_name, current_user.id, ENRICHER_REGISTRY
        )
    except NotFoundError:
        raise HTTPException(
            status_code=404, detail=f"Enricher '{enricher_name}' not found"
        )


@router.post("/{enricher_name}/launch")
async def launch_enricher(
    enricher_name: str,
    payload: launchEnricherPayload,
    current_user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        # Launch authorization parity with the chat tools: the
        # caller needs sketch access (update) and every target
        # must pass the enrichment gate (authorized subjects;
        # identifiers authorized through their owner). Blocked
        # targets reject the whole launch, fail-closed.
        from uuid import UUID as _UUID

        enforce_sketch_access(
            db, current_user.id, _UUID(payload.sketch_id), ("update",)
        )

        authorization = create_enrichment_authorization_service(db)
        authorization.authorize_launch(
            _UUID(payload.sketch_id), current_user.id, payload.node_ids
        )

        # Retrieve nodes from Neo4J by their element IDs
        type_registry = create_type_registry_service(db)
        resolver = type_registry.build_graph_type_resolver(current_user.id)
        graph_service = create_graph_service(sketch_id=payload.sketch_id, type_resolver=resolver)
        entities = graph_service.get_nodes_by_ids_for_task(payload.node_ids)

        # Send deserialized nodes
        entities = [
            entity.model_dump(mode="json", serialize_as_any=True) for entity in entities
        ]
        if not entities:
            raise HTTPException(
                status_code=404, detail="No entities found with provided IDs"
            )

        is_template = False
        enricher_in_registry = ENRICHER_REGISTRY.enricher_exists(enricher_name)
        if not enricher_in_registry:
            template_service = create_enricher_template_service(db)
            template = template_service.find_by_name(enricher_name, current_user.id)
            if not template:
                raise HTTPException(
                    status_code=404,
                    detail=f"Enricher '{enricher_name}' not found",
                )
            is_template = True

        task_name = "run_template_enricher" if is_template else "run_enricher"

        # No-rerun guard (Track H1), additive after the
        # authorization gate: any pair with an execution
        # record is refused whole-launch with the
        # already_executed payload (409). The job service
        # re-checks as a backstop.
        from flowsint_core.core.enums import AuditActorType
        from flowsint_core.core.services.execution_guard import (
            AlreadyExecutedError,
            GuardUnavailableError,
            guard_launch,
        )

        graph_nodes = graph_service.get_nodes_by_ids(payload.node_ids)
        target_uuids = [n.uuid for n in graph_nodes if n.uuid]
        try:
            guard_launch(
                db,
                _UUID(payload.sketch_id),
                enricher_name,
                target_uuids,
                source="rest_launch",
                actor_type=AuditActorType.INVESTIGATOR,
                actor_id=current_user.id,
            )
            job_service = create_enrichment_job_service(db)
            job = job_service.create_job(
                _UUID(payload.sketch_id),
                enricher_name,
                target_uuids,
                target_labels=[n.nodeLabel for n in graph_nodes],
                created_by=current_user.id,
            )
        except AlreadyExecutedError as exc:
            return JSONResponse(status_code=409, content=exc.payload)
        except GuardUnavailableError as exc:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Run ledger unavailable; launch blocked "
                    f"rather than risk a re-run: {exc}"
                ),
            )
        if job.celery_task_id:
            return {"id": job.celery_task_id, "job_id": str(job.id),
                    "duplicate": True}

        task = celery.send_task(
            task_name,
            args=[
                enricher_name,
                entities,
                payload.sketch_id,
                str(current_user.id),
            ],
        )
        job_service.attach_task(job.id, task.id)
        return {"id": task.id, "job_id": str(job.id)}

    except HTTPException:
        raise
    except PermissionDeniedError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        print(e)
        raise HTTPException(
            status_code=500, detail=f"Error launching enricher: {str(e)}"
        )
