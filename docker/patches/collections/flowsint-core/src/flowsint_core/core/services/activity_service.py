"""AI-activity feed: recording, live publishing, and stop controls.

Activity events make AI work visible while it happens — enrichment
jobs, chat tool calls, assistant narration, post-enrichment
reviews, workflow launches — instead of only when data lands in
the graph. Every recorded event is persisted to ``activity_events``
and published to the sketch's Redis channel (the same channel the
log stream uses), so open UIs update live across processes: the
API process subscribes via ``event_emitter`` while celery workers
and chat publish with a sync Redis client, exactly like
``tasks/event.py`` does for logs.

Recording is fail-soft by contract: ``record_activity`` uses its
own short-lived session and never raises into enrichment or chat
code paths. The stop flag (``sketch_ai_state``) is durable: while
set, prerequisite workflows do not launch, post-enrichment
follow-ups are skipped, and the chat tool loop aborts between
rounds. It clears on the next manual enricher launch or chat
message.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus, EnrichmentJobStatus
from ..models import ActivityEvent, EnrichmentJob, SketchAiState
from ..repositories import (
    ActivityRepository,
    EnrichmentJobRepository,
    InvestigationRepository,
    SketchAiStateRepository,
    SketchRepository,
)
from .base import BaseService
from .exceptions import NotFoundError

logger = logging.getLogger(__name__)

_TERMINAL_JOB_STATUSES = frozenset({
    EnrichmentJobStatus.SUCCEEDED,
    EnrichmentJobStatus.FAILED,
    EnrichmentJobStatus.INCOMPLETE,
    EnrichmentJobStatus.CANCELLED,
})

_redis_client = None


def _get_redis_client():
    """Return a cached sync Redis client, or None when unavailable."""
    global _redis_client
    if _redis_client is None:
        try:
            import redis

            _redis_client = redis.from_url(os.environ["REDIS_URL"])
        except Exception as exc:  # noqa: BLE001 - publish is best-effort
            logger.warning("activity publish unavailable: %s", exc)
            return None
    return _redis_client


def _iso(value: Optional[datetime]) -> Optional[str]:
    """Serialize a datetime to ISO-8601, or None."""
    return value.isoformat() if value is not None else None


def _enum_value(value: Any) -> str:
    """Return the plain string value of an enum-or-string field."""
    return str(getattr(value, "value", value) or "")


def serialize_activity(event: ActivityEvent) -> Dict[str, Any]:
    """Serialize one activity event for API/SSE consumers.

    Args:
        event: The persisted activity row.

    Returns:
        JSON-safe dict with string ids and ISO timestamps.
    """
    return {
        "id": str(event.id),
        "sketch_id": str(event.sketch_id),
        "kind": _enum_value(event.kind),
        "actor": event.actor,
        "title": event.title,
        "detail": event.detail,
        "meta": event.meta or {},
        "job_id": str(event.job_id) if event.job_id else None,
        "status": _enum_value(event.status),
        "created_at": _iso(event.created_at),
        "updated_at": _iso(event.updated_at),
    }


def serialize_running_job(job: EnrichmentJob) -> Dict[str, Any]:
    """Serialize an active enrichment job for the running summary.

    Args:
        job: A queued or running enrichment job.

    Returns:
        JSON-safe dict the UI uses for spinners and elapsed timers.
    """
    return {
        "id": str(job.id),
        "enricher_name": job.enricher_name,
        "target_labels": list(job.target_labels or []),
        "target_node_uuids": list(job.target_node_uuids or []),
        "status": _enum_value(job.status),
        "celery_task_id": job.celery_task_id,
        "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at),
    }


def _publish(sketch_id: Union[str, UUID], payload: Dict[str, Any]) -> None:
    """Publish one activity payload to the sketch's Redis channel.

    The SSE stream forwards payloads whose ``type`` is ``activity``
    as ``event: activity`` frames. Fail-soft: a Redis outage must
    never break the work being reported on.
    """
    client = _get_redis_client()
    if client is None:
        return
    try:
        client.publish(str(sketch_id), json.dumps(payload, default=str))
    except Exception as exc:  # noqa: BLE001
        logger.warning("activity publish failed: %s", exc)


def record_activity(
    sketch_id: Union[str, UUID, None],
    kind: Union[ActivityKind, str],
    actor: str,
    title: str,
    detail: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
    job_id: Union[str, UUID, None] = None,
    status: Union[ActivityStatus, str] = ActivityStatus.INFO,
) -> Optional[Dict[str, Any]]:
    """Persist and publish one activity event; never raises.

    Uses a fresh short-lived session so a recording failure cannot
    roll back the caller's transaction. Safe to call from celery
    tasks, chat tools, and API handlers alike.

    Args:
        sketch_id: Sketch the event belongs to (None skips recording).
        kind: Activity kind (see ActivityKind).
        actor: Enricher name, "ai_assistant", "investigator", "system".
        title: One-line headline for the feed.
        detail: Optional longer text (reasoning, error, summary).
        meta: Optional structured extras (counts, tool args, ids).
        job_id: Related enrichment job, when applicable.
        status: Display state (running/done/failed/info).

    Returns:
        The serialized event, or None when recording was skipped
        or failed.
    """
    if not sketch_id:
        return None
    try:
        from ..postgre_db import SessionLocal

        session = SessionLocal()
        try:
            now = datetime.now(timezone.utc)
            event = ActivityEvent(
                sketch_id=UUID(str(sketch_id)),
                kind=ActivityKind(kind),
                actor=str(actor or "system"),
                title=str(title or "")[:500],
                detail=(str(detail)[:8000] if detail else None),
                meta=meta or {},
                job_id=UUID(str(job_id)) if job_id else None,
                status=ActivityStatus(status),
                # Explicit microsecond timestamps keep feed ordering
                # stable when several events land in the same second.
                created_at=now,
                updated_at=now,
            )
            session.add(event)
            session.commit()
            session.refresh(event)
            payload = serialize_activity(event)
        finally:
            session.close()
    except Exception as exc:  # noqa: BLE001 - recording must never break work
        logger.warning("activity record failed: %s", exc)
        return None
    _publish(sketch_id, {"type": "activity", "event": payload})
    return payload


def is_stop_requested(
    sketch_id: Union[str, UUID, None], db: Optional[Session] = None
) -> bool:
    """Return True when the sketch's AI stop flag is set.

    Args:
        sketch_id: Sketch to check.
        db: Optional session to reuse (same-transaction visibility).

    Returns:
        True when an investigator stopped AI work and no manual
        launch/chat message has cleared the flag since.
    """
    if not sketch_id:
        return False
    try:
        if db is not None:
            state = SketchAiStateRepository(db).get_by_sketch(
                UUID(str(sketch_id))
            )
            return bool(state and state.stop_requested)
        from ..postgre_db import SessionLocal

        session = SessionLocal()
        try:
            state = SketchAiStateRepository(session).get_by_sketch(
                UUID(str(sketch_id))
            )
            return bool(state and state.stop_requested)
        finally:
            session.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("stop-flag read failed: %s", exc)
        return False


def clear_stop_flag(
    sketch_id: Union[str, UUID, None], db: Optional[Session] = None
) -> None:
    """Clear the sketch's AI stop flag; never raises.

    Called on manual enricher launches and new chat messages so a
    stop only halts work already in flight, never future work the
    investigator explicitly starts.

    Args:
        sketch_id: Sketch whose flag should clear.
        db: Optional session to reuse.
    """
    if not sketch_id:
        return
    try:
        if db is not None:
            _clear_stop_in_session(db, UUID(str(sketch_id)))
            return
        from ..postgre_db import SessionLocal

        session = SessionLocal()
        try:
            _clear_stop_in_session(session, UUID(str(sketch_id)))
        finally:
            session.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("stop-flag clear failed: %s", exc)


def _clear_stop_in_session(session: Session, sketch_id: UUID) -> None:
    """Clear the stop flag within an existing session."""
    state = SketchAiStateRepository(session).get_by_sketch(sketch_id)
    if state is not None and state.stop_requested:
        state.stop_requested = False
        state.stopped_by = None
        state.stopped_at = None
        state.reason = None
        session.commit()


def _set_stop_in_session(
    session: Session,
    sketch_id: UUID,
    user_id: Optional[UUID],
    reason: Optional[str],
) -> SketchAiState:
    """Set (or refresh) the stop flag within an existing session."""
    repo = SketchAiStateRepository(session)
    state = repo.get_by_sketch(sketch_id)
    now = datetime.now(timezone.utc)
    if state is None:
        state = SketchAiState(
            sketch_id=sketch_id,
            stop_requested=True,
            stopped_by=user_id,
            stopped_at=now,
            reason=reason,
        )
        session.add(state)
    else:
        state.stop_requested = True
        state.stopped_by = user_id
        state.stopped_at = now
        state.reason = reason
    session.commit()
    session.refresh(state)
    return state


def _revoke_celery_task(celery_task_id: Optional[str]) -> None:
    """Best-effort revoke of a celery task (queued or running)."""
    if not celery_task_id:
        return
    try:
        from ..celery import celery

        celery.control.revoke(celery_task_id, terminate=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("celery revoke failed for %s: %s", celery_task_id, exc)


class ActivityService(BaseService):
    """Read the activity feed and execute investigator stop controls."""

    def __init__(
        self,
        db: Session,
        activity_repo: ActivityRepository,
        job_repo: EnrichmentJobRepository,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        **kwargs: Any,
    ):
        super().__init__(db, **kwargs)
        self._activity_repo = activity_repo
        self._job_repo = job_repo
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo

    def _get_sketch_with_permission(
        self, sketch_id: UUID, user_id: UUID, actions: List[str]
    ):
        """Load a sketch and enforce investigation permission."""
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, actions)
        return sketch

    def list_for_sketch(
        self,
        sketch_id: UUID,
        user_id: UUID,
        since: Optional[datetime] = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """Return recent activity plus the live running summary.

        Args:
            sketch_id: Sketch whose feed is wanted.
            user_id: Requesting user (read permission required).
            since: Only events created after this time, when given.
            limit: Maximum events to return (newest window).

        Returns:
            Dict with chronological ``events``, ``running_jobs``,
            ``ai_working`` and ``stop_requested`` flags.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        events = self._activity_repo.get_by_sketch(
            sketch_id, limit=max(1, min(limit, 500)), since=since
        )
        running = self._job_repo.get_active_by_sketch(sketch_id)
        state = SketchAiStateRepository(self._db).get_by_sketch(sketch_id)
        # AI working = an enricher job is active OR the assistant
        # is mid-turn (a running AI event, or an AI-actor event in
        # the last 45s — chat tool calls and reasoning happen
        # between jobs). Jobs-only made the status bar sit on
        # "idle" while the assistant worked (2026-12-07 defect).
        ai_working = len(running) > 0
        ai_activity: Optional[str] = None
        now = datetime.now(timezone.utc)
        for event in events:  # newest first from the repository
            actor = str(getattr(event, "actor", "") or "")
            kind = _enum_value(getattr(event, "kind", ""))
            status = _enum_value(getattr(event, "status", ""))
            is_ai = actor == "ai_assistant" or kind in (
                "tool_call", "tool_result", "ai_reasoning", "ai_review",
            )
            if not is_ai:
                continue
            if ai_activity is None:
                ai_activity = str(getattr(event, "title", "") or "") or None
            created = getattr(event, "created_at", None)
            recent = False
            if isinstance(created, datetime):
                stamp = (
                    created if created.tzinfo else created.replace(
                        tzinfo=timezone.utc
                    )
                )
                recent = (now - stamp).total_seconds() <= 45
            if status == "running" or recent:
                ai_working = True
            break
        return {
            "events": [serialize_activity(e) for e in reversed(events)],
            "running_jobs": [serialize_running_job(j) for j in running],
            "ai_working": ai_working,
            "ai_activity": ai_activity if ai_working else None,
            "stop_requested": bool(state and state.stop_requested),
        }

    def cancel_job(
        self, sketch_id: UUID, job_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Cancel one queued/running enrichment job.

        Revokes the celery task (queued tasks never start; a running
        thread-pool task may finish its current enricher call, but
        the cancelled status makes finalize skip workflow chaining
        and the AI review, and terminal mark_* calls will not
        overwrite the cancellation). Already-terminal jobs return
        unchanged, so cancel is idempotent.

        Args:
            sketch_id: Sketch the job belongs to.
            job_id: Job to cancel.
            user_id: Requesting user (update permission required).

        Returns:
            The serialized job after cancellation.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        job = self._job_repo.get_by_id(job_id)
        if job is None or job.sketch_id != sketch_id:
            raise NotFoundError("Enrichment job not found in sketch")
        if job.status in _TERMINAL_JOB_STATUSES:
            return serialize_running_job(job) | {
                "status": _enum_value(job.status)
            }
        _revoke_celery_task(job.celery_task_id)
        from .enrichment_job_service import create_enrichment_job_service

        cancelled = create_enrichment_job_service(self._db).mark_cancelled(
            job.id
        )
        record_activity(
            sketch_id,
            ActivityKind.JOB_CANCELLED,
            "investigator",
            f"Stopped {job.enricher_name}",
            detail="Cancelled from the Activity panel.",
            meta={
                "enricher": job.enricher_name,
                "targets": list(job.target_labels or []),
                "cancelled_by": str(user_id),
            },
            job_id=job.id,
            status=ActivityStatus.DONE,
        )
        return serialize_running_job(cancelled or job) | {
            "status": _enum_value((cancelled or job).status)
        }

    def stop_all(
        self, sketch_id: UUID, user_id: UUID, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Stop all AI work on a sketch.

        Sets the durable stop flag, cancels every queued/running
        job, and records who stopped what. The flag additionally
        blocks prerequisite workflow launches, post-enrichment
        follow-ups, and further chat tool rounds until the next
        manual launch or chat message clears it.

        Args:
            sketch_id: Sketch to stop.
            user_id: Requesting user (update permission required).
            reason: Optional investigator-supplied reason.

        Returns:
            Summary with cancelled job ids and the stop state.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        _set_stop_in_session(self._db, sketch_id, user_id, reason)
        from .enrichment_job_service import create_enrichment_job_service

        job_service = create_enrichment_job_service(self._db)
        cancelled_ids: List[str] = []
        for job in self._job_repo.get_active_by_sketch(sketch_id):
            _revoke_celery_task(job.celery_task_id)
            job_service.mark_cancelled(job.id)
            cancelled_ids.append(str(job.id))
        record_activity(
            sketch_id,
            ActivityKind.STOP_REQUESTED,
            "investigator",
            "Stopped all AI work",
            detail=(
                f"{len(cancelled_ids)} active job(s) cancelled. "
                "Automatic follow-ups are paused until the next "
                "manual launch or chat message."
            ),
            meta={
                "cancelled_job_ids": cancelled_ids,
                "cancelled_by": str(user_id),
                "reason": reason,
            },
            status=ActivityStatus.DONE,
        )
        return {
            "stop_requested": True,
            "cancelled_job_ids": cancelled_ids,
            "cancelled_count": len(cancelled_ids),
        }


def create_activity_service(db: Session) -> ActivityService:
    """Build an ActivityService with its repositories.

    Args:
        db: SQLAlchemy session.

    Returns:
        Configured ActivityService.
    """
    return ActivityService(
        db,
        ActivityRepository(db),
        EnrichmentJobRepository(db),
        SketchRepository(db),
        InvestigationRepository(db),
    )
