#!/usr/bin/env python3
"""Maltego transform server (maltego-transforms SDK) for the TPS lookup.

Serves its own /seed discovery endpoint — no TDS needed. Maltego
Desktop adds it as a local/internal hub item with the seed URL.

The advertised root URL comes from TPS_ROOT_URL (default
https://100.76.40.93:3000, the Kali tailnet address). When Maltego
runs on this same box, set TPS_ROOT_URL=http://127.0.0.1:3000 and
MALTEGO_SERVER_HTTP_ADDR=127.0.0.1 in the service file: some Maltego
plans only allow localhost seed URLs, and plain HTTP on loopback needs
no certificate trust setup. The URL scheme selects HTTP vs HTTPS.

Run from this directory:

    .venv-sdk/bin/python sdk_server.py

Environment overrides (MALTEGO_SERVER_* prefix) take precedence over
the values below; see maltego.model.server for the full list.
"""

from __future__ import annotations

import os
from pathlib import Path

import flowsint_entities  # noqa: F401  (import registers the custom entities)
import sdk_transforms  # noqa: F401  (import runs the @register_transform decorators)
from maltego.server import MaltegoServerSettings, ServerHTTPSettings, run_server

BASE_DIR = Path(__file__).resolve().parent
CERT_DIR = BASE_DIR / "certs"

# The URL advertised in discovery responses — Maltego connects back to
# this address for transform runs. Override with TPS_ROOT_URL.
# Default: the Kali tailnet address. Use http://127.0.0.1:3000 when
# Maltego runs on this same box (some Maltego plans only allow
# localhost seed URLs); the URL scheme selects HTTP vs HTTPS.
ROOT_URL = os.environ.get("TPS_ROOT_URL", "https://100.76.40.93:3000")
USE_HTTPS = ROOT_URL.startswith("https://")
HTTP_ADDR = os.environ.get("MALTEGO_SERVER_HTTP_ADDR", "0.0.0.0")

if __name__ == "__main__":
    settings = MaltegoServerSettings(
        server_name="TPS Maltego Transforms",
        ns="conder.tps",
        author="Mathew Conder",
        version="1.0.0",
        http_settings=ServerHTTPSettings(
            protocol="https" if USE_HTTPS else "http",
            http_addr=HTTP_ADDR,
            http_port=3000,
            # Advertised in discovery responses so Maltego connects back
            # to this address. Override with TPS_ROOT_URL.
            root_url=ROOT_URL,
        ),
    )

    run_kwargs: dict = {
        "settings": settings,
        "host": HTTP_ADDR,
        "port": 3000,
        "ssl": USE_HTTPS,
    }
    if USE_HTTPS:
        run_kwargs["ssl_cert_file"] = str(CERT_DIR / "server.crt")
        run_kwargs["ssl_key_file"] = str(CERT_DIR / "server.key")
    run_server(**run_kwargs)
