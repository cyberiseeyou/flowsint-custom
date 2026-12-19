"""Input validation and authentication helpers for the Flowsint host API.

Every value that reaches a CLI argument, a filesystem path, or a
scraper entry point passes through an allowlist validator here.
Validators raise :class:`ValidationError` and never return a
"cleaned up" version of a suspicious value: a target that starts
with ``-`` (option injection), ``/`` or ``\\`` (path injection), or
contains ``..`` / control characters / shell metacharacters is
rejected outright rather than rewritten into something else.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import re
import time
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlparse


class ValidationError(ValueError):
    """Raised when a caller-supplied value fails allowlist validation."""


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{0,63}"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
_PHONE_RE = re.compile(r"^\+?[0-9][0-9 ().-]{5,19}$")
_NAME_RE = re.compile(r"^[^\W\d_][\w .'-]{0,79}$", re.UNICODE)
_CASE_NUMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{2,39}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
# Neo4j elementId shape: "<db>:<uuid>:<internal id>", e.g.
# "4:758db782-1234-5678-9abc-def012345678:1230". This is the anchor
# form every /trigger-merge caller sends (graph node.id) and the
# form entity_resolution.resolve_sketch keys on. It is accepted
# ONLY for node_id (see validate_node_id); every other identifier
# field keeps the colon-free _ID_RE above.
_ELEMENT_ID_RE = re.compile(
    r"^\d{1,10}:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}:\d{1,19}$"
)
# Free-text fields (addresses, search names) may contain spaces and a
# small punctuation set, but never shell/path metacharacters.
_FREETEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ,.#'/-]{0,199}$")


def _reject_dangerous(value: str, field: str) -> str:
    """Reject option/path injection shapes common to every target type.

    Args:
        value: Already-stripped caller value.
        field: Field name used in the error message.

    Returns:
        The value unchanged when it passes.

    Raises:
        ValidationError: On empty input, a leading ``-``/``/``/``\\``,
            ``..``, control characters, or NUL bytes.
    """
    if not value:
        raise ValidationError(f"{field} is required")
    if value[0] in "-/\\":
        raise ValidationError(f"{field} must not start with {value[0]!r}")
    if ".." in value or "\\" in value:
        raise ValidationError(f"{field} contains a forbidden sequence")
    if _CONTROL_RE.search(value):
        raise ValidationError(f"{field} contains control characters")
    return value


def _as_stripped_str(value: Any, field: str) -> str:
    """Coerce a JSON value to a stripped string or raise.

    Args:
        value: Raw JSON value from the request body.
        field: Field name used in the error message.

    Returns:
        The stripped string.

    Raises:
        ValidationError: When the value is not a string.
    """
    if value is None:
        raise ValidationError(f"{field} is required")
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    return value.strip()


def validate_username(value: Any, field: str = "username") -> str:
    """Validate a username target for CLI username-search tools.

    Args:
        value: Raw username from the request body.
        field: Field name used in error messages.

    Returns:
        The validated username.

    Raises:
        ValidationError: When the username is outside the allowlist
            (letters, digits, dot, underscore, hyphen; no leading
            punctuation, no ``..``, max 64 chars).
    """
    username = _reject_dangerous(_as_stripped_str(value, field), field)
    if not _USERNAME_RE.match(username) or username.endswith("."):
        raise ValidationError(f"{field} is not a valid username")
    return username


def validate_email(value: Any, field: str = "email") -> str:
    """Validate an email target.

    Args:
        value: Raw email from the request body.
        field: Field name used in error messages.

    Returns:
        The validated email, lowercased domain preserved as supplied
        apart from stripping.

    Raises:
        ValidationError: When the email is outside the allowlist.
    """
    email = _reject_dangerous(_as_stripped_str(value, field), field)
    if len(email) > 254 or not _EMAIL_RE.match(email):
        raise ValidationError(f"{field} is not a valid email address")
    return email


def validate_phone(value: Any, field: str = "phone") -> str:
    """Validate a phone target (7-15 digits, optional leading ``+``).

    Args:
        value: Raw phone from the request body.
        field: Field name used in error messages.

    Returns:
        The validated phone string as supplied.

    Raises:
        ValidationError: When the phone is outside the allowlist.
    """
    phone = _reject_dangerous(_as_stripped_str(value, field), field)
    digits = re.sub(r"\D", "", phone)
    if not _PHONE_RE.match(phone) or not 7 <= len(digits) <= 15:
        raise ValidationError(f"{field} is not a valid phone number")
    return phone


def validate_person_name(value: Any, field: str) -> str:
    """Validate a first/last/middle name for people-search endpoints.

    Args:
        value: Raw name from the request body.
        field: Field name used in error messages.

    Returns:
        The validated name.

    Raises:
        ValidationError: When the name contains characters outside
            letters, spaces, hyphens, apostrophes, and periods.
    """
    name = _reject_dangerous(_as_stripped_str(value, field), field)
    if not _NAME_RE.match(name):
        raise ValidationError(f"{field} is not a valid name")
    return name


def validate_freetext(value: Any, field: str, *, max_len: int = 200) -> str:
    """Validate a bounded free-text field such as a street address.

    Args:
        value: Raw text from the request body.
        field: Field name used in error messages.
        max_len: Maximum accepted length.

    Returns:
        The validated text.

    Raises:
        ValidationError: On shell/path metacharacters or excess length.
    """
    text = _reject_dangerous(_as_stripped_str(value, field), field)
    if len(text) > max_len or not _FREETEXT_RE.match(text):
        raise ValidationError(f"{field} contains forbidden characters")
    return text


def validate_case_number(value: Any, field: str = "case_number") -> str:
    """Validate a court case number (alphanumerics and hyphens).

    Args:
        value: Raw case number from the request body.
        field: Field name used in error messages.

    Returns:
        The validated case number.

    Raises:
        ValidationError: When outside the allowlist.
    """
    case = _reject_dangerous(_as_stripped_str(value, field), field)
    if not _CASE_NUMBER_RE.match(case):
        raise ValidationError(f"{field} is not a valid case number")
    return case


def validate_id(value: Any, field: str) -> str:
    """Validate a colon-free identifier (UUID / record key shape).

    Args:
        value: Raw identifier from the request body.
        field: Field name used in error messages.

    Returns:
        The validated identifier.

    Raises:
        ValidationError: When outside the allowlist.
    """
    ident = _reject_dangerous(_as_stripped_str(value, field), field)
    if not _ID_RE.match(ident):
        raise ValidationError(f"{field} is not a valid identifier")
    return ident


def validate_node_id(value: Any, field: str = "node_id") -> str:
    """Validate a graph node anchor id for /trigger-merge.

    Accepts the two forms callers legitimately hold: a Neo4j
    elementId (``4:<uuid>:1230`` — what resolve-all, the merge
    enricher, post-enrichment checks, and the chat tool all pass
    from ``node.id``, and what ``entity_resolution`` anchors on)
    or a plain node UUID. The elementId pattern is strict
    (numeric db id, canonical UUID, numeric internal id) and is
    scoped to this field only; no other identifier field gains
    colon acceptance.

    Args:
        value: Raw node_id from the request body.
        field: Field name used in error messages.

    Returns:
        The validated node identifier, unchanged.

    Raises:
        ValidationError: When neither shape matches.
    """
    ident = _reject_dangerous(_as_stripped_str(value, field), field)
    if _ID_RE.match(ident) or _ELEMENT_ID_RE.match(ident):
        return ident
    raise ValidationError(f"{field} is not a valid identifier")


def validate_url(value: Any, field: str = "url") -> str:
    """Validate an http(s) URL with no embedded credentials.

    Args:
        value: Raw URL from the request body.
        field: Field name used in error messages.

    Returns:
        The validated URL.

    Raises:
        ValidationError: On non-http(s) schemes, missing host,
            userinfo, whitespace, or control characters.
    """
    url = _as_stripped_str(value, field)
    if not url or len(url) > 2048 or _CONTROL_RE.search(url) or " " in url:
        raise ValidationError(f"{field} is not a valid URL")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValidationError(f"{field} must be an http(s) URL with a host")
    if parsed.username or parsed.password:
        raise ValidationError(f"{field} must not embed credentials")
    return url


def validate_target(value: Any, mode: str) -> str:
    """Validate a Blackbird-style target according to its mode.

    Args:
        value: Raw target from the request body.
        mode: ``"username"`` or ``"email"``.

    Returns:
        The validated target.

    Raises:
        ValidationError: On an unknown mode or invalid target.
    """
    if mode == "email":
        return validate_email(value, "email")
    if mode == "username":
        return validate_username(value, "username")
    raise ValidationError("mode must be 'username' or 'email'")


def safe_child_path(base_dir: Path, *parts: str) -> Path:
    """Build a path strictly inside ``base_dir`` or raise.

    Each part must be a single path component: no separators, no
    ``..``, no absolute paths. The resolved result is verified to
    stay inside the resolved base directory (symlink-safe).

    Args:
        base_dir: Directory the result must live under.
        *parts: Single-component path pieces.

    Returns:
        The contained path (not necessarily existing).

    Raises:
        ValidationError: When any part could escape ``base_dir``.
    """
    if not parts:
        raise ValidationError("path component is required")
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or "/" in part
            or "\\" in part
            or "\x00" in part
            or Path(part).is_absolute()
        ):
            raise ValidationError(f"unsafe path component: {part!r}")
    base = Path(base_dir).resolve()
    candidate = base.joinpath(*parts)
    resolved = candidate.resolve()
    if resolved != base and base not in resolved.parents:
        raise ValidationError("path escapes its base directory")
    return candidate


def safe_report_path(
    base_dir: Path,
    target: str,
    *,
    prefix: str = "",
    suffix: str = ".json",
) -> Path:
    """Build a tool report path from a validated target.

    The filename is ``{prefix}{target}{suffix}`` where ``target``
    must already have passed :func:`validate_username` or
    :func:`validate_email`; it is re-checked here so a raw caller
    value can never become a path traversal.

    Args:
        base_dir: Directory the report must live in.
        target: Validated username/email the tool names reports after.
        prefix: Fixed filename prefix (e.g. ``"report_"``).
        suffix: Fixed filename suffix (e.g. ``"_simple.json"``).

    Returns:
        The contained report path.

    Raises:
        ValidationError: When the target or affixes are unsafe.
    """
    _reject_dangerous(target, "target")
    if "/" in target or "\\" in target or _CONTROL_RE.search(target):
        raise ValidationError("target is not safe for a report path")
    for affix in (prefix, suffix):
        if "/" in affix or "\\" in affix or ".." in affix:
            raise ValidationError("unsafe report filename affix")
    return safe_child_path(base_dir, f"{prefix}{target}{suffix}")


def check_bearer(authorization: Optional[str], expected_token: str) -> bool:
    """Constant-time check of an ``Authorization: Bearer`` header.

    Fails closed: an empty configured token never authorizes.

    Args:
        authorization: Raw Authorization header value, if any.
        expected_token: Configured TPS_HOST_API_TOKEN value.

    Returns:
        True only for an exact bearer-token match.
    """
    if not expected_token or not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    return hmac.compare_digest(token.strip(), expected_token)


def parse_allow_networks(raw: str) -> list:
    """Parse a comma-separated CIDR allowlist, skipping invalid entries.

    Args:
        raw: TPS_HOST_API_ALLOW value.

    Returns:
        List of ``ipaddress`` network objects.
    """
    networks = []
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
    return networks


def source_allowed(address: Optional[str], networks: Iterable) -> bool:
    """Return True when ``address`` is inside an allowed network.

    Args:
        address: Client IP address string.
        networks: Allowed networks from :func:`parse_allow_networks`.

    Returns:
        True when allowed; False for unparseable addresses.
    """
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return False
    return any(ip in network for network in networks)


def _b64url_decode(segment: str) -> bytes:
    """Decode one base64url JWT segment.

    Args:
        segment: The encoded segment.

    Returns:
        Decoded bytes.

    Raises:
        ValidationError: When the segment is not valid base64url.
    """
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValidationError("malformed JWT encoding") from exc


def validate_caller_jwt(
    token: Optional[str],
    *,
    secret: Optional[str] = None,
    expected_audience: Optional[str] = None,
    now: Optional[float] = None,
) -> dict:
    """Validate a caller-supplied Flowsint JWT for pass-through use.

    The host API never mints tokens. For merge endpoints the caller
    supplies its own scoped JWT (``X-Flowsint-Token``); this checks
    structure, ``alg == HS256``, a required unexpired ``exp``, the
    ``aud`` claim when an expected audience is configured, and the
    HS256 signature when the shared secret is available to the host
    process (``AUTH_SECRET`` in its environment). Without a secret
    the signature cannot be checked here, but the Flowsint API
    still verifies it on every request the token is passed to, so a
    forged token gains nothing.

    Args:
        token: Raw JWT from the X-Flowsint-Token header.
        secret: Optional HS256 shared secret for signature checks.
        expected_audience: Optional required ``aud`` value.
        now: Optional epoch seconds override (tests).

    Returns:
        The decoded claims dict.

    Raises:
        ValidationError: On any structural, expiry, audience, or
            signature failure.
    """
    if not token or not isinstance(token, str):
        raise ValidationError("X-Flowsint-Token header is required")
    token = token.strip()
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise ValidationError("X-Flowsint-Token is not a JWT")
    try:
        header = json.loads(_b64url_decode(parts[0]))
        claims = json.loads(_b64url_decode(parts[1]))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValidationError("malformed JWT JSON") from exc
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValidationError("JWT alg must be HS256")
    if not isinstance(claims, dict):
        raise ValidationError("JWT claims must be an object")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        raise ValidationError("JWT exp claim is required")
    current = time.time() if now is None else now
    if float(exp) <= current:
        raise ValidationError("JWT is expired")
    if expected_audience:
        aud = claims.get("aud")
        audiences = aud if isinstance(aud, list) else [aud]
        if expected_audience not in audiences:
            raise ValidationError("JWT audience does not match")
    if secret:
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        expected_sig = hmac.new(
            secret.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        actual_sig = _b64url_decode(parts[2])
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise ValidationError("JWT signature verification failed")
    return claims
