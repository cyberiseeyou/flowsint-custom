"""Tests for the 2026-12-15 integration fixes.

Covers, with HTTP mocked at the urllib/httpx boundary:

- host_merge_auth: short-lived JWT minted only for a profile
  object (authenticated user / DB-loaded job owner), ``sub`` =
  profile email (the deps.py convention), no token for a
  profile without email;
- every host-API merge caller sends ``X-Flowsint-Token`` (the
  hardened host rejects ``requester_email``-only calls) while
  keeping ``requester_email`` in the body for the old host
  during the swap window: post_enrichment_review
  ``_host_merge_check``, sketch_commands ``_call_host_merge``,
  investigation_records ``_execute_merge_via_host``, and chat
  tools ``merge_nodes``;
- enricher media/evidence signing fails closed (raises, does
  not sign) when AUTH_SECRET is empty, in both the package and
  the ``enrichers/`` overlay copies, matching the API media
  route's ``_require_auth_secret``.

Run: python -m pytest tests/test_integration_fixes.py -q
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

# Env required at import time by flowsint-core (auth raises
# without AUTH_SECRET; postgre_db/celery read their URLs).
os.environ.setdefault("AUTH_SECRET", "test-secret-for-integration-tests")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DATABASE_URL", "sqlite://")

for _rel in (
    "flowsint-core/src",
    "flowsint-api",
    "flowsint-enrichers/src",
    "flowsint-types/src",
):
    _path = str(ROOT / _rel)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import pytest  # noqa: E402
from jose import jwt  # noqa: E402

from flowsint_core.core import auth as core_auth  # noqa: E402
from flowsint_core.core import host_merge_auth  # noqa: E402
from flowsint_core.core.services import (  # noqa: E402
    chat_tools,
    post_enrichment_review,
    sketch_commands_service,
)

PROFILE = SimpleNamespace(
    id=uuid.uuid4(), email="investigator@example.com"
)


def _decode(token: str) -> Dict[str, Any]:
    """Decode a minted token with the core auth secret."""
    return jwt.decode(
        token,
        core_auth.AUTH_SECRET,
        algorithms=[core_auth.ALGORITHM],
        options={"verify_aud": False},
    )


class _FakeResponse:
    """Minimal urlopen/httpx response double."""

    status_code = 200

    def __init__(self, payload: Dict[str, Any]) -> None:
        self._payload = payload

    def read(self) -> bytes:
        """Return the JSON payload bytes (urllib shape)."""
        return json.dumps(self._payload).encode()

    def json(self) -> Dict[str, Any]:
        """Return the payload dict (httpx shape)."""
        return self._payload

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _captured_request(call: Any) -> urllib.request.Request:
    """Extract the urllib Request from a mocked urlopen call."""
    return call.args[0]


def _request_body(request: urllib.request.Request) -> Dict[str, Any]:
    """Decode a urllib Request JSON body."""
    return json.loads(request.data.decode())


# ---------------------------------------------------------- minting


def test_mint_for_profile_subject_is_email() -> None:
    """Token subject is the profile email, purpose-scoped."""
    token = host_merge_auth.mint_merge_token_for_profile(PROFILE)
    assert token
    claims = _decode(token)
    assert claims["sub"] == PROFILE.email
    assert claims["purpose"] == "host_merge"
    assert claims["exp"] > 0


def test_mint_without_email_returns_none() -> None:
    """No email on the profile: no token, no header, loud log."""
    assert host_merge_auth.mint_merge_token_for_profile(None) is None
    assert (
        host_merge_auth.mint_merge_token_for_profile(
            SimpleNamespace(email="")
        )
        is None
    )
    assert host_merge_auth.host_merge_headers(None) == {}


def test_mint_includes_audience_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FLOWSINT_JWT_AUD, when set, becomes the aud claim."""
    monkeypatch.setenv("FLOWSINT_JWT_AUD", "flowsint-host")
    token = host_merge_auth.mint_merge_token_for_profile(PROFILE)
    assert token
    assert _decode(token)["aud"] == "flowsint-host"


def test_headers_carry_token() -> None:
    """host_merge_headers returns exactly the token header."""
    headers = host_merge_auth.host_merge_headers(PROFILE)
    assert set(headers) == {"X-Flowsint-Token"}
    assert _decode(headers["X-Flowsint-Token"])["sub"] == PROFILE.email


# ---------------------------------------------------------- callers


def test_post_enrichment_merge_check_sends_token_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Celery merge check: JWT header + legacy email in body."""
    monkeypatch.setenv("TPS_HOST_API_TOKEN", "host-bearer")
    with mock.patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse({"status": "ok"}),
    ) as urlopen:
        result = post_enrichment_review._host_merge_check(
            "sketch-1",
            "node-1",
            requester_email=PROFILE.email,
            requester_profile=PROFILE,
        )
    assert result == {"status": "ok"}
    request = _captured_request(urlopen.call_args)
    token = request.get_header("X-flowsint-token")
    assert token and _decode(token)["sub"] == PROFILE.email
    assert request.get_header("Authorization") == "Bearer host-bearer"
    body = _request_body(request)
    assert body["requester_email"] == PROFILE.email
    assert body["sketch_id"] == "sketch-1"


def test_sketch_commands_merge_sends_token_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolve-all merge call: JWT header + legacy email in body."""
    monkeypatch.setenv("TPS_HOST_API_TOKEN", "host-bearer")
    service = object.__new__(
        sketch_commands_service.SketchCommandsService
    )
    service._host_merge_caller = None
    with mock.patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse({"status": "ok", "flagged": []}),
    ) as urlopen:
        result = service._call_host_merge(
            "sketch-1",
            "node-1",
            requester_email=PROFILE.email,
            requester_profile=PROFILE,
        )
    assert result["status"] == "ok"
    request = _captured_request(urlopen.call_args)
    token = request.get_header("X-flowsint-token")
    assert token and _decode(token)["sub"] == PROFILE.email
    body = _request_body(request)
    assert body["requester_email"] == PROFILE.email
    assert body["propose_only"] is True


def test_investigation_records_merge_sends_token_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Approved-candidate host fallback: JWT header + email body."""
    from app.api.routes import investigation_records

    monkeypatch.setenv("TPS_HOST_API_TOKEN", "host-bearer")
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        sketch_id=uuid.uuid4(),
        node_a_uuid="a-uuid",
        node_b_uuid="b-uuid",
    )
    with mock.patch.object(
        investigation_records.httpx,
        "post",
        return_value=_FakeResponse({"status": "success"}),
    ) as post:
        result = investigation_records._execute_merge_via_host(
            candidate,
            requester_email=PROFILE.email,
            requester_profile=PROFILE,
        )
    assert result == {"status": "success"}
    kwargs = post.call_args.kwargs
    token = kwargs["headers"]["X-Flowsint-Token"]
    assert _decode(token)["sub"] == PROFILE.email
    assert kwargs["json"]["requester_email"] == PROFILE.email


def test_chat_merge_nodes_sends_token_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat merge_nodes: JWT for the chat user loaded from DB."""
    monkeypatch.setenv("TPS_HOST_API_TOKEN", "host-bearer")

    class _FakeQuery:
        """query(...).filter(...).first() -> PROFILE."""

        def filter(self, *args: Any) -> "_FakeQuery":
            """Return self for chaining."""
            return self

        def first(self) -> Any:
            """Return the acting user's profile."""
            return PROFILE

    fake_db = SimpleNamespace(query=lambda model: _FakeQuery())
    executor = chat_tools.ChatToolExecutor(
        fake_db, PROFILE.id, sketch_id=str(uuid.uuid4())
    )
    with mock.patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(
            {"status": "ok", "flagged": [], "reviewed": 0}
        ),
    ) as urlopen:
        result = executor.merge_nodes()
    assert result["status"] == "ok"
    request = _captured_request(urlopen.call_args)
    token = request.get_header("X-flowsint-token")
    assert token and _decode(token)["sub"] == PROFILE.email
    body = _request_body(request)
    assert body["requester_email"] == PROFILE.email
    assert body["propose_only"] is True


# ------------------------------------------------- enricher signing


def _load_overlay_module(name: str, rel: str) -> Any:
    """Load one enrichers/ overlay file by path."""
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_enricher_signing_fails_closed_on_empty_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty AUTH_SECRET: both enrichers raise, never sign."""
    from flowsint_enrichers.location import location_to_imagery
    from flowsint_enrichers.website import website_to_evidence

    overlay_imagery = _load_overlay_module(
        "overlay_location_to_imagery",
        "enrichers/location/location_to_imagery.py",
    )
    overlay_evidence = _load_overlay_module(
        "overlay_website_to_evidence",
        "enrichers/website/website_to_evidence.py",
    )
    monkeypatch.setenv("AUTH_SECRET", "")
    for module, func, args in (
        (location_to_imagery, "media_signature", ("s", "l", "f.png")),
        (overlay_imagery, "media_signature", ("s", "l", "f.png")),
        (website_to_evidence, "evidence_signature", ("s", "n", "f.html")),
        (overlay_evidence, "evidence_signature", ("s", "n", "f.html")),
    ):
        with pytest.raises(RuntimeError, match="AUTH_SECRET"):
            getattr(module, func)(*args)
    # Unset behaves the same as empty.
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="AUTH_SECRET"):
        location_to_imagery.media_signature("s", "l", "f.png")


def test_enricher_signing_with_secret_is_stable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a secret, package and overlay signatures agree."""
    from flowsint_enrichers.location import location_to_imagery
    from flowsint_enrichers.website import website_to_evidence

    overlay_imagery = _load_overlay_module(
        "overlay_location_to_imagery_ok",
        "enrichers/location/location_to_imagery.py",
    )
    monkeypatch.setenv("AUTH_SECRET", "signing-secret")
    sig = location_to_imagery.media_signature("s", "l", "f.png")
    assert len(sig) == 32
    assert sig == overlay_imagery.media_signature("s", "l", "f.png")
    assert len(
        website_to_evidence.evidence_signature("s", "n", "f.html")
    ) == 32
