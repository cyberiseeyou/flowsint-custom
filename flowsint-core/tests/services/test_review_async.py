"""Async contradiction auto-review scheduling tests.

The read path must never run LLM verdicts inline: stale
contradictions get flagged pending and a background task is
queued; run_auto_review drains the backlog in batches.
"""
import uuid
from unittest.mock import MagicMock, patch

from flowsint_core.core.services.review_service import ReviewService


def _service() -> ReviewService:
    svc = ReviewService.__new__(ReviewService)
    svc._contradiction_review_repo = MagicMock()
    svc._get_sketch_with_permission = MagicMock()
    svc._review_rows_by_key = MagicMock(return_value={})
    svc._contradiction_facts = MagicMock(return_value={"a": 1})
    svc._maybe_auto_resolve = MagicMock()
    svc.review_contradiction = MagicMock()
    return svc


def _contradiction(key: str = "k1") -> dict:
    return {
        "key": key,
        "kind": "conflicting_values",
        "node_uuid": "n1",
        "property": "birth_date",
        "values": [],
        "resolved": False,
    }


def test_schedule_enqueues_and_flags_pending() -> None:
    """Stale verdicts enqueue background review, never inline LLM."""
    svc = _service()
    svc._enqueue_auto_review = MagicMock(return_value=True)
    contradictions = [_contradiction()]
    svc._schedule_auto_review(
        uuid.uuid4(), uuid.uuid4(), contradictions, graph=None,
        observations=[],
    )
    assert contradictions[0]["ai_review_pending"] is True
    svc._enqueue_auto_review.assert_called_once()
    svc.review_contradiction.assert_not_called()


def test_schedule_falls_back_to_one_inline_when_broker_down() -> None:
    """Enqueue failure runs exactly one bounded inline review."""
    svc = _service()
    svc._enqueue_auto_review = MagicMock(return_value=False)
    svc._auto_review_contradictions = MagicMock(return_value=1)
    contradictions = [_contradiction()]
    svc._schedule_auto_review(
        uuid.uuid4(), uuid.uuid4(), contradictions, graph=None,
        observations=[],
    )
    svc._auto_review_contradictions.assert_called_once()
    assert svc._auto_review_contradictions.call_args.kwargs["limit"] == 1


def test_run_auto_review_drains_batches() -> None:
    """run_auto_review loops batches until nothing is stale."""
    svc = _service()
    svc.find_contradictions = MagicMock(return_value=[_contradiction()])
    svc._graph_uuid_sets = MagicMock(return_value=(None, None, None))
    svc._observation_repo = MagicMock()
    svc._observation_repo.get_by_sketch.return_value = []
    svc._auto_review_contradictions = MagicMock(side_effect=[5, 3, 0])
    total = svc.run_auto_review(uuid.uuid4(), uuid.uuid4())
    assert total == 8
    assert svc._auto_review_contradictions.call_count == 3


def test_enqueue_sends_task() -> None:
    """_enqueue_auto_review sends the celery task by name."""
    svc = _service()
    fake_celery = MagicMock()
    with patch.dict(
        "sys.modules",
        {"flowsint_core.core.celery": MagicMock(celery=fake_celery)},
    ), patch.dict("os.environ", {"REDIS_URL": "redis://invalid:6379/0"}):
        ok = svc._enqueue_auto_review(uuid.uuid4(), uuid.uuid4())
    assert ok is True
    fake_celery.send_task.assert_called_once()
    assert (
        fake_celery.send_task.call_args.args[0]
        == "auto_review_contradictions"
    )
