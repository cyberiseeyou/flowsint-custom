# Flowsint host API (hardened, in-repo)

FastAPI replacement for the previous out-of-repo stdlib host API.
Endpoint names and JSON shapes match the contracts the Flowsint
enrichers call (`/health`, `/trigger-*`, `/execute-merge-candidate`).
Scraper endpoints delegate to this repo's `scrapers/` modules;
CLI endpoints (Sherlock, Holehe, Maigret, Tookie, PhoneInfoga,
Blackbird) run validated argument lists with timeouts.

## Run

```bash
pip install -r host-api/requirements.txt
TPS_HOST_API_TOKEN=<shared-secret> \
  uvicorn --app-dir host-api tps_host_api:app --host 0.0.0.0 --port 8000
```

The process also needs the scraper dependencies available to the
`scrapers/` modules (Scrapling/Playwright etc.) and, for the CLI
tools, the binaries on PATH or via `SHERLOCK_BIN` / `HOLEHE_BIN` /
`MAIGRET_BIN` / `PHONEINFOGA_BIN`, plus `TOOKIE_SCRIPT` (brib.py)
and `BLACKBIRD_DIR` / `BLACKBIRD_PYTHON` for those two tools.
Unconfigured CLI tools return their normal error shape; scraper
modules that cannot be imported return an explicit HTTP 501 with
the reason (never a fabricated empty result).

## Auth and merge tokens

- Every POST requires `Authorization: Bearer $TPS_HOST_API_TOKEN`.
  Unset token = fail closed (503). Source networks are restricted
  by `TPS_HOST_API_ALLOW` (default loopback + Docker bridges +
  tailnet CGNAT), with a per-source rate limit.
- Merge endpoints (`/trigger-merge`, `/execute-merge-candidate`)
  additionally require the caller's own Flowsint JWT in
  `X-Flowsint-Token`. The host **never mints** tokens and no longer
  accepts `requester_email` impersonation. The JWT is validated
  (HS256, unexpired `exp`, `aud` when `FLOWSINT_JWT_AUD` is set,
  signature when `AUTH_SECRET` is in this process's environment)
  and passed through to the Flowsint API unchanged.
  **Caller migration required before swap:** flowsint-core
  post-enrichment review and the investigation-records route
  currently send `requester_email`; they must instead forward the
  job owner's / requesting investigator's JWT as `X-Flowsint-Token`
  (or a dedicated service-account JWT obtained via the normal
  login flow). Until then merge checks will 401 — visibly, not
  silently.

## Known delegate gaps

- `scrapers/mycase_indiana.py` is not in this repo, so
  `/trigger-mycase*` returns 501 until that module is vendored into
  `scrapers/` or provided via `TPS_HOST_API_SCRAPERS_DIR` /
  `PYTHONPATH`.
- `evidence_capture` etc. delegate to `scrapers/`; if a module's
  own dependencies are missing in the host environment, that
  endpoint 501s with the import reason.
- `file_path` / `image_path` inputs (exif, yandex) are refused
  unless `TPS_HOST_API_FILE_ROOT` is set, and then must resolve
  under that root. URL inputs are unaffected.

## Deployment swap (do not skip steps)

1. Land the caller migration above (X-Flowsint-Token) in
   flowsint-core/api and deploy it to SER6 + Celery first; the old
   host API ignores the extra header, so this is safe pre-swap.
2. On Kali, install `host-api/requirements.txt` into the host
   service venv; set env: `TPS_HOST_API_TOKEN` (same value the
   enrichers use), CLI binary paths, `BLACKBIRD_DIR`,
   `TOOKIE_SCRIPT`, `TPS_CAPTURE_DIR`, `FLOWSINT_API_BASE`.
   Optionally set `AUTH_SECRET` in the host process env to enable
   local JWT signature verification (the Flowsint API verifies
   regardless).
3. Start the new service on a spare port (e.g. 8001), run
   `tests/test_host_api_hardening.py`, then smoke `/health`, one
   stateless CLI endpoint, one Chrome endpoint, and one merge call
   with a real investigator JWT against the spare port.
4. Point the systemd unit / launcher at
   `uvicorn --app-dir <repo>/host-api tps_host_api:app` on port
   8000 and restart only the host API. Keep the old service files
   untouched for rollback (restore the old unit command).
5. Watch the first enrichment runs: 501s name the missing delegate,
   401s on merge mean a caller still sends `requester_email`.
