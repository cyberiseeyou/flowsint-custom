# USPS address validation (`location_to_usps`)

Verified 2026-12-15. This enricher standardizes a Location
address USPS-style and, only with Mat-approved USPS API
credentials configured, validates deliverability against the
USPS Addresses API v3.

## Access findings (why there is no scraper)

- The public ZIP Code Lookup page (tools.usps.com) is a manual,
  one-address-at-a-time consumer tool. USPS provides the
  Addresses API as the programmatic route, and the consumer
  form is CAPTCHA / rate-limit protected. Automating it would
  bypass the sanctioned route, so this enricher does **not**
  scrape or drive USPS pages (no Chrome/CDP automation).
- The legacy Web Tools XML APIs were retired **2026-01-25**
  (USPS Web Tools tech-docs page:
  `usps.com/business/web-tools-apis/documentation-updates.htm`).
- The current Addresses API is `GET /addresses/v3/address` on
  `apis.usps.com` (test environment: `apis-tem.usps.com`),
  behind OAuth 2.0 client credentials. Per the USPS
  api-examples README (github.com/USPS/api-examples), a
  registered developer app supplies a Consumer Key / Consumer
  Secret, and a valid CRID and Mailer ID are needed to obtain
  a token. Registration is therefore required.
- Secondary reporting in 2026 describes an additional signed
  Addresses API license agreement and consumption fees from
  2026-08-01. That was **not** confirmed from a public USPS
  page during this build and must be re-checked with USPS
  before any registration decision.
- Mat's rule is cost-free with no registration/keys/accounts
  without his approval, so **no USPS account was created** and
  credentials are optional config, exactly like EmailRep.

## Behavior

Without credentials (default):

1. Deterministic local standardization (USPS Publication 28
   style): uppercase, suffix/directional abbreviations, unit
   split (`APT 4B`), state name to abbreviation, ZIP parsing,
   PO Box normalization.
2. The observation is written to `usps_*` props on the Location
   node (see below) with status `local_standardization_only`.
3. The job closes **incomplete** with named cause
   `usps_registration_required`. A ZIP+4 is never invented
   locally; an input ZIP+4 is carried flagged unverified, and
   deliverability is never claimed.

With Mat-approved credentials in Settings -> Vault as
`USPS_CONSUMER_KEY` / `USPS_CONSUMER_SECRET` (env fallback of
the same names; `usps_environment` param selects `production`
or `test`):

1. OAuth client-credentials token from `/oauth2/v3/token`.
2. One `GET /addresses/v3/address` per Location (no retry
   loop; HTTP 429 is a hard stop for the batch).
3. Standardized address, ZIP+4, and delivery-point indicators
   (`DPVConfirmation` Y/D/S/N, `DPVCMRA`, `business`, `vacant`,
   `centralDeliveryPoint`, `deliveryPoint`, `carrierRoute`,
   corrections/matches) are recorded with an evidence SHA-256
   over the canonical USPS response JSON and `collected_at`.
4. DPV `N` records the observation but closes incomplete with
   cause `usps_dpv_not_confirmed`.

Other named incomplete causes: `usps_non_us_address`,
`usps_input_too_vague` (no house number / PO Box),
`usps_auth_failed` (401/403 — credentials, CRID/MID claims, or
license), `usps_rate_limited`, `usps_no_match`,
`usps_invalid_input`, `usps_api_error`, `usps_unreachable`.
Any execution settles the enricher/target pair in the run
ledger (no-rerun), including incomplete outcomes.

## Node props written

`usps_standardized_address`, `usps_deliverability_status`,
`usps_deliverability_source`, `usps_deliverability_cause`,
`usps_zip_plus4`, `usps_zip_plus4_verified`,
`usps_dpv_confirmation`, `usps_dpv_cmra`, `usps_business`,
`usps_vacant`, `usps_delivery_point`, `usps_carrier_route`,
`usps_evidence_sha256`, `usps_collected_at`, and
`usps_deliverability_observation` (full JSON observation). A
missing node ZIP is filled from a USPS-validated ZIP5 only.
Address/city/state/country (label fields) are never rewritten.

## Residency guardrail

USPS validation proves a delivery point exists; it does **not**
prove any person resides there. Therefore:

- The enricher never stamps the Location node's `source` /
  `sources` (the address-verdict service reads those as
  residency evidence). Provenance lives in
  `usps_deliverability_source`
  (`usps_deliverability_validation` or
  `local_usps_style_standardization`) and inside the
  observation JSON (`residency_evidence: false`).
- `address_verdict.score_address_evidence` additionally
  filters deliverability/standardization/geocoding sources via
  `is_non_residency_source`, so even a future source stamp
  cannot corroborate residency. (This also stops geocoder
  stamps — Census/Nominatim — from counting; integrator note:
  that is a deliberate same-class fix, flagged for review.)

## Enabling live validation (Mat decision)

1. Confirm current Addresses API terms with USPS: registration,
   CRID/MID requirements, license agreement, and any fees.
2. If approved, register the developer app, then store the
   Consumer Key/Secret in Settings -> Vault as
   `USPS_CONSUMER_KEY` / `USPS_CONSUMER_SECRET`.
3. Test first with `usps_environment=test`, then production.
   Note settled ledger pairs will not re-run on identical
   inputs; a previously gated Location needs Mat's rerun
   escape hatch or a changed input to validate live.
