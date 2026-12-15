from uuid import UUID
from fastapi import APIRouter, HTTPException, Depends, Response, status
from pydantic import BaseModel
from typing import List, Optional
from sqlalchemy.orm import Session

from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.models import Profile
from flowsint_core.core.services import (
    create_analysis_service,
    generate_analysis,
    generate_llm_dossier,
    NotFoundError,
    PermissionDeniedError,
)
from flowsint_core.core.services.dossier_generation import (
    dossier_markdown_filename,
    tiptap_to_markdown,
)
from app.api.deps import enforce_sketch_access, get_current_user
from app.api.schemas.analysis import AnalysisRead, AnalysisCreate, AnalysisUpdate

router = APIRouter()


class AnalysisGenerateRequest(BaseModel):
    """Request body for AI analysis generation."""

    investigation_id: UUID
    sketch_id: UUID
    title: Optional[str] = None


class DossierGenerateRequest(BaseModel):
    """Request body for user-initiated LLM dossier generation."""

    investigation_id: UUID
    sketch_id: UUID
    subject_id: Optional[str] = None
    title: Optional[str] = None


@router.get("", response_model=List[AnalysisRead])
def get_analyses(
    db: Session = Depends(get_db), current_user: Profile = Depends(get_current_user)
):
    """Get all analyses accessible to the current user."""
    service = create_analysis_service(db)
    return service.get_accessible_analyses(current_user.id)


@router.post(
    "/create", response_model=AnalysisRead, status_code=status.HTTP_201_CREATED
)
def create_analysis(
    payload: AnalysisCreate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_analysis_service(db)
    try:
        return service.create(
            title=payload.title,
            description=payload.description,
            content=payload.content,
            investigation_id=payload.investigation_id,
            owner_id=current_user.id,
        )
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.post(
    "/generate", response_model=AnalysisRead, status_code=status.HTTP_201_CREATED
)
def generate_analysis_endpoint(
    payload: AnalysisGenerateRequest,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Generate a new AI-completed analysis from a sketch's graph."""
    enforce_sketch_access(
        db, current_user.id, payload.sketch_id, ("read",)
    )
    try:
        return generate_analysis(
            db,
            payload.investigation_id,
            payload.sketch_id,
            current_user.id,
            title=payload.title,
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Sketch not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.post(
    "/dossier", response_model=AnalysisRead, status_code=status.HTTP_201_CREATED
)
def generate_dossier_endpoint(
    payload: DossierGenerateRequest,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Build a new LLM dossier version from a sketch's graph.

    User-initiated only: this endpoint is the UI "Build dossier"
    action. Each call creates a new Analysis version whose facts
    are deterministic and cited, with a citation-validated LLM
    analytic layer (facts-only fallback when the LLM is down).
    """
    enforce_sketch_access(
        db, current_user.id, payload.sketch_id, ("read",)
    )
    try:
        return generate_llm_dossier(
            db,
            payload.investigation_id,
            payload.sketch_id,
            current_user.id,
            subject_id=payload.subject_id,
            title=payload.title,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Sketch not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.get("/{analysis_id}/markdown")
def download_analysis_markdown(
    analysis_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Download an analysis (e.g. an LLM dossier) as Markdown."""
    service = create_analysis_service(db)
    try:
        analysis = service.get_by_id(analysis_id, current_user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Analysis not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")
    markdown = tiptap_to_markdown(analysis.content)
    if not markdown:
        raise HTTPException(
            status_code=400, detail="Analysis content cannot be rendered as Markdown"
        )
    filename = dossier_markdown_filename(analysis.title)
    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{analysis_id}", response_model=AnalysisRead)
def get_analysis_by_id(
    analysis_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_analysis_service(db)
    try:
        return service.get_by_id(analysis_id, current_user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Analysis not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.get("/investigation/{investigation_id}", response_model=List[AnalysisRead])
def get_analyses_by_investigation(
    investigation_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_analysis_service(db)
    try:
        return service.get_by_investigation(investigation_id, current_user.id)
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.put("/{analysis_id}", response_model=AnalysisRead)
def update_analysis(
    analysis_id: UUID,
    payload: AnalysisUpdate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_analysis_service(db)
    try:
        return service.update(
            analysis_id=analysis_id,
            user_id=current_user.id,
            title=payload.title,
            description=payload.description,
            content=payload.content,
            investigation_id=payload.investigation_id,
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Analysis not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.delete("/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_analysis(
    analysis_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_analysis_service(db)
    try:
        service.delete(analysis_id, current_user.id)
        return None
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Analysis not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")
