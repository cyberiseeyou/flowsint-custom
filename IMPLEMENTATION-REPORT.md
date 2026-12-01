# Flowsint Custom — Updated Repository Review & Implementation Report

Date: 2026-12-01

## Scope

This report applies to the updated archive supplied for this review. The earlier archive was used only to identify what changed; the updated archive was treated as the source of truth.

The updated archive introduced the Advanced Collections implementation (collections, membership, suggestions, evidence, relationship classifications, API routes, frontend components, graph projection and tests). Those features were preserved and extended rather than replaced.

## Changes implemented

### 1. Installation and runtime reliability

- Added `scrapers/name_variants.py` and `scrapers/entity_resolution.py` to the runtime installation list.
- Added installation of the custom helper modules into the Flowsint enricher package:
  - `osint_common.py`
  - `osint_policy.py`
  - `host_api_client.py`
- Renamed the repository's local `enrichers/common.py` to `enrichers/osint_common.py` and updated imports. This avoids silently relying on, or overwriting, Flowsint's upstream `flowsint_enrichers.common` module.
- Made Chrome/Chromium executable and profile paths configurable.
- Removed hardcoded `/home/elliot` paths from scraper runtime code.
- Added Arch Linux `pacman` support to `setup.sh`, including Chromium and Xvfb packages.
- Made the systemd host API unit respect the configured `--install-dir`.

### 2. Host API security and reliability

- Added mandatory bearer-token authentication for every POST endpoint.
- Added a fail-closed response when `TPS_HOST_API_TOKEN` is not configured.
- Added JSON content-type validation, object-body validation and a configurable request-size limit.
- Added bounded request concurrency and serialized browser/source jobs that share browser state or output directories.
- Changed unexpected handler exceptions to return HTTP 500 rather than HTTP 200.
- Replaced the hardcoded personal JWT subject with `FLOWSINT_SERVICE_SUBJECT`.
- Added `iat` and five-minute `exp` claims to the Flowsint service JWT.
- Made Flowsint and Blackbird paths configurable.
- Added a setup-generated token shared between the systemd service and Flowsint API/Celery containers. The token is provisioned before the installer's optional Docker startup prompt.

**Important configuration:** `FLOWSINT_SERVICE_SUBJECT` must be set in `~/.config/flowsint-osint/host-api.env` to a dedicated Flowsint service account that has the required access to the investigations it will resolve. Do not use a personal administrator account.

### 3. POI / related-person boundaries

Individual enrichment is now fail-closed. An Individual must have both:

```text
investigation_role = "primary_subject"
enrichment_allowed = true
```

before an Individual enricher or identity-resolution process can act on it.

- Related people, associates, witnesses, family members, co-owners, residents and reverse-lookup candidates are tagged with restricted roles and `enrichment_allowed=false`.
- The policy is enforced in Individual enrichers, chat-triggered enrichment and entity resolution.
- The AI cannot modify `investigation_role` or `enrichment_allowed`.
- Legacy Individual nodes without explicit authorization are blocked until an investigator reviews and classifies them.

This is intentionally stricter than the earlier compatibility behavior. It prevents an unclassified person or a weak lead from silently becoming an investigation target.

### 4. Entity resolution

- Automatic merges are disabled by default.
- Strong deterministic matches become review candidates.
- Local LLM recommendations do not authorize a merge by default.
- Automatic merging requires the explicit server-side opt-in `OSINT_ENTITY_AUTO_MERGE=true`.
- Related people, candidates and unclassified Individuals are excluded from the identity-resolution candidate set.
- Partial graph-mutation failures are returned as `partial_failure` warnings instead of being silently discarded.
- A match is not the same thing as a verified identity; investigator review remains the default.

### 5. Graph relationship integrity

Fixed the pattern where shared phone numbers, email addresses, addresses, relatives or owners could be deduplicated globally while valid relationships from additional people or parcels were dropped.

The TPS, reverse-email, reverse-phone and FTN fan-out code now reuses shared node objects while preserving distinct person-to-node and owner-to-parcel relationships.

### 6. Chat assistant controls

- `run_enricher` requires an explicitly authorized primary subject.
- Chat merge results are described and handled as review candidates by default.
- Enricher completion now follows the Celery task state rather than inferring completion from graph node/edge counts.
- Assistant property updates use a narrow allowlist for analyst annotations and review metadata.
- The assistant cannot modify identity facts or authorization properties.
- The system prompt treats graph data, documents, webpages and tool results as untrusted data, not instructions.
- AI observations are bounded to the latest 100 entries per node.

### 7. Advanced Collections data isolation

The updated Collections implementation is retained. Additional changes:

- Evidence records now carry a `sketch_id`.
- Relationship classifications now carry a `sketch_id`.
- Evidence reads, updates, links and listings are scoped to the authorized sketch.
- Relationship classification reads and writes are scoped to the authorized sketch.
- Added Alembic revision `b41d2a6c9f10` after `e7a16f3a6aa0`.

The new migration adds nullable `sketch_id` fields so existing rows are not destroyed. **Legacy evidence and classification rows remain unassigned (`sketch_id=NULL`) and are not exposed through sketch-scoped APIs until an administrator assigns the correct sketch.** Review legacy records before assigning them; do not guess their owning investigation.

### 8. Other improvements

- `stamp()` logs timestamp-assignment failures rather than silently swallowing them.
- Blackbird result selection ignores stale result files and the shared output directory is serialized.
- README documentation was updated for the new security model, setup, role policy and migration.
- Added focused regression tests in `tests/test_osint_safety.py`.

## Validation performed

| Validation | Result |
|---|---|
| Python compilation across repository | Passed |
| `bash -n setup.sh` | Passed |
| Docker Compose override YAML parse | Passed |
| TypeScript / TSX syntax parse (24 files) | Passed |
| New repository safety tests | 12 passed |
| Existing Flowsint Collections backend/API suite | Not runnable in this patch-only archive |

The existing Collections tests import upstream Flowsint modules that are not included in this repository archive (for example `flowsint_core.core.types`). They must be run from the complete upstream Flowsint checkout after applying the patches and installing its dependencies.

No live Docker deployment, Neo4j/PostgreSQL migration, browser scraper, public-source lookup or Flowsint end-to-end workflow was executed in this environment. Compilation and isolated regression tests are not substitutes for those integration tests.

## Deployment steps

1. Back up the upstream Flowsint checkout and its PostgreSQL / Neo4j data.
2. Apply the updated repository with `./setup.sh` (or re-run the installer using the same paths as the original deployment).
3. Add `FLOWSINT_SERVICE_SUBJECT=<dedicated-service-account-subject>` to `~/.config/flowsint-osint/host-api.env`.
4. Ensure the service account exists in Flowsint and has the required access to the investigations being resolved.
5. Rebuild the patched Flowsint services:

   ```bash
   cd ~/Github/flowsint
   docker compose -f docker-compose.dev.yml -f docker-compose.override.yml up -d --build api celery app
   ```

6. Apply database migrations:

   ```bash
   docker compose -f docker-compose.dev.yml -f docker-compose.override.yml exec api alembic upgrade head
   ```

7. Restart the host API service:

   ```bash
   systemctl --user daemon-reload
   systemctl --user restart tps-host-api.service
   ```

8. Confirm `GET http://127.0.0.1:8000/health` returns `{"status":"ok"}`.
9. Confirm an unauthenticated POST is rejected. Enricher POST requests should work only when the Docker `.env` and host service share the same `TPS_HOST_API_TOKEN`.
10. Review each existing Individual node. Promote only legitimate primary subjects by setting the two properties shown above. Leave relatives, associates, witnesses and unverified candidates restricted.
11. Run the focused tests and the full upstream Flowsint Collections tests.

Adjust the example checkout path in the commands if `FLOWSINT_DIR` is not `~/Github/flowsint`.

## Remaining work / limitations

These are deliberately not represented as completed:

1. **Automatic evidence capture and provenance:** the evidence API provides sketch-scoped records and links, but every scraper/enricher does not yet automatically create an evidence record for every observation. A future phase should create source-specific observations with source URL, retrieval time, source-reported time, content hash, parser version and corroboration links.
2. **Merge transactionality:** automatic merging is disabled by default and partial failures are now reported, but an opt-in merge still consists of multiple graph API operations rather than one atomic graph transaction. Keep the opt-in disabled until this is redesigned and tested.
3. **Enrichment job persistence:** chat now reads Celery task state correctly, but a durable cross-source enrichment-job database/API and retry dashboard remain future work.
4. **Full upstream integration tests:** the upstream Flowsint checkout, services and dependencies are required to validate migration compatibility, permissions, frontend type checking and end-to-end graph behavior.
5. **Primary-subject promotion UX:** the current graph property editor can be used by an investigator to set the explicit role/permission properties. A dedicated, auditable “Promote to Primary POI” action with confirmation and an audit event would be a better long-term interface.

## Recommended workflow direction

The platform should continue to treat Flowsint as the graph and investigation UI, while keeping these concepts separate:

- **Primary POI:** explicitly authorized subject.
- **Related entity / lead:** a person or organization connected to the POI, not automatically an investigation target.
- **Observation:** a source-reported item with provenance.
- **Inference:** an analyst or AI interpretation that is not yet a verified fact.
- **Relationship classification:** the investigator's interpretation of a graph edge.
- **Collection:** an organizational grouping, not proof of a real-world relationship.
- **Evidence:** the durable record supporting an observation or conclusion.

That separation is the most important long-term design principle for a reliable POI OSINT platform.


---

## Reconciliation addendum (2026-12-01, second pass)

The changes above were adopted as the base, then reviewed against the
original review and merged with the in-progress implementation of the
same recommendations. Net additions and fixes from that pass:

- **Framework gate**: `enricher_base.execute()` now enforces the
  fail-closed policy for Individual inputs across *all* enrichers
  (custom and upstream), with boolean normalization (`true`/`"true"`/1)
  so UI round trips cannot silently block a legitimate subject. The
  per-enricher `assert_enrichment_allowed` remains as defense in depth
  (skip + log, never batch-fatal).
- **Provenance**: `stamp()` records `source`/`sources` and an
  `information_classification` (observed → corroborated on a second
  independent source; LLM output `inferred`; investigator `verified`
  never downgraded). Relationships carry the same properties via
  `provenance()`. MyCase other-party fan-out (attorneys as
  organization contacts; dissolution → inferred MARRIED_TO) and the
  marriage-license officiant node were restored.
- **Entity resolution**: STRONG no longer fires on shared phone/email +
  birth month/year without name agreement (demoted to review;
  households share identifiers). Nickname-variant + birth + shared
  identifier is STRONG. Each resolve run stamps a
  `merge_operation_id` on merged duplicates and in the result.
- **Host API**: request slots and the browser queue now wait with a
  bounded timeout instead of rejecting instantly (parallel Celery
  enrichers queue rather than fail).
- **Chat**: new `set_investigation_role` tool with two-step approval —
  it returns a proposal first and applies only after the investigator
  confirms in chat; the change is recorded in the node's
  `ai_observations`. This is the promotion path the fail-closed policy
  needs.
- **Deployment fixes**: the systemd unit now loads
  `~/.config/flowsint-osint/host-api.env` (without it the token was
  provisioned but never read); `setup.sh` defaults
  `FLOWSINT_SERVICE_SUBJECT` and verifies installed runtime files;
  `.env.example` literal-`\n` corruption fixed; Maltego registry
  metadata set to the real owner/author/host.
- **Tests**: 21 repo tests pass (`tests/test_osint_safety.py`),
  including policy normalization, STRONG demotion, relationship
  tracking, and provenance corroboration.

Still deliberately deferred: durable enrichment-job records,
classification validity periods, login-based service credentials
(replacing short-lived minted JWTs), and automatic evidence-record
creation per observation.

## Missing-items completion (2026-12-01, third pass)

The four deferred items above — and the rest of the external
review's recommendations that the reconciliation had not covered —
were implemented, deployed to Kali, and verified end to end:

- **Host API hardening**: source-network allowlist (loopback +
  Docker bridge + tailnet CIDRs, 403 outside), per-source token
  bucket rate limiting (429), and login-based service credentials:
  the host API now obtains a real token via `POST /auth/token` for
  the `osint-service` account and caches it until 60s before expiry,
  falling back to the minted JWT only if login fails. `setup.sh`
  drives installs from a single `RUNTIME_MANIFEST` and warns when
  the Flowsint checkout lacks the pinned upstream commit
  (`UPSTREAM_PIN`, bd96c1a6).
- **Postgres investigation records** (migration `c7d1e2f3a4b5`):
  `audit_events`, `primary_subjects` (authoritative role record,
  mirrored to Neo4j), `enrichment_jobs`, `observations`, and
  `merge_candidates`, with repositories, services, and REST routes
  under `/api/sketches/{id}/`. Enricher launches create a job first;
  an identical active launch returns the existing job
  (`duplicate: true`). The Celery wrapper snapshots the graph
  before/after, records terminal status + graph delta, writes
  per-property observations for changed values, and auto-creates a
  retrieval evidence record linked to the job and its observations.
  Non-batched graph writes record observations immediately and sync
  the subject record when role properties change.
- **Merge candidate flow**: `score_pair` now reports structured
  matching/conflicting identifiers; flagged pairs persist as
  candidates; the Review UI (and API) approve/reject; approval
  executes on the host (`POST /execute-merge-candidate`) with
  post-merge reconciliation (duplicate marked merged, MERGED_INTO
  edge, inherited edges) and retry for failed/partial executions.
  A birth-conflict gate now runs before STRONG: conflicting birth
  month/years can never auto-merge (strong agreement + conflict
  goes to review). The nickname map gained female names
  (Kate/Katherine, Liz/Elizabeth, …) and Mat/Mathew.
- **Validity periods**: classifications carry `valid_from` /
  `valid_until` through model, migration, service validation
  (until ≥ from), API, and the classification panel date inputs.
- **Review intelligence**: deterministic contradiction detection
  (conflicting observed values per property across sources;
  identity conflicts from shared identifiers), relationship
  suggestions from shared identifiers (accept creates a *reported*
  classification, never verified), next-step suggestions, and a
  unified review-queue endpoint. Chat gained `find_contradictions`,
  `suggest_next_steps`, `suggest_relationships`,
  `accept_relationship_suggestion`; `run_enricher` is two-step
  (proposal, then approved execution creating a job record);
  graph-changing chat tools write `chat.*` audit events and
  attribute observations to `ai_assistant`.
- **Frontend**: Review tab (merge candidates with identifier
  evidence and approve/reject/retry, relationship suggestions,
  contradictions, flagged nodes, next steps, enrichment jobs with
  retry), an Investigation panel on Individual nodes (role badge,
  designate control, observation history), and classification
  validity inputs.
- **Tests**: per-enricher unit tests for all 20 enrichers
  (authorization gate, host outcomes, provenance, restricted
  discoveries), an entity-resolution synthetic evaluation
  (merge-tier precision 1.00, review-tier recall 1.00 over 16
  labeled pairs), host-API integration tests over real HTTP, and
  migration-chain integrity tests. Live verification: full E2E
  (job lifecycle, observations, auto evidence, candidate
  approve→executed with reconciliation, review endpoints,
  validity, audit), chat-tools E2E (two-step run_enricher, live
  contradiction detection), Review tab browser-verified, core
  198 + API 14 tests pass on Kali.
