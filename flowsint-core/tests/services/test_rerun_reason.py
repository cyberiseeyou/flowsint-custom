"""Investigator rerun-reason guard tests (Mat 2026-12-11/19)."""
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
    # A reason alone never reopens a succeeded pair; the narrow
    # tool-defect path below additionally requires the flag.
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(
            _job("succeeded"), investigator_reason="please"
        )
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(_job("succeeded"))


def test_succeeded_tool_defect_needs_flag_and_reason() -> None:
    # Mat 2026-12-19: a success that was itself the defect
    # (host error swallowed as succeeded-empty) may rerun only
    # with the explicit flag AND a recorded reason.
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(_job("succeeded"), tool_defect=True)
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(
            _job("succeeded"),
            investigator_reason="  ",
            tool_defect=True,
        )
    assert_retryable(
        _job("succeeded"),
        investigator_reason="DOB extraction defect, fixed 2026-12-19",
        tool_defect=True,
    )


def test_cancelled_never_retryable() -> None:
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(
            _job("cancelled"), investigator_reason="please"
        )
    with pytest.raises(RetryNotAllowedError):
        assert_retryable(
            _job("cancelled"),
            investigator_reason="tool defect",
            tool_defect=True,
        )
    for status in ("queued", "running"):
        with pytest.raises(RetryNotAllowedError):
            assert_retryable(
                _job(status),
                investigator_reason="tool defect",
                tool_defect=True,
            )
