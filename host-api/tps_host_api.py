"""Hardened Flowsint host API (Kali-local), FastAPI implementation.

Replacement for the previous stdlib host API that lived outside the
flowsint repo. Endpoint names and JSON request/response shapes match
the contracts the Flowsint enrichers already call; the hardening
changes are:

* Auth: every POST requires ``Authorization: Bearer
  $TPS_HOST_API_TOKEN`` (fail closed when unset), source-network
  allowlist, per-source rate limit, and a request-size cap.
* No impersonation: the old service minted Flowsint JWTs for an
  arbitrary caller-supplied ``requester_email``. That is gone. Merge
  endpoints require the caller to supply its own scoped Flowsint
  JWT in ``X-Flowsint-Token``; it is validated (structure, HS256,
  exp, audience when configured, signature when ``AUTH_SECRET`` is
  in this process's environment) and passed through unchanged.
* Input validation: usernames, emails, phones, names, case numbers,
  ids, and URLs pass allowlist validators (see security.py) before
  reaching any CLI argument, path, or scraper. Leading ``-``/``/``/
  ``\\`` and ``..`` are rejected, never rewritten.
* CLI tools run with argument lists (``shell=False``), ``--``
  before positional targets where the tool's parser supports it,
  timeouts, per-request TemporaryDirectory working dirs, a
  secret-scrubbed child environment, and report paths built by
  ``safe_report_path``.
* Per-resource locks (see locks.py): Chrome/CDP work serializes on
  the Chrome lock, Blackbird on its own lock, stateless CLI/HTTP
  work takes no resource lock.
* Browser/scraper endpoints delegate to the ``scrapers/`` modules
  in this repo. When a module is not importable in the deployment
  environment the endpoint returns an explicit 501 with the reason
  instead of a fabricated empty result.

Run (from the repo root, after ``pip install -r
host-api/requirements.txt``)::

    TPS_HOST_API_TOKEN=... uvicorn --app-dir host-api \
        tps_host_api:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

try:  # Package-style import (tests load host-api as a package dir).
    from .locks import LockBusyError, RateLimiter, ResourceLocks, lock_for_endpoint
    from .security import (
        ValidationError,
        check_bearer,
        parse_allow_networks,
        safe_child_path,
        safe_report_path,
        source_allowed,
        validate_case_number,
        validate_email,
        validate_freetext,
        validate_id,
        validate_node_id,
        validate_person_name,
        validate_phone,
        validate_target,
        validate_url,
        validate_username,
        validate_caller_jwt,
    )
except ImportError:  # Script/app-dir import (uvicorn --app-dir host-api).
    from locks import LockBusyError, RateLimiter, ResourceLocks, lock_for_endpoint
    from security import (
        ValidationError,
        check_bearer,
        parse_allow_networks,
        safe_child_path,
        safe_report_path,
        source_allowed,
        validate_case_number,
        validate_email,
        validate_freetext,
        validate_id,
        validate_node_id,
        validate_person_name,
        validate_phone,
        validate_target,
        validate_url,
        validate_username,
        validate_caller_jwt,
    )

logger = logging.getLogger("osint_host_api")

HOST = os.environ.get("TPS_HOST_API_HOST", "0.0.0.0")
PORT = int(os.environ.get("TPS_HOST_API_PORT", "8000"))
MAX_REQUEST_BYTES = int(os.environ.get("TPS_HOST_API_MAX_REQUEST_BYTES", "1048576"))
FLOWSINT_API_BASE = os.environ.get("FLOWSINT_API_BASE", "http://127.0.0.1:5001/api")
LOCK_TIMEOUT = float(os.environ.get("TPS_HOST_API_LOCK_TIMEOUT", "240"))

_LOCKS = ResourceLocks(
    max_concurrent=int(os.environ.get("TPS_HOST_API_MAX_CONCURRENT", "4"))
)
_RATE = RateLimiter(
    per_minute=int(os.environ.get("TPS_HOST_API_RATE_PER_MINUTE", "120")),
    burst=int(os.environ.get("TPS_HOST_API_RATE_BURST", "30")),
)
_ALLOW_NETWORKS = parse_allow_networks(
    os.environ.get(
        "TPS_HOST_API_ALLOW", "127.0.0.0/8,172.16.0.0/12,100.64.0.0/10"
    )
)

# Child CLI tools must never inherit host/API secrets.
_SECRET_ENV_KEYS = (
    "TPS_HOST_API_TOKEN",
    "AUTH_SECRET",
    "FLOWSINT_AUTH_SECRET",
    "FLOWSINT_SERVICE_PASSWORD",
)


class DelegateUnavailable(RuntimeError):
    """A scraper module needed by an endpoint is not importable."""


class MergeAuthError(RuntimeError):
    """Merge endpoint called without a valid caller Flowsint JWT."""


def _host_token() -> str:
    """Return the configured bearer token (read per request).

    Returns:
        TPS_HOST_API_TOKEN value, or "" when unset (fail closed).
    """
    return os.environ.get("TPS_HOST_API_TOKEN", "").strip()


def _repo_scrapers_dir() -> Path:
    """Return the in-repo ``scrapers/`` directory."""
    return Path(__file__).resolve().parent.parent / "scrapers"


def _scrapers_dir() -> Path:
    """Return the directory holding the repo ``scrapers/`` modules.

    Returns:
        ``$TPS_HOST_API_SCRAPERS_DIR`` or ``<repo>/scrapers``.
    """
    override = os.environ.get("TPS_HOST_API_SCRAPERS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _repo_scrapers_dir()


def _import_scraper(module_name: str) -> Any:
    """Import a scraper module from the repo scrapers directory.

    Args:
        module_name: Bare module name, e.g. ``"thatsthem"``.

    Returns:
        The imported module.

    Raises:
        DelegateUnavailable: When the module cannot be imported in
            this environment (missing file or missing dependency),
            so the endpoint can answer an explicit 501.
    """
    primary = _scrapers_dir()
    repo = _repo_scrapers_dir()
    dirs = [primary]
    if (
        repo != primary
        and not (primary / f"{module_name}.py").exists()
        and (repo / f"{module_name}.py").exists()
    ):
        # Module exists only in the repo (e.g. indiana_voter.py
        # while the live override dir is tps_project). Repo dir is
        # a fallback only: primary stays first on sys.path so
        # diverged live copies (chrome_cdp, tps) keep winning.
        dirs.append(repo)
    for directory in dirs:
        if str(directory) in sys.path:
            sys.path.remove(str(directory))
    for directory in reversed(dirs):
        sys.path.insert(0, str(directory))
    try:
        return importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 - surfaced as 501 reason
        raise DelegateUnavailable(
            f"scraper module {module_name!r} unavailable: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Shared body helpers (shapes preserved from the previous contract)
# ---------------------------------------------------------------------------

def _opt_int(value: Any) -> Optional[int]:
    """Coerce a JSON value to int when possible.

    Args:
        value: Raw JSON value.

    Returns:
        The int, or None when absent/unparseable.
    """
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _opt_bool(value: Any, default: bool) -> bool:
    """Coerce a JSON value to bool with string tolerance.

    Args:
        value: Raw JSON value.
        default: Value used when the field is absent.

    Returns:
        The boolean interpretation.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


def _known_identifiers(body: Dict[str, Any]) -> Dict[str, Any]:
    """Extract known full/partial identifiers for verify scoring.

    Args:
        body: Request body.

    Returns:
        Dict with known_phones/known_emails/known_partial_* lists.
    """
    def _str_list(key: str) -> List[str]:
        value = body.get(key)
        return [str(v) for v in value if v] if isinstance(value, list) else []

    def _dict_list(key: str) -> List[Dict[str, Any]]:
        value = body.get(key)
        if isinstance(value, list):
            return [v for v in value if isinstance(v, dict)]
        return []

    return {
        "known_phones": _str_list("known_phones"),
        "known_emails": _str_list("known_emails"),
        "known_partial_phones": _dict_list("known_partial_phones"),
        "known_partial_emails": _dict_list("known_partial_emails"),
    }


def _direct_url(body: Dict[str, Any]) -> Optional[str]:
    """Return the validated stored record URL for direct-fetch, if any.

    Args:
        body: Request body (``direct_url``, legacy ``detail_url``).

    Returns:
        Validated http(s) URL or None.

    Raises:
        ValidationError: When a supplied URL is not http(s).
    """
    value = body.get("direct_url") or body.get("detail_url")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return validate_url(value, "direct_url")


def _subject_facts(body: Dict[str, Any]) -> Dict[str, Any]:
    """Return subject facts for the person-verification gate.

    Args:
        body: Request body; uses ``subject_facts`` when present,
            otherwise builds facts from legacy fields.

    Returns:
        Subject-facts dict.
    """
    facts = body.get("subject_facts")
    if isinstance(facts, dict) and facts:
        return facts
    known = _known_identifiers(body)
    return {
        "first": str(body.get("first") or ""),
        "last": str(body.get("last") or ""),
        "age": _opt_int(body.get("age")),
        "birth_year": _opt_int(body.get("birth_year")),
        "cities": [str(body["city"])] if body.get("city") else [],
        "states": [str(body["state"])] if body.get("state") else [],
        "phones": known["known_phones"],
        "emails": known["known_emails"],
        "partial_phones": known["known_partial_phones"],
        "partial_emails": known["known_partial_emails"],
    }


def _person_args(body: Dict[str, Any]) -> Dict[str, Any]:
    """Extract and validate shared first/last/age/city/state args.

    Args:
        body: Request body.

    Returns:
        Dict with first, last, age, city, state.

    Raises:
        ValidationError: When first/last are missing or invalid.
    """
    first = validate_person_name(body.get("first"), "first")
    last = validate_person_name(body.get("last"), "last")
    city = body.get("city")
    state = body.get("state")
    return {
        "first": first,
        "last": last,
        "age": _opt_int(body.get("age")),
        "city": validate_freetext(city, "city") if city else None,
        "state": validate_freetext(state, "state") if state else None,
    }


def _aliases(body: Dict[str, Any]) -> List[str]:
    """Extract a bounded list of alias names from the body.

    Args:
        body: Request body.

    Returns:
        Up to 20 alias strings.
    """
    raw = body.get("aliases")
    if not isinstance(raw, list):
        return []
    return [str(a) for a in raw if a][:20]


def _site_from_url(url: str) -> str:
    """Derive a human-readable site name from a profile URL.

    Args:
        url: Profile URL returned by a CLI tool.

    Returns:
        Hostname without a leading ``www.``, or the URL itself.
    """
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else (host or url)


# ---------------------------------------------------------------------------
# CLI runners (Sherlock / Holehe / Maigret / Tookie / PhoneInfoga / Blackbird)
# ---------------------------------------------------------------------------

def _child_env() -> Dict[str, str]:
    """Build a secret-scrubbed environment for CLI subprocesses.

    Returns:
        Copy of the process environment minus host/API secrets.
    """
    env = dict(os.environ)
    for key in _SECRET_ENV_KEYS:
        env.pop(key, None)
    return env


def _run_cli(
    argv: List[str], *, timeout: int, cwd: Optional[str] = None
) -> Tuple[Optional[subprocess.CompletedProcess], Optional[str]]:
    """Run a CLI tool with an argument list and a hard timeout.

    Args:
        argv: Full argument list; argv[0] is the executable. Caller
            values inside must already be validated.
        timeout: Seconds before the process is killed.
        cwd: Working directory (a TemporaryDirectory for stateless
            tools).

    Returns:
        ``(completed_process, None)`` or ``(None, error_message)``
        for timeout / not-installed.
    """
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            shell=False,
            env=_child_env(),
        )
        return proc, None
    except subprocess.TimeoutExpired:
        return None, f"{Path(argv[0]).name} timed out"
    except FileNotFoundError:
        return None, f"{Path(argv[0]).name} not installed"


def _cli_error(proc: subprocess.CompletedProcess, tool: str) -> str:
    """Summarize a failed CLI run for the error field.

    Args:
        proc: Completed process with a nonzero return code.
        tool: Tool name for the fallback message.

    Returns:
        Last 300 chars of stderr/stdout, or ``"<tool> failed"``.
    """
    err = (proc.stderr or proc.stdout or "").strip()[-300:]
    return err or f"{tool} failed"


def run_sherlock(username: str) -> Dict[str, Any]:
    """Search a username with Sherlock.

    Args:
        username: Validated username.

    Returns:
        ``{"found": [{"site", "url"}], "count", "error"}``.
    """
    binary = os.environ.get("SHERLOCK_BIN", "sherlock")
    with tempfile.TemporaryDirectory(prefix="sherlock_") as tmp:
        out_path = safe_child_path(Path(tmp), "out")
        proc, error = _run_cli(
            [binary, "--csv", "--timeout", "10",
             "--output", str(out_path), "--", username],
            timeout=180, cwd=tmp,
        )
        if proc is None:
            return {"found": [], "count": 0, "error": error}
        try:
            text = out_path.read_text(errors="replace")
        except FileNotFoundError:
            text = ""
        found = [
            {"site": _site_from_url(url), "url": url}
            for url in (line.strip() for line in text.splitlines())
            if url.startswith("http")
        ]
        if proc.returncode != 0 and not found:
            return {"found": [], "count": 0,
                    "error": _cli_error(proc, "sherlock")}
        return {"found": found, "count": len(found), "error": None}


def run_holehe(email: str) -> Dict[str, Any]:
    """Check an email with Holehe.

    Args:
        email: Validated email address.

    Returns:
        ``{"registered": [{"site"}], "count", "error"}``.
    """
    binary = os.environ.get("HOLEHE_BIN", "holehe")
    proc, error = _run_cli(
        [binary, "--only-used", "--no-color", "--", email], timeout=120
    )
    if proc is None:
        return {"registered": [], "count": 0, "error": error}
    registered = []
    for line in (proc.stdout or "").splitlines():
        match = re.match(r"\[\+\]\s+(\S+)", line.strip())
        if match and "." in match.group(1):
            registered.append({"site": match.group(1)})
    if proc.returncode != 0 and not registered:
        return {"registered": [], "count": 0,
                "error": _cli_error(proc, "holehe")}
    return {"registered": registered, "count": len(registered), "error": None}


def run_maigret(username: str) -> Dict[str, Any]:
    """Search a username with Maigret; only Claimed accounts return.

    Args:
        username: Validated username.

    Returns:
        ``{"found": [{"site", "url", "ids"}], "count", "error"}``.
    """
    binary = os.environ.get("MAIGRET_BIN", "maigret")
    with tempfile.TemporaryDirectory(prefix="maigret_") as tmp:
        proc, error = _run_cli(
            [binary, "--json", "simple", "--no-autoupdate",
             "--timeout", "10", "--", username],
            timeout=300, cwd=tmp,
        )
        if proc is None:
            return {"found": [], "count": 0, "error": error}
        report = safe_report_path(
            Path(tmp) / "reports", username,
            prefix="report_", suffix="_simple.json",
        )
        try:
            data = json.loads(report.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        found: List[Dict[str, Any]] = []
        for site_name, entry in (data or {}).items():
            status = (entry or {}).get("status") or {}
            if status.get("status") != "Claimed":
                continue
            ids = status.get("ids") or {}
            if not isinstance(ids, dict):
                ids = {}
            found.append({
                "site": site_name,
                "url": (entry or {}).get("url_user") or status.get("url") or "",
                "ids": {k: str(v) for k, v in ids.items()
                        if v not in (None, "")},
            })
        if proc.returncode != 0 and not found:
            return {"found": [], "count": 0,
                    "error": _cli_error(proc, "maigret")}
        return {"found": found, "count": len(found), "error": None}


def run_tookie(username: str) -> Dict[str, Any]:
    """Search a username with Tookie-OSINT (brib.py, JSON output).

    Requires TOOKIE_SCRIPT (path to brib.py) in the deployment
    environment; the tool is not vendored in this repo.

    Args:
        username: Validated username.

    Returns:
        ``{"found": [{"site", "url"}], "count", "error"}``.
    """
    script = os.environ.get("TOOKIE_SCRIPT", "").strip()
    if not script:
        return {"found": [], "count": 0,
                "error": "tookie not configured (TOOKIE_SCRIPT unset)"}
    python = os.environ.get("TOOKIE_PYTHON", sys.executable)
    with tempfile.TemporaryDirectory(prefix="tookie_") as tmp:
        proc, error = _run_cli(
            [python, script, "-u", username, "-o", "json", "-t", "10"],
            timeout=180, cwd=tmp,
        )
        if proc is None:
            return {"found": [], "count": 0, "error": error}
        out_file = safe_report_path(Path(tmp), username, suffix=".json")
        try:
            data = json.loads(out_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = []
        found = []
        for item in data or []:
            if isinstance(item, dict) and item.get("found"):
                url = str(item.get("url") or "")
                if url.startswith("http"):
                    found.append({"site": _site_from_url(url), "url": url})
        if proc.returncode != 0 and not found:
            return {"found": [], "count": 0,
                    "error": _cli_error(proc, "tookie")}
        return {"found": found, "count": len(found), "error": None}


def run_phoneinfoga(phone: str) -> Dict[str, Any]:
    """Scan a phone with PhoneInfoga's local scanner only.

    The googlesearch scanner only emits search links, so it is
    disabled; the local section (country/E164/formats) is parsed.
    Bare 10-digit US numbers get a +1 prefix so libphonenumber
    does not misread the area code as a country code.

    Args:
        phone: Validated phone string.

    Returns:
        ``{"phone", "country", "e164", "local", "international",
        "error"}``.
    """
    binary = os.environ.get("PHONEINFOGA_BIN", "phoneinfoga")
    digits = re.sub(r"[^\d+]", "", phone)
    if re.fullmatch(r"\d{10}", digits):
        digits = "+1" + digits
    elif not digits.startswith("+"):
        digits = "+" + digits
    result: Dict[str, Any] = {
        "phone": phone, "country": None, "e164": None,
        "local": None, "international": None, "error": None,
    }
    proc, error = _run_cli(
        [binary, "scan", "-n", digits, "-D", "googlesearch"], timeout=120
    )
    if proc is None:
        result["error"] = error
        return result
    in_local = False
    for line in (proc.stdout or "").splitlines():
        if line.startswith("Results for local"):
            in_local = True
            continue
        if line.startswith("Results for"):
            in_local = False
        if not in_local:
            continue
        match = re.match(
            r"\s*(Country|E164|Local|International|Raw local):\s*(.+)", line
        )
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2).strip()
        if key in ("country", "e164", "local", "international"):
            result[key] = value
    if proc.returncode != 0 and not result["country"]:
        result["error"] = _cli_error(proc, "phoneinfoga")
    return result


def run_blackbird(target: str, mode: str) -> Dict[str, Any]:
    """Search a username/email with Blackbird; only FOUND entries.

    Blackbird reads ``data/wmn-data.json`` relative to its working
    directory and writes ``results/<target>_<date>_blackbird/*.json``
    there, so it runs in BLACKBIRD_DIR under the blackbird lock
    (dispatch holds it). The report is identified by diffing the
    results tree before/after the run, never by "newest file wins"
    across targets, and every candidate path is containment-checked.

    Args:
        target: Validated username or email.
        mode: ``"username"`` or ``"email"``.

    Returns:
        ``{"found": [{"site", "url", "category", "metadata"}],
        "count", "error"}``.
    """
    blackbird_dir = Path(
        os.environ.get(
            "BLACKBIRD_DIR",
            str(Path.home() / "Projects" / "OSINT" / "Tools" / "blackbird"),
        )
    ).expanduser()
    script = blackbird_dir / "blackbird.py"
    if not script.is_file():
        return {"found": [], "count": 0,
                "error": "blackbird not installed (BLACKBIRD_DIR)"}
    python = os.environ.get("BLACKBIRD_PYTHON", sys.executable)
    flag = "-u" if mode == "username" else "-e"
    results_dir = blackbird_dir / "results"

    def _snapshot() -> Dict[str, float]:
        snap: Dict[str, float] = {}
        if results_dir.is_dir():
            for path in results_dir.glob("*/*.json"):
                try:
                    snap[str(path)] = path.stat().st_mtime
                except OSError:
                    continue
        return snap

    before = _snapshot()
    proc, error = _run_cli(
        [python, str(script), flag, target, "--json", "--no-update"],
        timeout=300, cwd=str(blackbird_dir),
    )
    if proc is None:
        return {"found": [], "count": 0, "error": error}
    candidates = []
    for path_str, mtime in _snapshot().items():
        if before.get(path_str) == mtime:
            # Pre-existing, unchanged report: never a candidate,
            # even if it is recent (previous target's run).
            continue
        path = Path(path_str)
        # Containment: report must resolve inside results/.
        try:
            resolved = path.resolve()
            base = results_dir.resolve()
        except OSError:
            continue
        if base not in resolved.parents:
            continue
        candidates.append((mtime, path))
    candidates.sort(key=lambda item: item[0])
    found: List[Dict[str, Any]] = []
    if candidates:
        try:
            data = json.loads(candidates[-1][1].read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = []
        for item in data or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "").upper() != "FOUND":
                continue
            url = str(item.get("url") or "")
            if not url.startswith("http"):
                continue
            found.append({
                "site": str(item.get("name") or _site_from_url(url)),
                "url": url,
                "category": str(item.get("category") or ""),
                "metadata": item.get("metadata"),
            })
    if proc.returncode != 0 and not found:
        return {"found": [], "count": 0,
                "error": _cli_error(proc, "blackbird")}
    return {"found": found, "count": len(found), "error": None}


# ---------------------------------------------------------------------------
# TPS / MyCase / IMLL (delegate to scrapers/, preserve response shapes)
# ---------------------------------------------------------------------------

def _build_tps_client() -> Any:
    """Build the TPS client from env config.

    Returns:
        A ``scrapers.tps.TruePeopleSearch`` instance.

    Raises:
        DelegateUnavailable: When scrapers/tps.py is not importable.
    """
    tps = _import_scraper("tps")
    capture_dir = Path(
        os.environ.get("TPS_CAPTURE_DIR", "~/.maltego/tps")
    ).expanduser()
    return tps.TruePeopleSearch(
        capture_dir=capture_dir,
        headless=os.environ.get("TPS_HEADLESS", "1") != "0",
        real_chrome=os.environ.get("TPS_REAL_CHROME", "1") != "0",
        timeout_ms=int(os.environ.get("TPS_TIMEOUT_MS", "60000")),
        manual_wait_seconds=int(os.environ.get("TPS_MANUAL_WAIT", "120")),
        save_html=os.environ.get("TPS_SAVE_HTML", "0") == "1",
    )


def _candidate_dicts(candidates: Any) -> List[Dict[str, Any]]:
    """Shape TPS candidate objects into the bridge dict form.

    Args:
        candidates: Iterable of candidate objects (or None).

    Returns:
        List of candidate dicts.
    """
    shaped = []
    for cand in candidates or []:
        shaped.append({
            "name": getattr(cand, "name", ""),
            "age": getattr(cand, "age", None),
            "current_city": getattr(cand, "current_city", None),
            "current_state": getattr(cand, "current_state", None),
            "prior_locations": list(getattr(cand, "prior_locations", []) or []),
            "relatives_preview": list(
                getattr(cand, "relatives_preview", []) or []
            ),
            "detail_url": getattr(cand, "detail_url", ""),
            "searched_surname": getattr(cand, "searched_surname", "") or "",
            "variant_source": getattr(cand, "variant_source", "") or "",
            "also_found_via": list(getattr(cand, "also_found_via", []) or []),
        })
    return shaped



def _tps_error_result(exc: Exception) -> Dict[str, Any]:
    """Shape a TPS fetch failure as a clean incomplete result.

    A CDP timeout followed by a StealthyFetcher fallback failure
    must surface as ``search_error`` with the cause, not as an
    HTTP 500 crash or a silent no-match.

    Args:
        exc: The fetch exception.

    Returns:
        Error result dict in the TPS contract shape.
    """
    return {
        "match_found": False,
        "match_status": "search_error",
        "person": {},
        "candidates": [],
        "verification": None,
        "detail_url": None,
        "error": f"TPS fetch failed: {type(exc).__name__}: {exc}",
        "error_code": "tps_fetch_failed",
    }


def _handle_tps_person(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-tps: TPS person lookup, verification-gated."""
    args = _person_args(body)
    name = f"{args['first']} {args['last']}"
    location = ", ".join(
        p for p in (args["city"] or "", args["state"] or "") if p
    ) or None
    client = _build_tps_client()
    try:
        outcome = client.lookup(
            subject_name=name,
            citystatezip=location,
            query_age=args["age"],
            auto_select_best=True,
            interactive=False,
            prompt_for_missing=False,
            display_candidates=False,
            list_only=False,
            subject_facts=_subject_facts(body),
            direct_url=_direct_url(body),
        )
    except DelegateUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - clean incomplete
        return _tps_error_result(exc)
    searched_names = list(getattr(outcome, "searched_names", []) or [])
    verification = outcome.verification
    if isinstance(verification, dict):
        verification = {**verification, "searched_names": searched_names}
    return {
        "match_found": bool(outcome.match_found),
        "match_status": outcome.match_status,
        "person": outcome.person or {},
        "candidates": _candidate_dicts(outcome.candidates),
        "verification": verification,
        "searched_names": searched_names,
        "detail_url": outcome.detail_url,
        "record_url": outcome.detail_url,
        "direct_fetch": bool(getattr(outcome, "direct_fetch", False)),
        "direct_url": getattr(outcome, "direct_url", None),
        "error": outcome.error,
    }


def _handle_tps_phone(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-tps-phone: TPS reverse phone lookup."""
    phone = validate_phone(body.get("phone"))
    try:
        outcome = _build_tps_client().phone_lookup(
            phone, auto_select_best=True, list_only=False
        )
    except DelegateUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - clean incomplete
        return _tps_error_result(exc)
    return {
        "match_found": bool(getattr(outcome, "match_found", False)),
        "match_status": getattr(outcome, "match_status", "error"),
        "person": getattr(outcome, "person", {}) or {},
        "candidates": _candidate_dicts(getattr(outcome, "candidates", [])),
        "detail_url": getattr(outcome, "detail_url", None),
        "error": getattr(outcome, "error", None),
    }


def _handle_tps_email(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-tps-email: TPS reverse email lookup."""
    email = validate_email(body.get("email"))
    try:
        outcome = _build_tps_client().email_lookup(
            email, auto_select_best=True, list_only=False
        )
    except DelegateUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - clean incomplete
        return _tps_error_result(exc)
    return {
        "match_found": bool(getattr(outcome, "match_found", False)),
        "match_status": getattr(outcome, "match_status", "error"),
        "person": getattr(outcome, "person", {}) or {},
        "detail_url": getattr(outcome, "detail_url", None),
        "error": getattr(outcome, "error", None),
    }


def _handle_tps_address(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-tps-address: TPS reverse address lookup."""
    address = validate_freetext(
        body.get("address") or body.get("streetaddress"), "address"
    )
    citystatezip = body.get("citystatezip")
    if citystatezip:
        citystatezip = validate_freetext(citystatezip, "citystatezip")
    try:
        outcome = _build_tps_client().address_lookup(
            address, citystatezip=citystatezip
        )
    except DelegateUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - clean incomplete
        return _tps_error_result(exc)
    residents = getattr(outcome, "residents", []) or []
    return {
        "match_found": bool(getattr(outcome, "ok", False)) and bool(residents),
        "match_status": "selected" if residents else "no_match",
        "residents": residents,
        "property": getattr(outcome, "property", {}) or {},
        "address_url": getattr(outcome, "address_url", None),
        "error": getattr(outcome, "error", None),
    }


def _format_charge(charge: Dict[str, Any]) -> str:
    """Format one MyCase charge as a single line.

    Args:
        charge: Raw charge dict from the MyCase summary.

    Returns:
        Human-readable charge string.
    """
    parts = []
    if charge.get("OffenseDescription"):
        parts.append(str(charge["OffenseDescription"]))
    if charge.get("OffenseStatute"):
        parts.append(f"({charge['OffenseStatute']})")
    if charge.get("OffenseDegree"):
        parts.append(f"[{charge['OffenseDegree']}]")
    if charge.get("OffenseDate"):
        parts.append(f"offense {charge['OffenseDate']}")
    if charge.get("ArrestDate"):
        parts.append(f"arrest {charge['ArrestDate']}")
    if charge.get("OrigOffenseDescription"):
        parts.append(f"originally: {charge['OrigOffenseDescription']}")
    return " ".join(parts)


def _case_number_from_url(url: Optional[str]) -> Optional[str]:
    """Extract an Indiana case number embedded in a MyCase URL.

    Args:
        url: Direct-fetch URL, if any.

    Returns:
        The case number or None.
    """
    if not url:
        return None
    match = re.search(r"\b\d{2}[A-Z]\d{2}-\d{4}-[A-Z]{2,4}-\d{6}\b", url)
    return match.group(0) if match else None


def _party_field(party: Dict[str, Any], *keys: str) -> Any:
    """First present non-empty value among candidate raw keys."""
    for key in keys:
        value = party.get(key)
        if value not in (None, ""):
            return value
    return None


def _party_address_text(value: Any) -> str:
    """Flatten a raw MyCase party Address (string or dict) to text."""
    if value in (None, ""):
        return ""
    if isinstance(value, dict):
        parts = [
            str(value.get(key) or "").strip()
            for key in (
                "AddressLine1", "AddressLine2", "Street", "City",
                "State", "Zip", "ZipCode", "PostalCode",
            )
        ]
        text = ", ".join(part for part in parts if part)
        if text:
            return text
        return ", ".join(
            str(v).strip() for v in value.values()
            if v not in (None, "")
        )
    return str(value).strip()


def _mycase_party_detail(party: Dict[str, Any]) -> Dict[str, Any]:
    """One party_details row: identity fields the enricher gates on.

    The raw summary Parties[] carries DOB/DOD/Description/Address;
    dropping them here was the 2026-12-19 DOB defect — the
    enricher could never return a birth date it never received.
    DOB passes through raw (the enricher normalizes + gates
    attribution); it is redacted from docket/evidence text by
    ``_redact_party_dobs`` so it only lands where gated.
    """
    return {
        "name": party.get("Name") or "",
        "role": party.get("ExtConnCodeDesc") or "",
        "warrants": party.get("ActiveWarrants") or 0,
        "dob": _party_field(
            party, "DOB", "Dob", "DateOfBirth", "BirthDate"
        ),
        "dod": _party_field(
            party, "DOD", "Dod", "DateOfDeath", "DeathDate"
        ),
        "address": _party_address_text(
            _party_field(party, "Address", "PartyAddress", "MailingAddress")
        ),
        "description": str(
            _party_field(party, "Description", "PartyDescription") or ""
        ),
        "extended_name": str(
            _party_field(
                party, "ExtendedName", "ExtName", "ExtendedPartyName"
            ) or ""
        ),
        "party_key": str(
            _party_field(
                party, "PartyKey", "PartyID", "PartyId", "ID", "Id"
            ) or ""
        ),
    }


def _dob_text_variants(raw: Any) -> List[str]:
    """Text forms a raw DOB may take inside docket/evidence text."""
    text = str(raw or "").strip()
    if not text:
        return []
    variants = {text}
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        month, day, year = int(m.group(1)), int(m.group(2)), m.group(3)
        variants.add(f"{month:02d}/{day:02d}/{year}")
        variants.add(f"{month}/{day}/{year}")
        variants.add(f"{year}-{month:02d}-{day:02d}")
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        year, month, day = m.group(1), int(m.group(2)), int(m.group(3))
        variants.add(f"{month:02d}/{day:02d}/{year}")
        variants.add(f"{month}/{day}/{year}")
        variants.add(f"{year}-{month:02d}-{day:02d}")
    return sorted(variants, key=len, reverse=True)


def _redact_party_dobs(text: Any, parties: Any) -> str:
    """Redact every party DOB from docket/evidence text.

    Party DOBs travel only in structured ``party_details``,
    where the enricher gates subject attribution and keeps
    non-subject DOBs on that party's own restricted node. The
    same values inside free-text docket/evidence would leak
    onto the CourtCase node ungated, so they are replaced.
    """
    out = str(text or "")
    if not out or not isinstance(parties, list):
        return out
    for party in parties:
        if not isinstance(party, dict):
            continue
        raw = _party_field(
            party, "DOB", "Dob", "DateOfBirth", "BirthDate", "dob"
        )
        for variant in _dob_text_variants(raw):
            out = out.replace(variant, "[DOB redacted]")
    return out


def _handle_mycase(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-mycase: Indiana MyCase party search.

    Searches per surname variant (primary + subject-facts
    alternates), pools deduped by case number, and direct-fetches a
    stored case only when the subject is a named party.
    ``mycase_indiana`` is not currently vendored in scrapers/, so
    this answers 501 until it is added or provided on the host.
    """
    args = _person_args(body)
    first, last = args["first"], args["last"]
    subject_facts = _subject_facts(body)
    direct_url = _direct_url(body)
    pv = _import_scraper("person_verification")
    mycase = _import_scraper("mycase_indiana")
    client = mycase.MyCaseClient()
    direct_case = _case_number_from_url(direct_url)
    forms = pv.search_name_forms(first, last, subject_facts)
    if direct_case:
        summaries = client.search_case_summaries(
            mycase.MyCaseSearchQuery(case_num=direct_case, mode="ByCase")
        )
        pooled = [(item, "") for item in (summaries or [])]
        searched_names: List[Dict[str, Any]] = []
    else:
        pooled = []
        seen_cases = set()
        searched_names = []
        for form in forms:
            searched_names.append({
                "surname": form["surname"],
                "full_name": form["full_name"],
                "source": form["source"],
            })
            query = mycase.MyCaseSearchQuery(
                first=form["first"], last=form["last"], mode="ByParty"
            )
            for item in client.search_case_summaries(query) or []:
                summary = item.get("summary") or {}
                row = item.get("search_row") or {}
                case_number = (
                    row.get("CaseNumber")
                    or summary.get("CaseNumber")
                    or summary.get("case_number")
                    or ""
                )
                if not case_number or case_number in seen_cases:
                    continue
                seen_cases.add(case_number)
                pooled.append((item, form["surname"]))

    processed: List[Dict[str, Any]] = []
    for item, searched_surname in pooled:
        summary = item.get("summary") or {}
        row = item.get("search_row") or {}
        case_number = (
            row.get("CaseNumber")
            or summary.get("CaseNumber")
            or summary.get("case_number")
            or ""
        )
        if not case_number:
            continue
        events = summary.get("Events") or []
        parties = summary.get("Parties") or []
        charges = summary.get("Charges") or []
        cross_refs = summary.get("CrossRefs") or []
        docs: List[Dict[str, Any]] = []
        for event in events if isinstance(events, list) else []:
            for doc in event.get("EventDocuments") or []:
                docs.append({
                    "name": doc.get("Name") or doc.get("DocumentName") or "",
                    "event_date": event.get("EventDate") or "",
                    "document_id": doc.get("DocumentID") or doc.get("ID") or "",
                })
        parties_named = [
            p.get("Name") or "" for p in parties if p.get("Name")
        ] if isinstance(parties, list) else []
        if direct_case:
            facts = pv.SubjectFacts.from_dict(
                subject_facts or {"first": first, "last": last}
            )
            if not (facts.first and facts.last):
                facts.first = facts.first or first
                facts.last = facts.last or last
            party_ok = any(
                pv.name_match(name, pv.name_parts_of(facts))["agrees"]
                for name in parties_named
            )
            if not party_ok:
                return {
                    "processed": [],
                    "direct_fetch": True,
                    "direct_url": direct_url,
                    "direct_verdict": {
                        "verified": False,
                        "reasons": [
                            "subject is not a named party on the "
                            "direct-fetched case"
                        ],
                        "parties": parties_named,
                    },
                }
        processed.append({
            "case_number": case_number,
            "status": row.get("CaseStatus") or summary.get("CaseStatus") or "",
            "status_date": summary.get("CaseStatusDate") or "",
            "court": row.get("Court") or summary.get("Court") or "",
            "filing_date": row.get("FileDate") or summary.get("FileDate") or "",
            "case_type": row.get("CaseType") or summary.get("CaseType") or "",
            "subtype": summary.get("CaseSubType") or "",
            "county_code": summary.get("CountyCode") or "",
            "cross_refs": cross_refs if isinstance(cross_refs, list) else [],
            "parties": parties_named,
            "party_details": [
                _mycase_party_detail(p)
                for p in (parties if isinstance(parties, list) else [])
                if p.get("Name")
            ],
            "charges": [
                _format_charge(ch)
                for ch in (charges if isinstance(charges, list) else [])
            ],
            "docket_events": len(events) if isinstance(events, list) else 0,
            "docket_text": _redact_party_dobs(
                mycase.case_summary_to_text(
                    summary, case_token=item.get("case_token")
                ),
                parties,
            ),
            "documents": docs,
            "detail_url": item.get("detail_url") or "",
            "record_url": item.get("detail_url") or "",
            "searched_surname": searched_surname,
        })
    return {
        "processed": processed,
        "searched_names": searched_names,
        "direct_fetch": bool(direct_case),
        "direct_url": direct_url if direct_case else None,
        "record_url": (
            processed[0]["detail_url"] if processed and direct_case else None
        ),
    }


def _mycase_summary(case_number: str) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """Fetch the first MyCase summary item for a case number.

    Args:
        case_number: Validated case number.

    Returns:
        ``(mycase_module, item_or_None)``.
    """
    mycase = _import_scraper("mycase_indiana")
    client = mycase.MyCaseClient()
    query = mycase.MyCaseSearchQuery(case_num=case_number, mode="ByCase")
    summaries = client.search_case_summaries(query)
    if not summaries:
        return mycase, None
    item = summaries[0]
    token = item.get("case_token")
    summary = client.case_summary(token) if token else (item.get("summary") or {})
    item = {**item, "_summary": summary}
    return mycase, item


def _handle_mycase_case(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-mycase-case: full docket text for one case."""
    case_number = validate_case_number(body.get("case_number"))
    mycase, item = _mycase_summary(case_number)
    if item is None:
        return {"case_number": case_number, "docket_text": "",
                "documents": [], "error": "case not found"}
    summary = item["_summary"]
    events = summary.get("events") or summary.get("docket_events") or []
    docs = []
    for event in events if isinstance(events, list) else []:
        for doc in event.get("documents") or event.get("event_documents") or []:
            docs.append({
                "name": doc.get("name") or doc.get("document_name") or "",
                "event_date": event.get("event_date") or event.get("date") or "",
                "document_id": doc.get("document_id") or doc.get("id") or "",
            })
    return {
        "case_number": case_number,
        "docket_text": _redact_party_dobs(
            mycase.case_summary_to_text(
                summary, case_token=item.get("case_token")
            ),
            summary.get("Parties") or summary.get("parties") or [],
        ),
        "documents": docs,
    }


def _handle_mycase_docs(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-mycase-docs: extracted text of case documents."""
    case_number = validate_case_number(body.get("case_number"))
    _mycase, item = _mycase_summary(case_number)
    if item is None:
        return {"case_number": case_number, "documents": [],
                "error": "case not found"}
    mycase_docs = _import_scraper("mycase_docs")
    return {
        "case_number": case_number,
        "documents": mycase_docs.extract_case_documents(item["_summary"]),
    }


def _handle_imll(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-imll: Indiana marriage-license search.

    Searches per surname variant via scrapers/mlpl.py; a direct_url
    license is kept only when the subject is one of its applicants.
    """
    args = _person_args(body)
    first, last = args["first"], args["last"]
    subject_facts = _subject_facts(body)
    direct_url = _direct_url(body)
    mlpl = _import_scraper("mlpl")
    pv = _import_scraper("person_verification")
    forms = pv.search_name_forms(first, last, subject_facts)
    searched_names = [
        {"surname": f["surname"], "full_name": f["full_name"],
         "source": f["source"]}
        for f in forms
    ]

    def _spouse_for(rec: Any) -> Optional[str]:
        return mlpl.record_spouse(rec, last, first, subject_facts=subject_facts)

    if direct_url:
        try:
            rec = mlpl.fetch_record(direct_url)
        except Exception as exc:  # noqa: BLE001 - structured error
            return {"records": [], "direct_fetch": True,
                    "direct_url": direct_url, "error": str(exc)}
        if _spouse_for(rec) is None:
            return {
                "records": [], "direct_fetch": True,
                "direct_url": direct_url,
                "direct_verdict": {
                    "verified": False,
                    "reasons": [
                        "subject is not an applicant on the "
                        "direct-fetched license"
                    ],
                },
            }
        records = [rec]
        searched_names = []
    else:
        records = mlpl.search_licenses(
            last, first, max_results=20, subject_facts=subject_facts
        )
    out = []
    for rec in records or []:
        out.append({
            "license_number": getattr(rec, "license_number", "") or "",
            "license_id": getattr(rec, "license_id", "") or "",
            "marriage_date": getattr(rec, "marriage_date", "") or "",
            "issuing_county": getattr(rec, "county", "") or "",
            "applicant_1": getattr(rec, "applicant1", "") or "",
            "applicant_2": getattr(rec, "applicant2", "") or "",
            "officiant": getattr(rec, "officiant", "") or "",
            "spouse": _spouse_for(rec) or "",
            "searched_surname": str(getattr(rec, "searched_surname", "") or ""),
            "variant_source": str(getattr(rec, "variant_source", "") or ""),
            "also_found_via": [
                str(s) for s in (getattr(rec, "also_found_via", None) or []) if s
            ],
            "book": getattr(rec, "book", "") or "",
            "page": getattr(rec, "page", "") or "",
            "detail_url": getattr(rec, "detail_url", "") or "",
            "record_url": getattr(rec, "detail_url", "") or "",
        })
    return {
        "records": out,
        "searched_names": searched_names,
        "direct_fetch": bool(direct_url),
        "direct_url": direct_url,
        "record_url": out[0]["detail_url"] if out and direct_url else None,
    }


def _handle_indiana_voter(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-indiana-voter: Indiana voter registration.

    Seed-gated exact-match lookup (first + last + full DOB +
    county of current registration) via scrapers/indiana_voter.py
    in Mat's Chrome. The DOB is a form value only: it is never
    logged, stored, or echoed in the response. Missing/partial
    identifiers return a structured incomplete with a named
    cause instead of a portal submission.
    """
    args = _person_args(body)
    voter = _import_scraper("indiana_voter")
    try:
        result = voter.lookup_voter(
            args["first"],
            args["last"],
            body.get("date_of_birth"),
            body.get("county"),
        )
    except voter.IndianaVoterError as exc:
        return {
            "status": "incomplete",
            "cause": exc.cause,
            "error": exc.detail,
            "record": {},
            "address_parts": {},
            "evidence_sha256": "",
            "source": "indiana_voter_registration",
        }
    record = result.get("record") or {}
    result["address_parts"] = voter.split_address(
        str(record.get("residence_address") or "")
    )
    return result


# ---------------------------------------------------------------------------
# Scraper delegation handlers (validate first, then delegate)
# ---------------------------------------------------------------------------

def _handle_sherlock(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-sherlock."""
    return run_sherlock(validate_username(body.get("username")))


def _handle_holehe(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-holehe."""
    return run_holehe(validate_email(body.get("email")))


def _handle_maigret(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-maigret."""
    return run_maigret(validate_username(body.get("username")))


def _handle_tookie(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-tookie."""
    return run_tookie(validate_username(body.get("username")))


def _handle_phoneinfoga(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-phoneinfoga."""
    return run_phoneinfoga(validate_phone(body.get("phone")))


def _handle_blackbird(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-blackbird (blackbird lock held by dispatch)."""
    mode = str(body.get("mode") or "username").strip().lower()
    if mode not in ("username", "email"):
        raise ValidationError("mode must be 'username' or 'email'")
    target = validate_target(body.get(mode), mode)
    return run_blackbird(target, mode)


def _handle_findagrave(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-findagrave: memorial search + obituary parse."""
    args = _person_args(body)
    findagrave = _import_scraper("findagrave")
    obituary_parser = _import_scraper("obituary_parser")
    result = findagrave.FindAGrave().search(
        args["first"], args["last"],
        birth_year=_opt_int(body.get("birth_year")),
        death_year=_opt_int(body.get("death_year")),
        location=body.get("location"),
        full_name=str(body.get("full_name") or "") or None,
        aliases=_aliases(body),
        subject_facts=_subject_facts(body),
        direct_url=_direct_url(body),
    )
    obituary: Dict[str, Any] = {}
    chosen = result.get("chosen")
    if chosen and (chosen.get("bio_text") or ""):
        parsed = obituary_parser.parse_obituary(
            chosen["bio_text"], deceased_hint=chosen.get("name")
        )
        obituary = parsed
        obituary["poi_relationships"] = obituary_parser.relate_to_poi(
            parsed, f"{args['first']} {args['last']}"
        )
    result["obituary"] = obituary
    return result


def _handle_obituary_parse(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-obituary-parse."""
    text = body.get("text")
    if not isinstance(text, str) or len(text.strip()) < 40:
        return {"parsed": {}, "poi_relationships": None,
                "error": "text too short"}
    if len(text) > 200_000:
        raise ValidationError("text exceeds 200000 characters")
    obituary_parser = _import_scraper("obituary_parser")
    parsed = obituary_parser.parse_obituary(
        text, deceased_hint=body.get("deceased_hint")
    )
    poi_name = str(body.get("poi_name") or "").strip()
    poi_relationships = (
        obituary_parser.relate_to_poi(parsed, poi_name) if poi_name else None
    )
    return {"parsed": parsed, "poi_relationships": poi_relationships,
            "error": None}


def _handle_phone_validate(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-phone-validate."""
    phone = validate_phone(body.get("phone"))
    return _import_scraper("phone_tools").validate_phone(phone)


def _handle_cnam(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-cnam: HTTP dip first, Chrome only if needed.

    This endpoint self-locks: the Chrome lock is taken only for the
    VeriRoute second-opinion leg, so dispatch does not pre-lock it.
    """
    phone = validate_phone(body.get("phone"))
    cnam_tools = _import_scraper("cnam_tools")
    outcome = cnam_tools.lookup_cnam(phone, use_veriroute=False)
    if outcome.get("cnam_kind") != cnam_tools.KIND_NAME and len(
        cnam_tools.digits10(phone)
    ) == 10:
        try:
            with _LOCKS.chrome_slot(timeout=LOCK_TIMEOUT):
                vr = cnam_tools.veriroute_cnam(cnam_tools.digits10(phone))
        except LockBusyError:
            vr = {"cnam": None, "carrier": None, "line_type": None,
                  "error": "browser queue busy; veriroute skipped"}
        outcome["sources_checked"].append("veriroute")
        outcome["source_results"]["veriroute"] = vr
        if vr.get("carrier"):
            outcome["carrier"] = vr["carrier"]
        if vr.get("line_type"):
            outcome["line_type"] = vr["line_type"]
        if vr.get("error"):
            outcome["errors"].append(vr["error"])
        vr_classified = cnam_tools.classify_cnam(vr.get("cnam"))
        if vr_classified["kind"] == cnam_tools.KIND_NAME:
            outcome.update(
                cnam_name=vr_classified["name"],
                cnam_kind=cnam_tools.KIND_NAME,
                cnam_source="veriroute",
            )
        elif vr_classified["kind"] == cnam_tools.KIND_CITY_STATE and not outcome.get("cnam_city"):
            outcome.update(
                cnam_kind=cnam_tools.KIND_CITY_STATE,
                cnam_city=vr_classified["city"],
                cnam_state=vr_classified["state"],
                cnam_source="veriroute",
            )
    return outcome


def _handle_oldphonebook(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-oldphonebook."""
    phone = validate_phone(body.get("phone"))
    return _import_scraper("oldphonebook").lookup_oldphonebook(
        phone,
        city_hint=str(body.get("city") or "").strip(),
        state_hint=str(body.get("state") or "").strip(),
    )


def _handle_phone_variants(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-phone-variants."""
    phone = validate_phone(body.get("phone"))
    max_variants = _opt_int(body.get("max_variants")) or 5
    return _import_scraper("phone_tools").variant_search(
        phone, max_variants=max(1, min(max_variants, 20))
    )


def _email_delegate(module: str, func: str) -> Callable:
    """Build a validated email-delegation handler.

    Args:
        module: Scraper module name.
        func: Function on that module taking the email.

    Returns:
        Handler callable.
    """
    def handler(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
        email = validate_email(body.get("email"))
        return getattr(_import_scraper(module), func)(email)
    return handler


def _username_delegate(module: str, func: str) -> Callable:
    """Build a validated username-delegation handler.

    Args:
        module: Scraper module name.
        func: Function on that module taking the username.

    Returns:
        Handler callable.
    """
    def handler(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
        username = validate_username(body.get("username"))
        return getattr(_import_scraper(module), func)(username)
    return handler


def _people_search_delegate(module: str, extra_known: bool = False) -> Callable:
    """Build a validated people-search delegation handler.

    Args:
        module: Scraper module with ``search_person``.
        extra_known: Pass known-identifier kwargs too.

    Returns:
        Handler callable.
    """
    def handler(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
        args = _person_args(body)
        kwargs: Dict[str, Any] = {
            "subject_facts": _subject_facts(body),
            "direct_url": _direct_url(body),
        }
        if extra_known:
            kwargs.update(_known_identifiers(body))
        return _import_scraper(module).search_person(
            args["first"], args["last"],
            birth_year=_opt_int(body.get("birth_year")),
            age=args["age"], city=args["city"], state=args["state"],
            **kwargs,
        )
    return handler


def _handle_whatsmyname(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-whatsmyname."""
    username = validate_username(body.get("username"))
    categories = body.get("categories")
    if categories is not None and not isinstance(categories, list):
        categories = None
    return _import_scraper("whatsmyname").search_username(
        username,
        max_sites=_opt_int(body.get("max_sites")) or 0,
        categories=categories,
    )


def _handle_anywho(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-anywho."""
    args = _person_args(body)
    return _import_scraper("anywho").search_person(
        **args, **_known_identifiers(body),
        subject_facts=_subject_facts(body), direct_url=_direct_url(body),
    )


def _handle_idcrawl(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-idcrawl."""
    args = _person_args(body)
    direct_record_key = body.get("direct_record_key")
    return _import_scraper("idcrawl").search_person(
        **args, subject_facts=_subject_facts(body),
        direct_url=_direct_url(body),
        direct_record_key=(
            validate_id(direct_record_key, "direct_record_key")
            if direct_record_key else None
        ),
    )


def _handle_nuwber(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-nuwber."""
    args = _person_args(body)
    return _import_scraper("nuwber").search_person(
        **args, subject_facts=_subject_facts(body),
        direct_url=_direct_url(body),
    )


def _handle_registries(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-registries."""
    args = _person_args(body)
    return _import_scraper("registries").search_registries(
        args["first"], args["last"], city=args["city"], state=args["state"],
        subject_facts=_subject_facts(body), direct_url=_direct_url(body),
    )


def _handle_judyrecords(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-judyrecords."""
    args = _person_args(body)
    return _import_scraper("judyrecords").search_cases(
        args["first"], args["last"], city=args["city"], state=args["state"],
        subject_facts=_subject_facts(body), direct_url=_direct_url(body),
    )


def _handle_photo_collect(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-photo-collect."""
    person_name = validate_freetext(
        body.get("person_name") or "unknown", "person_name"
    )
    candidates = body.get("candidates") or []
    if not isinstance(candidates, list) or len(candidates) > 50:
        return {"photos": [], "duplicates": [],
                "failures": [{"url": None,
                              "error": "candidates must be a list of <= 50"}]}
    for candidate in candidates:
        url = candidate.get("url") if isinstance(candidate, dict) else candidate
        if url:
            validate_url(url, "candidate url")
    return _import_scraper("photo_collector").collect_photos(
        person_name, candidates
    )


def _lat_lon(body: Dict[str, Any]) -> Tuple[float, float]:
    """Extract and range-check lat/lon from the body.

    Args:
        body: Request body.

    Returns:
        ``(lat, lon)``.

    Raises:
        ValidationError: On missing/out-of-range coordinates.
    """
    try:
        lat = float(body.get("lat"))  # type: ignore[arg-type]
        lon = float(body.get("lon"))  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValidationError("lat and lon are required numbers") from exc
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValidationError("lat/lon out of range")
    return lat, lon


def _handle_maps_imagery(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-maps-imagery."""
    lat, lon = _lat_lon(body)
    kinds_raw = body.get("kinds")
    kinds = (
        [str(k) for k in kinds_raw]
        if isinstance(kinds_raw, list) and kinds_raw else None
    )
    if kinds and not set(kinds) <= {"satellite", "map", "streetview", "birdseye"}:
        raise ValidationError("kinds contains an unknown capture kind")
    return _import_scraper("maps_imagery").capture_imagery(
        lat, lon,
        address=str(body.get("address") or ""),
        sketch_id=str(body.get("sketch_id") or ""),
        location_uuid=str(body.get("location_uuid") or ""),
        kinds=kinds,
    )


def _handle_historic_imagery(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-historic-imagery."""
    lat, lon = _lat_lon(body)
    max_captures = _opt_int(body.get("max_captures")) or 4
    return _import_scraper("maps_imagery").capture_historic(
        lat, lon,
        address=str(body.get("address") or ""),
        sketch_id=str(body.get("sketch_id") or ""),
        location_uuid=str(body.get("location_uuid") or ""),
        max_captures=max(1, min(max_captures, 4)),
    )


def _contained_file_path(raw: Any, field: str) -> Optional[str]:
    """Validate a caller file path against the configured file root.

    Arbitrary local paths are refused: ``TPS_HOST_API_FILE_ROOT``
    must be set and the resolved path must live under it.

    Args:
        raw: Raw file_path/image_path value.
        field: Field name for errors.

    Returns:
        The contained path string, or None when not supplied.

    Raises:
        ValidationError: When no root is configured or the path
            escapes it.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        raise ValidationError(f"{field} must be a string")
    root_raw = os.environ.get("TPS_HOST_API_FILE_ROOT", "").strip()
    if not root_raw:
        raise ValidationError(
            f"{field} is disabled (TPS_HOST_API_FILE_ROOT unset); use a URL"
        )
    root = Path(root_raw).expanduser().resolve()
    candidate = Path(raw.strip()).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValidationError(f"{field} escapes the allowed file root")
    return str(resolved)


def _handle_yandex_reverse(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-yandex-reverse."""
    image_url = body.get("image_url")
    return _import_scraper("yandex_reverse").search_yandex(
        image_url=validate_url(image_url, "image_url") if image_url else None,
        image_path=_contained_file_path(body.get("image_path"), "image_path"),
    )


def _handle_evidence_capture(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-evidence-capture."""
    url = validate_url(body.get("url"))
    return _import_scraper("evidence_capture").capture_evidence(
        url,
        sketch_id=str(body.get("sketch_id") or ""),
        node_uuid=str(body.get("node_uuid") or ""),
    )


def _handle_social_profile(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-social-profile."""
    platform = str(body.get("platform") or "").strip().lower()
    handle_raw = str(body.get("handle") or "").strip().lstrip("@")
    handle = validate_username(handle_raw, "handle")
    social = _import_scraper("social_profiles")
    fetchers = {
        "tiktok": social.tiktok_profile,
        "instagram": social.instagram_profile,
        "x": social.x_profile,
    }
    fetcher = fetchers.get(platform)
    if fetcher is None:
        return {"found": False, "error": f"unknown platform: {platform}"}
    return fetcher(handle)


def _handle_bluesky(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-bluesky."""
    handle = validate_username(
        str(body.get("handle") or "").strip().lstrip("@"), "handle"
    )
    social = _import_scraper("social_profiles")
    result = social.bluesky_profile(handle)
    if not result.get("found"):
        search = social.bluesky_search(handle)
        result["candidates"] = search.get("actors") or []
    else:
        result["candidates"] = []
    return result


def _handle_legacy(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-legacy: obituary search + parse of best match."""
    args = _person_args(body)
    legacy = _import_scraper("legacy")
    obituary_parser = _import_scraper("obituary_parser")
    result = legacy.search_obituaries(
        args["first"], args["last"], city=args["city"], state=args["state"],
        death_year=_opt_int(body.get("death_year")),
        birth_year=_opt_int(body.get("birth_year")),
        full_name=str(body.get("full_name") or "") or None,
        aliases=_aliases(body),
        subject_facts=_subject_facts(body),
        direct_url=_direct_url(body),
    )
    obituary: Dict[str, Any] = {}
    poi_relationships = None
    chosen = result.get("chosen")
    if chosen:
        detail = chosen.get("detail") or {}
        text = detail.get("obituary_text") or chosen.get("snippet") or ""
        if len(text.strip()) >= 40:
            obituary = obituary_parser.parse_obituary(
                text, deceased_hint=detail.get("name") or chosen.get("name")
            )
            poi_name = str(body.get("poi_name") or "").strip()
            if poi_name:
                poi_relationships = obituary_parser.relate_to_poi(
                    obituary, poi_name
                )
    result["obituary"] = obituary
    result["poi_relationships"] = poi_relationships
    return result


_DOMAIN_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def _handle_email_permutations(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-email-permutations."""
    args = _person_args(body)
    domains = body.get("domains")
    if domains is not None:
        if not isinstance(domains, list) or len(domains) > 20:
            raise ValidationError("domains must be a list of <= 20")
        for domain in domains:
            if not isinstance(domain, str) or not _DOMAIN_RE.match(domain):
                raise ValidationError(f"invalid domain: {domain!r}")
    return _import_scraper("email_permutations").check_permutations(
        args["first"], args["last"],
        middle=str(body.get("middle") or ""),
        domains=domains,
        birth_year=_opt_int(body.get("birth_year")),
        use_breach_check=_opt_bool(body.get("use_breach_check"), False),
    )


def _handle_socialscan(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-socialscan."""
    socialscan = _import_scraper("socialscan")
    if body.get("email"):
        return socialscan.check_email(validate_email(body.get("email")))
    if body.get("username"):
        return socialscan.check_username(validate_username(body.get("username")))
    raise ValidationError("username or email required")


def _handle_dorks(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-dorks.

    Targets are ``{"kind", "target"}`` dicts (kind: name, email,
    phone, username, address, domain), as the enricher sends.
    """
    targets = body.get("targets")
    if not isinstance(targets, list) or not targets or len(targets) > 20:
        raise ValidationError("targets must be a list of 1-20 entries")
    validators = {
        "name": lambda v: validate_freetext(v, "target"),
        "email": lambda v: validate_email(v, "target"),
        "phone": lambda v: validate_phone(v, "target"),
        "username": lambda v: validate_username(v, "target"),
        "address": lambda v: validate_freetext(v, "target"),
        "domain": lambda v: validate_freetext(v, "target"),
    }
    validated: List[Dict[str, str]] = []
    for entry in targets:
        if isinstance(entry, str):
            entry = {"kind": "name", "target": entry}
        if not isinstance(entry, dict):
            raise ValidationError("each dork target must be an object")
        kind = str(entry.get("kind") or "name").strip().lower()
        if kind not in validators:
            raise ValidationError(f"unknown dork target kind: {kind!r}")
        validated.append(
            {"kind": kind, "target": validators[kind](entry.get("target"))}
        )
    engines = body.get("engines")
    if engines is not None and not isinstance(engines, list):
        engines = None
    max_dorks = _opt_int(body.get("max_dorks_per_target")) or 3
    return _import_scraper("dork_runner").run_dorks(
        validated, engines=engines,
        max_dorks_per_target=max(1, min(max_dorks, 10)),
    )


def _handle_records_directory(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-records-directory."""
    def _opt_text(key: str) -> Optional[str]:
        value = body.get(key)
        return validate_freetext(value, key) if value else None

    return _import_scraper("records_directory").build_markdown(
        jurisdiction=_opt_text("jurisdiction"),
        record_type=_opt_text("record_type"),
        subject=str(body.get("subject") or ""),
    )


def _handle_reverse_image(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-reverse-image."""
    image_url = validate_url(body.get("image_url"), "image_url")
    return _import_scraper("reverse_image").search_image(
        image_url, parse_results=_opt_bool(body.get("parse_results"), True)
    )


def _handle_exif(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-exif (file paths contained to the file root)."""
    file_path = _contained_file_path(body.get("file_path"), "file_path")
    url = body.get("url")
    url = validate_url(url) if url else None
    if not file_path and not url:
        raise ValidationError("file_path or url required")
    return _import_scraper("exif_tools").extract_metadata(
        file_path=file_path, url=url
    )


def _handle_beacon_name(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-beacon-name."""
    name = validate_freetext(body.get("name"), "name")
    beacon = _import_scraper("beacon")
    direct_url = _direct_url(body)
    if direct_url:
        return beacon.direct_fetch(direct_url, expect_name=name)
    return beacon.search_by_name(name)


def _handle_beacon_address(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-beacon-address."""
    address = validate_freetext(body.get("address"), "address")
    beacon = _import_scraper("beacon")
    direct_url = _direct_url(body)
    if direct_url:
        return beacon.direct_fetch(direct_url, expect_street=address)
    return beacon.search_by_address(address)


def _handle_ftn(body: Dict[str, Any], _token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-ftn: FamilyTreeNow person search."""
    args = _person_args(body)
    middle = body.get("middle")
    middle = validate_person_name(middle, "middle") if middle else ""
    citystatezip = body.get("citystatezip")
    citystatezip = (
        validate_freetext(citystatezip, "citystatezip") if citystatezip else ""
    )
    return _import_scraper("ftn").search_person(
        args["first"], middle, args["last"], citystatezip,
        age=args["age"],
        subject_facts=_subject_facts(body),
        direct_url=_direct_url(body),
    )


# ---------------------------------------------------------------------------
# Merge endpoints: caller-supplied JWT pass-through, never impersonation
# ---------------------------------------------------------------------------

def _require_caller_token(body: Dict[str, Any], token: Optional[str]) -> str:
    """Validate the caller's Flowsint JWT for a merge endpoint.

    The previous service accepted ``requester_email`` and minted a
    JWT for that arbitrary subject from AUTH_SECRET. That is
    removed: the caller must supply its own scoped token, which is
    validated and passed through unchanged.

    Args:
        body: Request body (checked only to give a migration hint).
        token: X-Flowsint-Token header value.

    Returns:
        The validated token, unchanged.

    Raises:
        MergeAuthError: When the token is missing or invalid.
    """
    if body.get("requester_email") and not token:
        raise MergeAuthError(
            "requester_email impersonation is no longer supported; "
            "supply the investigator JWT in X-Flowsint-Token"
        )
    if body.get("requester_email"):
        logger.warning("ignoring requester_email; using X-Flowsint-Token")
    secret = (
        os.environ.get("AUTH_SECRET", "").strip()
        or os.environ.get("FLOWSINT_AUTH_SECRET", "").strip()
        or None
    )
    expected_aud = os.environ.get("FLOWSINT_JWT_AUD", "").strip() or None
    try:
        validate_caller_jwt(
            token, secret=secret, expected_audience=expected_aud
        )
    except ValidationError as exc:
        raise MergeAuthError(str(exc)) from exc
    assert token is not None  # validate_caller_jwt rejects None
    return token.strip()


def _handle_merge(body: Dict[str, Any], token: Optional[str]) -> Dict[str, Any]:
    """POST /trigger-merge: resolve duplicate Individuals in a sketch.

    Body: ``{"sketch_id", "node_id"|null, "use_llm", "propose_only"}``
    plus the caller's JWT in X-Flowsint-Token. ``node_id`` is the
    anchor graph node: a Neo4j elementId (``4:<uuid>:1230``, what
    every caller passes from ``node.id``) or a node UUID; see
    ``security.validate_node_id``. Duplicates are never
    deleted by entity resolution (merged_into annotation + edge).
    """
    sketch_id = validate_id(body.get("sketch_id"), "sketch_id")
    node_id = body.get("node_id")
    node_id = validate_node_id(node_id, "node_id") if node_id else None
    caller_token = _require_caller_token(body, token)
    entity_resolution = _import_scraper("entity_resolution")
    return entity_resolution.resolve_sketch(
        sketch_id, node_id, FLOWSINT_API_BASE, caller_token,
        use_llm=_opt_bool(body.get("use_llm"), True),
        propose_only=_opt_bool(body.get("propose_only"), False),
    )


def _handle_execute_merge_candidate(
    body: Dict[str, Any], token: Optional[str]
) -> Dict[str, Any]:
    """POST /execute-merge-candidate: execute an approved merge.

    Body: ``{"candidate_id", "sketch_id", "node_a_uuid",
    "node_b_uuid"}`` plus the caller's JWT in X-Flowsint-Token.
    """
    sketch_id = validate_id(body.get("sketch_id"), "sketch_id")
    node_a = validate_id(body.get("node_a_uuid"), "node_a_uuid")
    node_b = validate_id(body.get("node_b_uuid"), "node_b_uuid")
    caller_token = _require_caller_token(body, token)
    entity_resolution = _import_scraper("entity_resolution")
    return entity_resolution.execute_merge_candidate(
        sketch_id, node_a, node_b, FLOWSINT_API_BASE, caller_token
    )


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

Handler = Callable[[Dict[str, Any], Optional[str]], Dict[str, Any]]

HANDLERS: Dict[str, Handler] = {
    "/trigger-tps": _handle_tps_person,
    "/trigger-tps-phone": _handle_tps_phone,
    "/trigger-tps-email": _handle_tps_email,
    "/trigger-tps-address": _handle_tps_address,
    "/trigger-mycase": _handle_mycase,
    "/trigger-mycase-case": _handle_mycase_case,
    "/trigger-mycase-docs": _handle_mycase_docs,
    "/trigger-imll": _handle_imll,
    "/trigger-indiana-voter": _handle_indiana_voter,
    "/trigger-sherlock": _handle_sherlock,
    "/trigger-holehe": _handle_holehe,
    "/trigger-maigret": _handle_maigret,
    "/trigger-tookie": _handle_tookie,
    "/trigger-phoneinfoga": _handle_phoneinfoga,
    "/trigger-blackbird": _handle_blackbird,
    "/trigger-ftn": _handle_ftn,
    "/trigger-findagrave": _handle_findagrave,
    "/trigger-phone-validate": _handle_phone_validate,
    "/trigger-cnam": _handle_cnam,
    "/trigger-oldphonebook": _handle_oldphonebook,
    "/trigger-phone-variants": _handle_phone_variants,
    "/trigger-behindtheemail": _email_delegate("behindtheemail", "search_email"),
    "/trigger-zehef": _email_delegate("zehef", "lookup_email"),
    "/trigger-whatsmyname": _handle_whatsmyname,
    "/trigger-thatsthem": _people_search_delegate("thatsthem", extra_known=True),
    "/trigger-fastpeoplesearch": _people_search_delegate(
        "fastpeoplesearch", extra_known=True
    ),
    "/trigger-registries": _handle_registries,
    "/trigger-judyrecords": _handle_judyrecords,
    "/trigger-photo-collect": _handle_photo_collect,
    "/trigger-maps-imagery": _handle_maps_imagery,
    "/trigger-historic-imagery": _handle_historic_imagery,
    "/trigger-yandex-reverse": _handle_yandex_reverse,
    "/trigger-evidence-capture": _handle_evidence_capture,
    "/trigger-obituary-parse": _handle_obituary_parse,
    "/trigger-anywho": _handle_anywho,
    "/trigger-idcrawl": _handle_idcrawl,
    "/trigger-nuwber": _handle_nuwber,
    "/trigger-deepfind": _username_delegate("deepfind", "search_username"),
    "/trigger-social-profile": _handle_social_profile,
    "/trigger-bluesky": _handle_bluesky,
    "/trigger-legacy": _handle_legacy,
    "/trigger-github-emails": _username_delegate("github_emails", "find_emails"),
    "/trigger-email-permutations": _handle_email_permutations,
    "/trigger-xposedornot": _email_delegate("xposedornot", "lookup_email"),
    "/trigger-hibp": _email_delegate("hibp", "lookup_email"),
    "/trigger-socialscan": _handle_socialscan,
    "/trigger-dorks": _handle_dorks,
    "/trigger-records-directory": _handle_records_directory,
    "/trigger-reverse-image": _handle_reverse_image,
    "/trigger-exif": _handle_exif,
    "/trigger-beacon-name": _handle_beacon_name,
    "/trigger-beacon-address": _handle_beacon_address,
    "/trigger-merge": _handle_merge,
    "/execute-merge-candidate": _handle_execute_merge_candidate,
}

# Merge endpoints: validation failures answer HTTP 400 (see
# dispatch) because all their callers handle HTTP errors and a
# 200 error body hid a total candidate-generation outage.
_MERGE_ENDPOINTS = frozenset({"/trigger-merge", "/execute-merge-candidate"})

# Error-response skeletons preserving each endpoint's contract shape
# (the shapes the old service returned for missing/invalid input).
_ERROR_SHAPES: Dict[str, Dict[str, Any]] = {
    "/trigger-tps": {"match_found": False},
    "/trigger-tps-phone": {"match_found": False},
    "/trigger-tps-email": {"match_found": False},
    "/trigger-tps-address": {"match_found": False},
    "/trigger-mycase": {"processed": []},
    "/trigger-mycase-case": {"docket_text": ""},
    "/trigger-mycase-docs": {"documents": []},
    "/trigger-imll": {"records": []},
    "/trigger-indiana-voter": {"status": "incomplete", "record": {}},
    "/trigger-sherlock": {"found": [], "count": 0},
    "/trigger-holehe": {"registered": [], "count": 0},
    "/trigger-maigret": {"found": [], "count": 0},
    "/trigger-tookie": {"found": [], "count": 0},
    "/trigger-phoneinfoga": {"country": None},
    "/trigger-blackbird": {"found": [], "count": 0},
    "/trigger-ftn": {"status": "error"},
    "/trigger-findagrave": {"candidates": [], "chosen": None, "obituary": {}},
    "/trigger-phone-validate": {"normalized": {}, "thisnumber": None},
    "/trigger-cnam": {"cnam_name": None, "cnam_kind": "empty", "errors": []},
    "/trigger-oldphonebook": {"listings": [], "sources_checked": [], "errors": []},
    "/trigger-phone-variants": {
        "normalized": {}, "variants_searched": [], "results": []
    },
    "/trigger-behindtheemail": {"services": [], "has_accounts": []},
    "/trigger-zehef": {"email": "", "gravatar": None, "github": [],
                       "breaches": {"breach_names": [], "details": [],
                                    "count": 0},
                       "pastes": [], "errors": {}},
    "/trigger-whatsmyname": {"username": "", "found": [], "checked": 0},
    "/trigger-thatsthem": {"candidates": [], "chosen": None},
    "/trigger-fastpeoplesearch": {"candidates": [], "chosen": None},
    "/trigger-registries": {"registries": []},
    "/trigger-judyrecords": {"cases": []},
    "/trigger-photo-collect": {"photos": [], "duplicates": [], "failures": []},
    "/trigger-maps-imagery": {"status": "error", "images": [], "failures": []},
    "/trigger-historic-imagery": {"status": "error", "images": [],
                                  "failures": []},
    "/trigger-yandex-reverse": {"results": []},
    "/trigger-evidence-capture": {"status": "error"},
    "/trigger-obituary-parse": {"parsed": {}, "poi_relationships": None},
    "/trigger-anywho": {"candidates": [], "chosen": None},
    "/trigger-idcrawl": {"background_records": [], "chosen": None},
    "/trigger-nuwber": {"candidates": [], "chosen": None},
    "/trigger-deepfind": {"username": "", "found": []},
    "/trigger-social-profile": {"found": False},
    "/trigger-bluesky": {"found": False, "candidates": []},
    "/trigger-legacy": {"candidates": [], "chosen": None, "obituary": {}},
    "/trigger-github-emails": {"username": "", "profile": None, "emails": [],
                               "noreply_emails": [], "errors": {}},
    "/trigger-email-permutations": {"generated": 0, "checked": 0,
                                    "validated": [], "unvalidated": []},
    "/trigger-xposedornot": {"email": "", "breach_names": [], "details": [],
                             "count": 0},
    "/trigger-hibp": {"email": "", "breaches": [], "pastes": [], "count": 0},
    "/trigger-socialscan": {},
    "/trigger-dorks": {"results": [], "errors": {}, "queries_run": 0},
    "/trigger-records-directory": {},
    "/trigger-reverse-image": {"image_url": "", "launchers": {}, "engines": {}},
    "/trigger-exif": {"raw": {}},
    "/trigger-beacon-name": {"status": "error"},
    "/trigger-beacon-address": {"status": "error"},
    "/trigger-merge": {"status": "error"},
    "/execute-merge-candidate": {"status": "failed", "warnings": []},
}


def _error_payload(path: str, message: str, code: str) -> Dict[str, Any]:
    """Build a contract-shaped error payload for an endpoint.

    Args:
        path: Endpoint path.
        message: Human-readable error.
        code: Machine-readable error_code.

    Returns:
        Error dict with the endpoint's skeleton keys.
    """
    payload = dict(_ERROR_SHAPES.get(path, {}))
    payload["error"] = message
    payload["error_code"] = code
    if path == "/execute-merge-candidate":
        payload["warnings"] = [message]
    return payload


def dispatch(
    path: str,
    body: Dict[str, Any],
    flowsint_token: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Run one endpoint handler under its resource lock.

    Validation failures on scraper endpoints keep the old contract
    (HTTP 200 with the endpoint's error shape, now plus
    ``error_code``) so enrichers record an incomplete result
    instead of crashing. The merge endpoints are the exception:
    every merge caller (resolve-all, post-enrichment checks, the
    chat tool, the merge enricher, the execute fallback) already
    handles HTTP errors explicitly, and a validation failure
    riding in a 200 body masqueraded as success in API logs while
    candidate generation silently produced nothing
    (2026-12-19) — so merge validation failures answer HTTP 400
    with the same error-shape body. Unavailable delegates answer
    501, merge-auth failures 401, lock timeouts 503, and
    unexpected failures a generic 500.

    Args:
        path: Endpoint path.
        body: Parsed JSON object body.
        flowsint_token: X-Flowsint-Token header value, if any.

    Returns:
        ``(status_code, payload)``.
    """
    handler = HANDLERS.get(path)
    if handler is None:
        return 404, {"error": "not found"}
    if not isinstance(body, dict):
        return 400, {"error": "JSON request body must be an object"}
    try:
        with _LOCKS.request_slot(timeout=LOCK_TIMEOUT):
            with _LOCKS.acquire(lock_for_endpoint(path), timeout=LOCK_TIMEOUT):
                result = handler(body, flowsint_token)
    except ValidationError as exc:
        status = 400 if path in _MERGE_ENDPOINTS else 200
        return status, _error_payload(path, str(exc), "validation_failed")
    except MergeAuthError as exc:
        return 401, _error_payload(path, str(exc), "merge_auth_failed")
    except DelegateUnavailable as exc:
        return 501, _error_payload(path, str(exc), "delegate_unavailable")
    except LockBusyError as exc:
        return 503, {"error": f"{exc}; retry later"}
    except Exception:  # noqa: BLE001 - generic 500, detail in logs
        logger.exception("lookup failed on %s", path)
        return 500, {"error": "internal host API error"}
    if not isinstance(result, dict):
        logger.error("handler %s returned non-dict %r", path, type(result))
        return 500, {"error": "internal host API error"}
    return 200, result


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------

def create_app() -> Any:
    """Create the FastAPI application.

    Returns:
        FastAPI app with /health and every HANDLERS endpoint.
    """
    from fastapi import Body, FastAPI, Header, Request
    from fastapi.responses import JSONResponse

    app = FastAPI(title="Flowsint host API", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def _guard(request: Request, call_next: Callable) -> Any:
        """Source allowlist, rate limit, and body-size guard."""
        client = request.client.host if request.client else ""
        if not source_allowed(client, _ALLOW_NETWORKS):
            return JSONResponse(
                {"error": "source network not allowed"}, status_code=403
            )
        if request.method == "POST":
            if _RATE.limited(client):
                retry_after = _RATE.retry_after_seconds(client)
                return JSONResponse(
                    {
                        "error": "rate limit exceeded",
                        "retry_after_seconds": round(retry_after, 3),
                    },
                    status_code=429,
                    headers={
                        "Retry-After": str(max(1, int(retry_after + 0.999)))
                    },
                )
            length = request.headers.get("content-length")
            try:
                if length is not None and int(length) > MAX_REQUEST_BYTES:
                    return JSONResponse(
                        {"error": "request body too large"}, status_code=413
                    )
            except ValueError:
                return JSONResponse(
                    {"error": "invalid Content-Length"}, status_code=400
                )
        return await call_next(request)

    @app.get("/health")
    def health() -> Dict[str, str]:
        """Public (source-restricted) health check."""
        return {"status": "ok"}

    @app.get("/")
    def root() -> Dict[str, str]:
        """Root health alias, as in the previous service."""
        return {"status": "ok"}

    def _make_endpoint(path: str) -> Callable:
        def endpoint(
            request: Request,
            payload: Any = Body(default=None),
            authorization: Optional[str] = Header(default=None),
            x_flowsint_token: Optional[str] = Header(default=None),
        ) -> Any:
            """Authenticated endpoint; sync so FastAPI threadpools it."""
            configured = _host_token()
            if not configured:
                logger.error(
                    "TPS_HOST_API_TOKEN is unset; rejecting host API requests"
                )
                return JSONResponse(
                    {"error": "host API authentication is not configured"},
                    status_code=503,
                )
            if not check_bearer(authorization, configured):
                return JSONResponse(
                    {"error": "unauthorized"}, status_code=401
                )
            content_type = (
                request.headers.get("content-type", "")
                .split(";", 1)[0].strip().lower()
            )
            if content_type != "application/json":
                return JSONResponse(
                    {"error": "Content-Type must be application/json"},
                    status_code=400,
                )
            if payload is None:
                payload = {}
            status, result = dispatch(path, payload, x_flowsint_token)
            return JSONResponse(result, status_code=status)

        endpoint.__name__ = "endpoint_" + path.strip("/").replace("-", "_")
        # This module uses postponed annotations and Request is a
        # local import, so give FastAPI resolved types explicitly;
        # otherwise it misreads `request` as a query parameter.
        endpoint.__annotations__ = {
            "request": Request,
            "payload": Any,
            "authorization": Optional[str],
            "x_flowsint_token": Optional[str],
            "return": Any,
        }
        return endpoint

    for endpoint_path in HANDLERS:
        app.post(endpoint_path)(_make_endpoint(endpoint_path))
    return app


try:
    app = create_app()
except ImportError:  # FastAPI absent: dispatch/security still usable.
    app = None  # type: ignore[assignment]
    logger.warning("fastapi not installed; HTTP app unavailable")


def main() -> None:
    """Serve the host API with uvicorn until stopped."""
    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if app is None:
        raise SystemExit(
            "fastapi/uvicorn not installed; "
            "pip install -r host-api/requirements.txt"
        )
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
