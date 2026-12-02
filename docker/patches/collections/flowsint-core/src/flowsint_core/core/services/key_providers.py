"""Provider key catalog, status computation, and validation.

Enrichers declare ``vaultSecret`` params in their params schema;
this module turns those declarations into the provider catalog
the Vault settings page renders, computes per-user configured
status (vault first, environment fallback — the same order
``Enricher.resolve_params`` uses at runtime), and runs cheap
provider validation calls for "Test connection".

Secrets discipline: key values are only ever passed to the
provider's own validation endpoint over HTTPS headers, never
logged, never returned to callers.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

#: Display names for known key names (fallback: derived).
PROVIDER_DISPLAY_NAMES: Dict[str, str] = {
    "EMAILREP_API_KEY": "EmailRep",
    "HIBP_API_KEY": "Have I Been Pwned",
    "WHOXY_API_KEY": "Whoxy",
    "DEHASHED_API_KEY": "DeHashed",
    "DEHASHED_EMAIL": "DeHashed",
    "C99_API_KEY": "C99.nl",
    "PDCP_API_KEY": "ProxyNova COMB",
    "WHOISXML_API_KEY": "WhoisXML API",
    "ETHERSCAN_API_KEY": "Etherscan",
    "VERIPHONE_API_KEY": "Veriphone",
    "SECURITYTRAILS_API_KEY": "SecurityTrails",
    "SHODAN_API_KEY": "Shodan",
    "VIRUSTOTAL_API_KEY": "VirusTotal",
    "OPENAI_API_KEY": "OpenAI",
    "MISTRAL_API_KEY": "Mistral",
}

#: Key sources, in resolution order.
SOURCE_VAULT = "vault"
SOURCE_ENV = "env"
SOURCE_MISSING = "missing"

_VALIDATION_TIMEOUT_SECONDS = 10
_VALIDATION_USER_AGENT = "flowsint-osint/1.0 (+local investigator tooling)"


def provider_display_name(key_name: str, declared: Optional[str] = None) -> str:
    """Return the human-readable provider name for a key.

    Args:
        key_name: Vault key name (e.g. ``EMAILREP_API_KEY``).
        declared: Provider name declared in the params schema, if
            any; wins over the built-in map.

    Returns:
        Display name for UI cards and launch-dialog hints.
    """
    if declared:
        return declared
    if key_name in PROVIDER_DISPLAY_NAMES:
        return PROVIDER_DISPLAY_NAMES[key_name]
    base = key_name
    for suffix in ("_API_KEY", "_APIKEY", "_TOKEN", "_KEY", "_SECRET"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base.replace("_", " ").title() or key_name


def required_keys_from_schema(
    params_schema: Optional[Iterable[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Extract vaultSecret key declarations from a params schema.

    Args:
        params_schema: Enricher params schema entries.

    Returns:
        One ``{name, provider, required}`` dict per vaultSecret
        param, in declaration order.
    """
    keys: List[Dict[str, Any]] = []
    for param in params_schema or []:
        if param.get("type") != "vaultSecret":
            continue
        name = str(param.get("name") or "").strip()
        if not name:
            continue
        keys.append(
            {
                "name": name,
                "provider": provider_display_name(name, param.get("provider")),
                "required": bool(param.get("required", False)),
            }
        )
    return keys


def key_status(key_name: str, in_vault: bool) -> Tuple[bool, str]:
    """Compute configured status for one key name.

    Mirrors runtime resolution: vault first, then the
    environment variable of the same name.

    Args:
        key_name: Vault key / environment variable name.
        in_vault: Whether the user has this key in their vault.

    Returns:
        ``(configured, source)`` where source is ``vault``,
        ``env``, or ``missing``.
    """
    if in_vault:
        return True, SOURCE_VAULT
    if os.environ.get(key_name):
        return True, SOURCE_ENV
    return False, SOURCE_MISSING


def annotate_required_keys(
    params_schema: Optional[Iterable[Dict[str, Any]]],
    vault_key_names: Iterable[str],
) -> List[Dict[str, Any]]:
    """Attach per-user configured status to declared keys.

    Args:
        params_schema: Enricher params schema entries.
        vault_key_names: Key names present in the user's vault.

    Returns:
        ``required_keys`` entries: ``{name, provider, required,
        configured, source}``.
    """
    vault_names = set(vault_key_names)
    annotated: List[Dict[str, Any]] = []
    for key in required_keys_from_schema(params_schema):
        configured, source = key_status(key["name"], key["name"] in vault_names)
        annotated.append({**key, "configured": configured, "source": source})
    return annotated


def build_provider_catalog(
    enricher_metadata: Iterable[Dict[str, Any]],
    vault_key_names: Iterable[str],
) -> List[Dict[str, Any]]:
    """Build the Vault page's provider catalog from enrichers.

    Args:
        enricher_metadata: Enricher metadata dicts carrying
            ``name`` and ``params_schema``.
        vault_key_names: Key names present in the user's vault.

    Returns:
        One entry per distinct key name: ``{key_name, provider,
        required, configured, source, enrichers, testable}``,
        sorted by provider then key name. ``required`` is True
        when any enricher requires the key.
    """
    vault_names = set(vault_key_names)
    by_key: Dict[str, Dict[str, Any]] = {}
    for metadata in enricher_metadata:
        enricher_name = str(metadata.get("name") or "")
        for key in required_keys_from_schema(metadata.get("params_schema")):
            entry = by_key.setdefault(
                key["name"],
                {
                    "key_name": key["name"],
                    "provider": key["provider"],
                    "required": False,
                    "enrichers": [],
                },
            )
            entry["required"] = entry["required"] or key["required"]
            if enricher_name and enricher_name not in entry["enrichers"]:
                entry["enrichers"].append(enricher_name)
    catalog: List[Dict[str, Any]] = []
    for entry in by_key.values():
        configured, source = key_status(entry["key_name"], entry["key_name"] in vault_names)
        catalog.append(
            {
                **entry,
                "enrichers": sorted(entry["enrichers"]),
                "configured": configured,
                "source": source,
                "testable": entry["key_name"] in _VALIDATORS,
            }
        )
    catalog.sort(key=lambda item: (item["provider"].lower(), item["key_name"]))
    return catalog


def _http_get(
    url: str, headers: Dict[str, str]
) -> Tuple[int, Dict[str, Any]]:
    """GET a URL, returning (status, parsed JSON body or {}).

    Args:
        url: HTTPS URL.
        headers: Request headers (may carry the key; never logged).

    Returns:
        Tuple of HTTP status (0 on transport failure) and the
        JSON body dict ({} when unparsable).
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": _VALIDATION_USER_AGENT, **headers}
    )
    try:
        with urllib.request.urlopen(
            request, timeout=_VALIDATION_TIMEOUT_SECONDS
        ) as response:
            status = response.status
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
    except Exception:
        return 0, {}
    try:
        parsed = json.loads(body)
    except Exception:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def _validate_emailrep(api_key: str) -> Dict[str, Any]:
    """Validate an EmailRep key with one authenticated lookup.

    EmailRep's unauthenticated API is disabled: a keyless or
    rejected call returns 429 ("unauthenticated API is currently
    disabled"), while an accepted key returns 200. That makes a
    single lookup a reliable validity probe.

    Args:
        api_key: Candidate key value (never logged).

    Returns:
        ``{valid, detail}``; ``valid`` is None when the probe is
        inconclusive (transport failure, unexpected status).
    """
    status, payload = _http_get(
        "https://emailrep.io/test@example.com",
        {"Accept": "application/json", "Key": api_key},
    )
    if status == 200:
        return {"valid": True, "detail": "EmailRep accepted the key."}
    if status == 429 and "disabled" in str(payload.get("reason") or "").lower():
        return {
            "valid": False,
            "detail": (
                "EmailRep rejected the key (unauthenticated API "
                "disabled response). Check the key value."
            ),
        }
    if status in (401, 403):
        return {"valid": False, "detail": f"EmailRep returned HTTP {status}."}
    if status == 429:
        return {
            "valid": None,
            "detail": "EmailRep rate-limited the probe; try again shortly.",
        }
    return {
        "valid": None,
        "detail": f"EmailRep probe inconclusive (HTTP {status or 'no response'}).",
    }


def _validate_hibp(api_key: str) -> Dict[str, Any]:
    """Validate a Have I Been Pwned key with one account lookup.

    Args:
        api_key: Candidate key value (never logged).

    Returns:
        ``{valid, detail}``; 200/404 mean the key authenticated,
        401 means it did not, anything else is inconclusive.
    """
    status, _payload = _http_get(
        "https://haveibeenpwned.com/api/v3/breachedaccount/test@example.com",
        {"hibp-api-key": api_key},
    )
    if status in (200, 404):
        return {"valid": True, "detail": "Have I Been Pwned accepted the key."}
    if status == 401:
        return {"valid": False, "detail": "Have I Been Pwned rejected the key."}
    return {
        "valid": None,
        "detail": f"HIBP probe inconclusive (HTTP {status or 'no response'}).",
    }


#: Cheap validation probes by key name. Providers without a safe
#: probe report ``supported: False`` instead of guessing.
_VALIDATORS: Dict[str, Callable[[str], Dict[str, Any]]] = {
    "EMAILREP_API_KEY": _validate_emailrep,
    "HIBP_API_KEY": _validate_hibp,
}


def validate_key(key_name: str, api_key: str) -> Dict[str, Any]:
    """Run the provider validation probe for a key, if one exists.

    Args:
        key_name: Vault key name.
        api_key: Resolved key value (never logged or returned).

    Returns:
        ``{supported, valid, detail}`` — ``valid`` is True/False
        for a decisive probe, None when inconclusive or
        unsupported.
    """
    validator = _VALIDATORS.get(key_name)
    if validator is None:
        return {
            "supported": False,
            "valid": None,
            "detail": (
                "No cheap validation call is available for this "
                "provider; the key is verified on first use."
            ),
        }
    result = validator(api_key)
    return {"supported": True, **result}
