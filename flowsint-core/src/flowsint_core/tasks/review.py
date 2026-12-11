"""Background contradiction auto-review task.

The review-queue read path schedules this task instead of
running LLM verdicts inline, so a contended local model can
never stall the Review tab. The task drains every stale
contradiction verdict for the sketch in bounded batches.
"""
import logging
import uuid

from ..core.celery import celery
from ..core.postgre_db import SessionLocal
from ..core.services.review_service import create_review_service

logger = logging.getLogger(__name__)


@celery.task(name="auto_review_contradictions")
def auto_review_contradictions_task(sketch_id: str, user_id: str) -> int:
    """AI-review all stale contradictions for one sketch.

    Args:
        sketch_id: Sketch UUID as a string.
        user_id: Acting user UUID as a string.

    Returns:
        Number of contradictions reviewed.
    """
    db = SessionLocal()
    try:
        service = create_review_service(db)
        reviewed = service.run_auto_review(
            uuid.UUID(sketch_id), uuid.UUID(user_id)
        )
        logger.info(
            "auto_review_contradictions sketch=%s reviewed=%s",
            sketch_id, reviewed,
        )
        return reviewed
    finally:
        db.close()
