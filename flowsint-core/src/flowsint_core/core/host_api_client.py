"""Host-API merge call helper: 429 pacing/backoff + error detail.

The host API rate-limits per source address (token bucket, burst
30, refill 120/min). A resolve-all over a 62-person sketch — or
post-enrichment merge checks bursting alongside one — can drain
the burst when calls return fast, and every drained call used to
surface as an unhandled ``merge service HTTP 429`` error for that
anchor (2026-12-19). Callers therefore POST through
:func:`post_json_with_429_retry`, which waits out the limiter
(honoring ``Retry-After`` when the host sends it) instead of
failing the anchor. Rate limiting itself stays in place; this
only makes legitimate batch callers polite under it.

Non-429 HTTP errors are re-raised for the caller to shape, but
:func:`http_error_detail` extracts the host's JSON ``error``
field so a validation failure reads as its real reason instead
of a bare status code.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

#: Total attempts for one POST (initial try + 429 retries). With
#: the host refill of 2 tokens/second, even a fully drained
#: bucket recovers inside the first retry wait; the remaining
#: attempts cover concurrent batch callers sharing one bucket.
MAX_429_ATTEMPTS = 8

#: Cap on any single retry wait, whatever Retry-After claims.
MAX_RETRY_WAIT_SECONDS = 30.0


def _retry_wait_seconds(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Wait before the next attempt after an HTTP 429.

    Args:
        exc: The 429 error (headers/body may carry Retry-After).
        attempt: Zero-based attempt index that just failed.

    Returns:
        Seconds to sleep: the host's Retry-After when present and
        sane, else exponential backoff starting at 1s.
    """
    retry_after: Optional[float] = None
    headers = getattr(exc, "headers", None) or {}
    raw_header = None
    try:
        raw_header = headers.get("Retry-After")
    except AttributeError:
        raw_header = None
    if raw_header:
        try:
            retry_after = float(raw_header)
        except (TypeError, ValueError):
            retry_after = None
    if retry_after is None:
        try:
            payload = json.loads(exc.read().decode())
            if isinstance(payload, dict):
                retry_after = float(payload["retry_after_seconds"])
        except Exception:  # noqa: BLE001 - body is advisory only
            retry_after = None
    if retry_after is None or retry_after < 0:
        retry_after = float(2 ** attempt)
    # Small cushion so the token has actually refilled.
    return min(retry_after + 0.1, MAX_RETRY_WAIT_SECONDS)


def http_error_detail(exc: urllib.error.HTTPError) -> str:
    """Human-readable detail for a host HTTP error.

    Args:
        exc: The HTTP error raised by ``urlopen``.

    Returns:
        ``"merge service HTTP <code>: <host error>"`` when the
        host sent a JSON error body, else ``"merge service
        HTTP <code>"``.
    """
    detail = ""
    try:
        payload = json.loads(exc.read().decode())
        if isinstance(payload, dict) and payload.get("error"):
            detail = str(payload["error"])[:300]
    except Exception:  # noqa: BLE001 - body is advisory only
        detail = ""
    base = f"merge service HTTP {exc.code}"
    return f"{base}: {detail}" if detail else base


def post_json_with_429_retry(
    url: str,
    payload: Dict[str, Any],
    headers: Dict[str, str],
    *,
    timeout: float,
    sleep: Callable[[float], None] = time.sleep,
    max_attempts: int = MAX_429_ATTEMPTS,
) -> Dict[str, Any]:
    """POST JSON to the host API, waiting out HTTP 429s.

    Args:
        url: Full host endpoint URL.
        payload: JSON-serializable request body.
        headers: Request headers (auth included by the caller).
        timeout: Per-attempt socket timeout in seconds.
        sleep: Sleep function (injectable for tests).
        max_attempts: Total attempts before giving up on 429.

    Returns:
        The decoded JSON response object.

    Raises:
        urllib.error.HTTPError: On a non-429 HTTP error, or when
            429 retries are exhausted.
        urllib.error.URLError: On a connection failure.
    """
    body = json.dumps(payload).encode()
    for attempt in range(max_attempts):
        request = urllib.request.Request(
            url, data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == max_attempts - 1:
                raise
            wait = _retry_wait_seconds(exc, attempt)
            logger.info(
                "host API rate-limited %s; retrying in %.1fs "
                "(attempt %d/%d)",
                url, wait, attempt + 2, max_attempts,
            )
            sleep(wait)
    raise AssertionError("unreachable: retry loop always returns or raises")
