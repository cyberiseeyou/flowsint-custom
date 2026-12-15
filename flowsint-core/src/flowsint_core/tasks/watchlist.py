"""Watchlist check task (disabled by default).

Beat only schedules this when FLOWSINT_WATCHLISTS_ENABLED=1 (see
services/watchlists.watchlist_beat_schedule), and only watchlists
with enabled=True are checked — two explicit opt-ins.
"""
import logging
from typing import Any, Dict, List

from ..core.celery import celery
from ..core.models import Watchlist
from ..core.postgre_db import SessionLocal
from ..core.services.watchlists import WatchlistService, watchlists_enabled

logger = logging.getLogger(__name__)


@celery.task(name="flowsint_core.tasks.watchlist.check_watchlists")
def check_watchlists_task() -> List[Dict[str, Any]]:
    """Check every enabled watchlist and return their diffs.

    Returns:
        Per-watchlist diff dicts; empty when watchlists are
        disabled globally or none are enabled.
    """
    if not watchlists_enabled():
        logger.info("watchlist checks disabled (env gate off)")
        return []
    db = SessionLocal()
    try:
        service = WatchlistService(db)
        results = []
        for row in db.query(Watchlist).filter_by(enabled=True).all():
            try:
                diff = service.check(row)
                results.append(diff)
                if diff.get("changed") and not diff.get("first_check"):
                    logger.info(
                        "watchlist %s changed: %s",
                        row.id, diff.get("new_occurrences"),
                    )
            except Exception:  # noqa: BLE001 - one bad list, keep going
                logger.exception("watchlist check failed id=%s", row.id)
                db.rollback()
        return results
    finally:
        db.close()
