"""Caller-JWT minting for host-API merge endpoints.

The hardened host API (``host-api/tps_host_api.py``) no longer
accepts a caller-supplied ``requester_email`` and mints a token
for that arbitrary subject; merge endpoints require the caller's
own Flowsint JWT in the ``X-Flowsint-Token`` header and pass it
through to the Flowsint API unchanged.

Callers inside this codebase therefore mint a short-lived token
for an identity they have already authenticated or loaded from
the database -- never for an email taken from request input:

- API routes pass ``current_user`` (the ``Profile`` resolved by
  ``get_current_user`` from the request's bearer token).
- Celery-side services pass the job-owner / acting-user
  ``Profile`` row loaded by id from Postgres.

The token subject convention matches login tokens
(``auth_service.authenticate``) and ``app.api.deps``:
``sub`` is the profile email. The host validates structure,
``alg == HS256``, an unexpired ``exp``, the ``aud`` claim when
``FLOWSINT_JWT_AUD`` is configured on the host, and the HS256
signature when it has ``AUTH_SECRET``; the Flowsint API then
re-verifies the same token on every request the host makes with
it, so sketch access is still enforced API-side.

``requester_email`` stays in merge request bodies during the
host-API swap window only: the old host ignores the header and
uses the email, the new host ignores the email and uses the
header. Remove the email field once the new host is live
everywhere.
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Merge calls can run for minutes (host timeouts are 300-600s and
#: the host reuses the token against the API throughout), so the
#: token must outlive one call -- but stay far shorter than a
#: login token (60h) since it is a scoped service credential.
MERGE_TOKEN_TTL = timedelta(minutes=30)


def mint_merge_token_for_profile(profile: Any) -> Optional[str]:
    """Mint a short-lived merge JWT for a database profile.

    Args:
        profile: A ``Profile`` row (or profile-like object with an
            ``email`` attribute) that the caller authenticated or
            loaded from the database by id. Never construct this
            from request input: the whole point is that the
            subject identity is not caller-chosen.

    Returns:
        The encoded JWT, or ``None`` when the profile has no
        email or minting is not configured (``AUTH_SECRET``
        unset). ``None`` is logged loudly: against the new host
        the merge call will fail with a clear 401 instead of
        silently impersonating anyone, and against the old host
        the legacy ``requester_email`` body field still applies
        during the swap window.
    """
    email = str(getattr(profile, "email", "") or "").strip()
    if not email:
        logger.warning(
            "host merge token not minted: profile has no email; "
            "new host API will reject the merge call"
        )
        return None
    try:
        # Lazy import: flowsint_core.core.auth raises at import
        # time when AUTH_SECRET is unset, and importing this
        # module must not break Celery/API startup or tests in
        # environments without the secret.
        from .auth import create_access_token
    except Exception as exc:  # noqa: BLE001 - surfaced via log
        logger.warning(
            "host merge token not minted for %s: %s; new host API "
            "will reject the merge call until AUTH_SECRET is set "
            "in this process environment",
            email,
            exc,
        )
        return None
    claims: dict[str, Any] = {"sub": email, "purpose": "host_merge"}
    audience = os.environ.get("FLOWSINT_JWT_AUD", "").strip()
    if audience:
        claims["aud"] = audience
    return create_access_token(claims, expires_delta=MERGE_TOKEN_TTL)


def host_merge_headers(profile: Any) -> dict[str, str]:
    """Build the ``X-Flowsint-Token`` header for a merge call.

    Args:
        profile: Authenticated / database-loaded profile, as in
            :func:`mint_merge_token_for_profile`.

    Returns:
        ``{"X-Flowsint-Token": <jwt>}``, or an empty dict when no
        token could be minted (see that function for why).
    """
    token = mint_merge_token_for_profile(profile)
    return {"X-Flowsint-Token": token} if token else {}
