"""Authenticated client helper for the local OSINT host API.

The token is shared through TPS_HOST_API_TOKEN. It is intentionally
separate from the Flowsint API/JWT credentials.
"""
from __future__ import annotations

import os
from typing import Any

import requests

# (connect, read) seconds. Host-API calls drive a real Chrome
# session, so reads legitimately take a while -- but an unbounded
# wait hangs the Celery worker forever on a wedged host API.
DEFAULT_TIMEOUT = (10, 120)


def post(url: str, **kwargs: Any) -> requests.Response:
    """POST to the host API with its dedicated bearer token.

    Args:
        url: Host API endpoint URL.
        **kwargs: Passed to requests.post; ``timeout`` defaults to
            DEFAULT_TIMEOUT (10s connect, 120s read) unless the
            caller overrides it explicitly.

    Returns:
        The requests response.

    Raises:
        RuntimeError: TPS_HOST_API_TOKEN is not configured.
    """
    token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "TPS_HOST_API_TOKEN is not configured; refusing unauthenticated host API access"
        )
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {token}"
    headers.setdefault("Accept", "application/json")
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    return requests.post(url, headers=headers, **kwargs)
