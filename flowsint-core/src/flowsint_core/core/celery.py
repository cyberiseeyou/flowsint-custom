from celery import Celery
from .config import settings

celery = Celery(
    "flowsint",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
        "flowsint_core.tasks.event",
        "flowsint_core.tasks.enricher",
        "flowsint_core.tasks.flow",
        "flowsint_core.tasks.obsidian_export",
        "flowsint_core.tasks.review",
        "flowsint_core.tasks.watchlist",
    ],
)

celery.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=3600,  # 1 hour hard limit
    task_soft_time_limit=3300,  # soft limit: task gets SoftTimeLimitExceeded
    task_acks_late=True,  # redeliver if a worker dies mid-enrichment
    worker_max_tasks_per_child=1000,
    worker_prefetch_multiplier=4,  # Allow each worker to prefetch up to 4 tasks
)

# Watchlist checks (review 2026-12-15): beat entry is empty
# unless FLOWSINT_WATCHLISTS_ENABLED=1 in the worker env.
from flowsint_core.core.services.watchlists import (
    watchlist_beat_schedule,
)

celery.conf.beat_schedule = {
    **(celery.conf.beat_schedule or {}),
    **watchlist_beat_schedule(),
}
