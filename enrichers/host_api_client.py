"""Authenticated client helper for the local OSINT host API.

The token is shared through TPS_HOST_API_TOKEN. It is intentionally
separate from the Flowsint API/JWT credentials.
"""
from __future__ import annotations

import os
from typing import Any

import requests


def post(url: str, **kwargs: Any) -> requests.Response:
    """POST to the host API with its dedicated bearer token."""
    token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "TPS_HOST_API_TOKEN is not configured; refusing unauthenticated host API access"
        )
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {token}"
    headers.setdefault("Accept", "application/json")
    return requests.post(url, headers=headers, **kwargs)
