"""Celery task for the Flowsint → Obsidian export (T76).

Runs the export off the request path so large sketches do not
block the API; lifecycle events land in the sketch activity feed
via ``ObsidianExportService``.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional
from uuid import UUID

from ..core.celery import celery
from ..core.postgre_db import SessionLocal
from ..core.services.obsidian_export_service import create_obsidian_export_service

logger = logging.getLogger(__name__)


@celery.task(name="export_obsidian", bind=True)
def export_obsidian(
    self,
    sketch_id: str,
    user_id: str,
    mode: str = "zip",
    subdir: Optional[str] = None,
) -> Dict[str, Any]:
    """Export one sketch to Obsidian notes (zip or server path).

    Args:
        sketch_id: Sketch to export.
        user_id: Requesting user (permission re-checked in service).
        mode: ``"zip"`` or ``"path"``.
        subdir: Optional exports-root subdirectory (path mode).

    Returns:
        Export summary dict (notes written, collisions, target).
    """
    session = SessionLocal()
    try:
        service = create_obsidian_export_service(session)
        return service.run_export(
            UUID(sketch_id), UUID(user_id), mode=mode, subdir=subdir
        )
    except Exception:
        logger.exception("obsidian export failed for sketch %s", sketch_id)
        raise
    finally:
        session.close()
