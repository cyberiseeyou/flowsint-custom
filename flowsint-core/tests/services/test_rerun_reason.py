"""Investigator rerun-reason guard tests (Mat 2026-12-11)."""
from types import SimpleNamespace

import pytest

from flowsint_core.core.services.execution_guard import (
    RetryNotAllowedError,
    assert_retryable,
)


def _job(status: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="job-1", enricher_name="individual_to_ftn", status=status
    )


def test_failed_always_retryable() -> None:
    assert_retryable(_job("failed"))


def test_incomplete_needs_reason() -> None:
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(_job("incomplete"))
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(_job("incomplete"), investigator_reason="  ")


def test_incomplete_with_reason_allowed() -> None:
    assert_retryable(
        _job("incomplete"),
        investigator_reason="tool defect fixed 2026-12-11",
    )


def test_succeeded_never_retryable() -> None:
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(
            _job("succeeded"), investigator_reason="please"
        )


def test_cancelled_never_retryable() -> None:
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(
            _job("cancelled"), investigator_reason="please"
        )
