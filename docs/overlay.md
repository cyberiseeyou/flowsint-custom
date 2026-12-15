# Overlay, canonical sources, and drift

Audit date: 2026-12-15, at `8aaed1d` (`feat/advanced-collections`).
This page records which copy of duplicated code is canonical, how
to deploy, and how drift is detected. It exists because the tree
carried three overlapping layouts and no in-repo deploy tooling:
there was **no `setup.sh`, no `host-api/`, and no `tps_project/`**
in this repo (claims that `setup.sh` deploys
`docker/patches/collections` + `scrapers/` describe the separate
`flowsint-custom` mirror, not this tree).

## Canonical sources

Deploy and edit **only** these:

| Tree | Role |
| --- | --- |
| `flowsint-api/` | API package |
| `flowsint-app/` | Frontend |
| `flowsint-core/` | Core services, graph, chat, review |
| `flowsint-enrichers/` | Enricher package (canonical where it overlaps `enrichers/`) |
| `flowsint-types/` | Shared types and shared modules |
| `enrichers/` | Host-side enricher overlay, in its own layout |
| `scrapers/` | Host-side scrapers (real-Chrome/CDP pattern) |

`enrichers/` and `scrapers/` keep their own layout. They are
**never copied over the packages**: where `enrichers/<path>` and
`flowsint-enrichers/src/flowsint_enrichers/<path>` both exist,
the package copy is canonical and newer (see divergence below).

## Deprecated: `docker/patches/`

`docker/patches/` — including `docker/patches/collections/` and
the top-level `docker/patches/chat_service.py` /
`chat_tools.py` — is a **deprecated mirror**. Do not edit it, do
not deploy from it, and do not add files to it. It is kept (not
deleted) until a deliberate cleanup removes it; nothing in
`docker-compose*.yml`, the Dockerfiles, or the `Makefile`
references it.

`docker/patches/collections-deletions.txt` is the one part still
in active use: the deploy tool reads it to remove stale upstream
modules (the `to_*` enricher shadows, tutorial/sidebar files)
from a target checkout.

### Divergence measured 2026-12-15

`docker/patches/collections/` vs the canonical top-level tree
(376 tracked mirror files):

- **352 identical**
- **20 differ** — in every case the canonical copy is newer or
  larger. Critical examples:
  - `flowsint-core/.../services/post_enrichment_review.py`
    (canonical 1826 lines vs mirror 1805)
  - `flowsint-core/.../core/graph/service.py`
    (1289 vs 930)
  - `flowsint-core/.../services/chat_tools.py` (6543 vs 6116),
    `chat_service.py` (1053 vs 890),
    `merge_execution_service.py` (1643 vs 1216),
    `enrichment_gate.py` (692 vs 399),
    `review_service.py`, `sketch_service.py`,
    `sketch_commands_service.py`, `name_variant_backfill.py`,
    `enrichment_job_service.py`, `execution_guard.py`,
    `dossier_generation.py`, `celery.py`
  - `flowsint-api/app/api/routes/investigation_records.py`
    (698 vs 691), `sketches.py` (537 vs 532)
  - `flowsint-app/.../details-panel/details-panel.tsx`
    (1196 vs 1160). Note `document-viewer.tsx` exists **only**
    in the canonical tree — deploying from the mirror would
    lose it.
  - `flowsint-core/.../services/name_normalization.py`: the
    mirror holds the old full implementation; canonical core is
    a re-export shim over `flowsint_types` (below).
  - `flowsint-enrichers/.../email/email_to_emailrep.py`,
    `flowsint-enrichers/tests/test_flm_retirement.py`
- **4 mirror files have no canonical counterpart** — the stale
  `to_tps.py` shadows under `email/`, `individual/`,
  `location/`, `phone/`, already listed in
  `collections-deletions.txt`.

Top-level `docker/patches/chat_service.py` (890 lines) and
`chat_tools.py` (6116) likewise mirror older core services
(1053 / 6543 lines canonical).

`enrichers/` vs `flowsint-enrichers` package (75 overlay files):
68 identical, **7 differ** with the package newer —
`individual_to_beacon.py`, `individual_to_coresidence.py`,
`individual_to_dossier.py` (package 261 vs overlay 151 lines),
`individual_to_email_permutations.py`, `individual_to_ftn.py`
(520 vs 437), `individual_to_tps.py`, `osint_common.py`.
Deploying the overlay over the package would regress dossier
and FTN; the deploy tool therefore preserves layout instead.

## Deploy

```bash
./setup.sh --dry-run                       # preview + counts
./setup.sh --dry-run --manifest manifest.sha256
./setup.sh --target /path/to/checkout      # real deploy
./setup.sh --check-drift
# equivalently: scripts/deploy_overlay.sh ...
```

- Copies the seven canonical trees, preserving layout, excluding
  `__pycache__`, `node_modules`, `.venv`, `.env*`, `*.pyc`,
  `*.bak*`.
- Writes a SHA-256 checksum manifest with `--manifest FILE`
  (`-` for stdout). Verify a deploy with
  `sha256sum -c manifest.sha256` inside the target.
- Removes every path in `collections-deletions.txt` from the
  target (absolute/`..` entries are refused).
- Refuses to deploy without `--target`, onto `/`, or onto the
  source tree itself. A bare `./setup.sh` is a dry-run preview.

## Drift check

```bash
python3 scripts/check_overlay_drift.py           # CI mode
python3 scripts/check_overlay_drift.py --strict  # full report
python3 scripts/check_overlay_drift.py --json
python3 scripts/check_overlay_drift.py --allowlist extra.txt
```

Compares every `docker/patches/collections/**` file with its
canonical counterpart, `docker/patches/*.py` with the core
services, and `enrichers/**` with the package copies, and
verifies the shared-module shim (below). Pre-existing divergence
is recorded as a baseline allowlist inside the script, with a
reason per path, so CI fails on **new** drift rather than being
permanently red. `--strict` ignores the allowlist — at audit
time it reports the 20 + 4 + 2 + 7 paths above. Remove baseline
entries as mirrors are refreshed or deleted; do not add entries
to silence new drift without a reason.

## Shared modules

### Name normalization — one implementation

Canonical: **`flowsint-types/src/flowsint_types/name_normalization.py`**.

- `flowsint-core/.../services/name_normalization.py` — already a
  re-export shim over `flowsint_types`.
- `scrapers/name_normalization.py` — was a hand-synced full copy
  and had drifted (123 diff lines: it lacked the canonical
  suffix-collapsing and court-caption parsing). It is now a
  re-export shim: it imports `flowsint_types.name_normalization`
  when the package is available, otherwise loads the canonical
  file by relative path from the checkout, and fails loudly if
  neither exists. Existing `import name_normalization` scraper
  imports are unchanged. Consequence: `scrapers/` must be
  deployed with the canonical layout around it (the deploy tool
  does this); copying `scrapers/` alone to a bare directory is
  unsupported.
- Enrichers import `flowsint_types.name_normalization` directly
  (e.g. FTN, Beacon, email permutations) or via core's shim.

### Person verification — single copy, host-side

Canonical and only copy: **`scrapers/person_verification.py`**
(~92 KB, the identity-verification gate). There is no
`flowsint-types` duplicate. Scrapers import it as a sibling
module (`import person_verification as pv`); core's
`exclusion_service.py` mirrors its fingerprint semantics in a
comment-referenced reimplementation. Moving it into a package
would require changing every scraper import and the host-API
boundary, so it stays host-side; do not create a second copy —
if container code needs the gate, import or port deliberately
and delete the other copy in the same change.

### FTN

`scrapers/ftn.py` is the host scraper; the enricher entrypoints
are `flowsint-enrichers/.../individual/individual_to_ftn.py`
(canonical) and the stale `enrichers/individual/individual_to_ftn.py`
overlay. Edit the package copy.

## CI

`.github/workflows/tests.yml` runs: the existing Python test
suite (`make test`), the overlay drift check + deploy dry-run,
frontend vitest (blocking; 144 tests passing at audit time),
and non-blocking lint/type jobs. Ruff and mypy are
**non-blocking initially** because the baselines are large —
ruff's critical set (`E9,F63,F7,F82`, configured in the root
`pyproject.toml`) reported 273 `F821` findings, mypy reported
739 errors in `flowsint-types` alone, and frontend
`tsc --noEmit` reported 92 errors at audit time. Ruff on the
new overlay tooling itself is blocking. Burn the baselines down
per package, then flip each job to blocking; do not widen the
ruff select list until the critical set is clean.
