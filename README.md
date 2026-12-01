# Flowsint OSINT — Custom Enrichers, Scrapers, Host API & Maltego Transforms

```
  ______ _      ______        _______ _____ _   _ _______
 |  ____| |    / __ \ \      / / ____|_   _| \ | |__   __|
 | |__  | |   | |  | \ \    / /| (___   | | |  \| |  | |
 |  __| | |   | |  | |\ \  / /  \___ \  | | | . ` |  | |
 | |    | |___| |__| | \ \/ /   ____) |_| |_| |\  |  | |
 |_|    |______\____/   \__/   |_____/|_____|_| \_|  |_|

   ___   ____ ___ _   _ _____
  / _ \ / ___|_ _| \ | |_   _|
 | | | | |    | ||  \| | | |
 | |_| | |___ | || |\  | | |
  \___/ \____|___|_| \_| |_|
```

> **Designed by [CyberISeeYou](https://github.com/cyberiseeyou)**

Custom OSINT tooling built on top of [Flowsint](https://github.com/reconurge/flowsint)
— 54 custom enrichers, bot-resistant scrapers, a host API bridge, and
a Maltego transform server — all running locally with a local LLM. No data
leaves the machine except the queries the scrapers themselves make to public
sources.

This is **not** a fork of Flowsint. It is the custom tooling that sits
alongside a stock upstream Flowsint checkout: the enrichers plug into
Flowsint's registry, the scrapers run on the host, and the host API bridges
the two.

---

## Table of contents

- [What this is](#what-this-is)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [The 54 custom enrichers](#the-54-custom-enrichers)
- [The scrapers](#the-scrapers)
- [The CDP bot-avoidance pattern](#the-cdp-bot-avoidance-pattern)
- [The host API](#the-host-api)
- [Maltego transforms](#maltego-transforms)
- [Prerequisites](#prerequisites)
- [Quickstart](#quickstart)
- [Configuration](#configuration)
- [Usage examples](#usage-examples)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## What this is

A self-hosted OSINT workbench for an investigator:

- **Flowsint** (upstream) provides the graph UI, Neo4j storage, and the
  enricher framework.
- **54 custom enrichers** add sources Flowsint does not ship:
  TruePeopleSearch, FamilyTreeNow, That's Them, AnyWho, IDCrawl,
  Nuwber, Find a Grave, Legacy obituaries, Indiana MyCase court
  records, Indiana marriage licenses, Beacon/Schneider property
  records, TikTok/Instagram/X/Bluesky public profiles, breach
  sources (XposedOrNot, HIBP), and the username/email/phone tools
  Sherlock, Holehe, Maigret, Tookie, WhatsMyName, DeepFind,
  SocialScan, PhoneInfoga, and Blackbird — plus graph-local family
  inference, dossiers, timelines, and local-LLM summaries.
- **Scrapers** in `scrapers/` do the actual fetching. Browser sources
  drive Mat's real Chrome through CDP (`chrome_cdp.py`) so Cloudflare
  and DataDome treat the traffic as a human; public APIs and
  server-rendered pages use plain HTTP.
- **The host API** (`tps_host_api.py`, port 8000) is the bridge: the
  enrichers (running inside Docker) call it, and it runs the scrapers
  and CLI tools on the host.
- **Maltego transforms** (`sdk_transforms.py`) expose the same sources
  in Maltego Desktop, plus LLM transforms (docket summary, relationship
  inference, document summary, profile summary) backed by the local FLM
  model.
- **FLM (FastFlowLM)** serves a local LLM (`qwen3.5:9b`) through an
  OpenAI-compatible API on port 52625. The Flowsint chat assistant and
  the LLM transforms both use it. No cloud LLM, no API keys.
- **Investigation boundaries** distinguish the primary POI from related
  people and unverified leads. Individual enrichment is fail-closed: a node
  must explicitly have `investigation_role="primary_subject"` and
  `enrichment_allowed=true`. Related people, residents, co-owners and reverse
  lookup candidates are marked non-enrichable. The boundary is enforced at
  three layers: the enricher framework gate (covers upstream enrichers too),
  each custom Individual enricher, and the chat tools. To investigate a
  related person, promote them first — in the graph property editor, or by
  asking the chat assistant, which proposes the change and applies it only
  after you confirm in chat (the change is recorded on the node).
- **Provenance** rides on every node and relationship the custom enrichers
  create: `collected_at`, `source`/`sources`, and an
  `information_classification` (`observed` → `corroborated` when a second
  independent source reports the same fact; LLM output is `inferred`;
  `verified` is investigator-set and never downgraded by stamping). Edges
  carry the same properties, so a relationship shows which source asserted
  it and when.
- **Evidence and classifications** are scoped to a sketch. Legacy rows
  created before the scope migration remain unassigned (`sketch_id=NULL`)
  and are not returned by sketch-scoped APIs until an administrator assigns
  the correct owning sketch.
- **Advanced Collections** adds an organization layer to the graph:
  nested collections with collapse/expand, relationship
  classifications with Admiralty Code confidence, evidence records,
  and investigator-approved membership suggestions — without changing
  the underlying investigative facts.

## Architecture

```
                          +------------------+
                          |  Mat's Chrome    |  chrome-main profile
                          |  :9222 (CDP)     |  --remote-debugging-port
                          +--------+---------+
                                   | CDP (Playwright)
              +--------------------+--------------------+
              |                    |                    |
     +--------v------+    +--------v------+    +--------v------+
     |  beacon.py    |    |  tps.py       |    |  ftn.py       |
     |  Beacon /     |    |  TruePeople   |    |  FamilyTree   |
     |  Schneider    |    |  Search       |    |  Now          |
     +-------+-------+    +-------+-------+    +-------+-------+
             |                    |                    |
             +---------+----------+----------+---------+
                       |                     |
              +--------v---------------------v--------+
              |  host API :8000 (tps_host_api.py)     |
              |  /trigger-tps, /trigger-beacon-*, ... |
              +--------+------------------+-----------+
                       |                  |
          +------------v-----+   +--------v----------+
          | Flowsint (Docker)|   | Maltego transforms|
          | UI :5173         |   | :3000 (HTTPS)     |
          | API :5001        |   | seed /transforms  |
          | Neo4j :7474/7687 |   +--------+----------+
          | Redis :6380      |            |
          +--------+---------+   +--------v----------+
                   |             | FLM :52625 (LLM)  |
                   +-------------> qwen3.5:9b local  |
                                 +-------------------+
```

Key facts:

- Browser-backed people/property scrapers use a persistent Chrome session
  through CDP where required. Other integrations may use their own supported
  HTTP or CLI clients; source access behavior is documented per integration.
- The enrichers run inside Docker and cannot reach the scrapers directly;
  they call the host API on `host.docker.internal:8000`.
- The host API binds to `0.0.0.0` so Docker containers can reach it, but
  every POST request requires a dedicated bearer token (`TPS_HOST_API_TOKEN`).
  `setup.sh` generates the token and shares it with the host systemd service
  and the Flowsint API/Celery containers. Keep the API on a trusted network;
  do not expose it directly to the internet. The `/health` endpoint is
  intentionally unauthenticated and returns no sensitive information.
- Identity resolution is review-first: deterministic and LLM matches are
  recorded as candidates by default. Automatic merges require the explicit
  `OSINT_ENTITY_AUTO_MERGE=true` opt-in and should only be enabled after
  validating the matcher against a labeled test corpus.
- The Flowsint chat assistant uses FLM through the OpenAI-compatible
  endpoint. FLM ignores the API key; any non-empty value works.

## Repository layout

```
flowsint-osint/
├── setup.sh                 # one-command setup (see below)
├── README.md
├── LICENSE                  # MIT
├── .gitignore
├── enrichers/               # custom Flowsint enrichers + shared policy/client helpers
│   ├── host_api_client.py   # authenticated host API client
│   └── osint_policy.py      # related-entity enrichment guard
│   ├── individual/          # individual_to_tps, _mycase, _imll,
│   │                        #   _flm_summary, _ftn, _beacon
│   ├── phone/               # phone_to_tps, phone_to_phoneinfoga
│   ├── email/               # email_to_tps, email_to_holehe, email_to_blackbird
│   ├── location/            # location_to_tps, location_to_beacon
│   ├── username/            # username_to_sherlock, _maigret, _tookie, _blackbird
│   └── courtcase/           # courtcase_to_flm_docket, courtcase_to_flm_docs
├── scrapers/                # host-side fetching (run by the host API)
│   ├── tps.py               # TruePeopleSearch scraper
│   ├── ftn.py               # FamilyTreeNow scraper
│   ├── beacon.py            # Beacon / Schneider property scraper
│   ├── chrome_cdp.py        # shared configurable Chrome-via-CDP session helper
│   ├── name_variants.py     # shared name normalization / variants
│   ├── entity_resolution.py # host-side identity resolution
│   ├── mycase_docs.py       # MyCase case-document downloader / PDF text
│   ├── mlpl.py              # Indiana marriage-license lookup (MLPL)
│   ├── warmup_tps.py        # warm the TPS Chrome profile before a lookup
│   ├── beacon_tool.py       # Mat's standalone Beacon CLI (reference)
│   └── tools/               # cookie maintenance (HAR -> profile injection)
│       ├── inject_tps_cookies.py
│       ├── inject_beacon_cookies.py
│       └── refresh_beacon_cookies_from_har.py
├── host-api/
│   ├── tps_host_api.py      # HTTP bridge on :8000
│   └── tps-host-api.service # systemd user unit
├── maltego/
│   ├── sdk_transforms.py    # 13 Maltego transforms (conder.tps.*)
│   ├── llm.py               # FLM client used by the LLM transforms
│   ├── sdk_server.py        # transform server entry point
│   ├── project.py           # transform registration / config writer
│   ├── settings.py          # Maltego settings definitions
│   ├── extensions.py        # transform registry (update owner/author)
│   ├── flowsint_entities.py # Maltego entity definitions
│   ├── requirements-sdk.txt # maltego-transforms SDK deps
│   ├── requirements.txt     # legacy maltego-trx deps (reference)
│   ├── maltego-tps.service  # systemd user unit
│   └── legacy/
│       └── TPSPersonSearch.py  # original maltego-trx transform (reference)
└── docker/
    ├── docker-compose.override.yml  # redis 6380 + restart, extra_hosts, LLM env
    ├── .env.example                 # environment template (no secrets)
    ├── flm.service                  # FastFlowLM systemd user unit
    └── patches/                     # patched upstream Flowsint files
        ├── openai_provider.py       # OpenAIProvider + base_url support
        ├── chat_service.py          # grounding + temperature fixes
        ├── key_repository.py        # CHAT_KEY_NAMES includes OPENAI_API_KEY
        ├── key_service.py           # env fallback for the chat key
        └── collections/             # Advanced Collections (59 files,
                                     #   mirrors upstream paths)
```

## The 54 custom enrichers

Grouped by source. Every enricher calls the host API (or FLM) and adds
structured nodes/edges to the sketch — never raw text. Individual
enrichers are gated: only `primary_subject` and `family_member`
(relatives, unrestricted since 2026-12-01) inputs run; associates and
other restricted roles are dropped before any host call. Inferred
relationships always carry `information_classification=inferred` +
`needs_review`; masked/partial source data stays partial evidence in
Documents, never full Phone/Email nodes.

### TruePeopleSearch (TPS) — 4

| Enricher | Input → Output |
|---|---|
| `individual_to_tps` | Individual → best candidate + addresses, phones, emails, relatives, associates |
| `phone_to_tps` | Phone → owner Individual(s) |
| `email_to_tps` | Email → owner Individual(s) |
| `location_to_tps` | Location → residents at that address |

Only the best-scoring candidate is emitted, plus its detail fan-out.
Search transforms emit the selected candidate only (`TPS_EMIT_ALL_CANDIDATES=1`
restores all candidates in Maltego).

### Indiana MyCase — 1

| Enricher | Input → Output |
|---|---|
| `individual_to_mycase` | Individual → CourtCase nodes with full docket |

Name search with an optional DOB filter to separate same-name people
(e.g. Mathew L. Conder of Terre Haute vs Matthew T. Conder of Roachdale).
MyCase does not bypass CAPTCHA; blocks surface as errors.

### Indiana marriage licenses (MLPL) — 1

| Enricher | Input → Output |
|---|---|
| `individual_to_imll` | Individual → License nodes + MARRIED_TO spouse edges |

The API returns the spouse directly (name matching is done server-side).
The source only gives the officiant's title ("PASTOR", "REVEREND"), not
a name.

### Local LLM (FLM) — 3

| Enricher | Input → Output |
|---|---|
| `individual_to_flm_summary` | Individual → Document node with an intelligence report |
| `courtcase_to_flm_docket` | CourtCase → docket summary (Document) |
| `courtcase_to_flm_docs` | CourtCase → per-document summaries |

All LLM inference runs on the configured local FLM model. Source lookups
still send the search terms required by the selected public service; those
requests leave the machine and are subject to that service's privacy policy.

### Username / email tools — 6

| Enricher | Input → Output |
|---|---|
| `username_to_sherlock` | Username → SocialAccount nodes (Sherlock) |
| `username_to_maigret` | Username → SocialAccount nodes + profile data (Maigret) |
| `username_to_tookie` | Username → SocialAccount nodes (Tookie-OSINT) |
| `username_to_blackbird` | Username → SocialAccount nodes (Blackbird) |
| `email_to_holehe` | Email → Website nodes where the address is registered |
| `email_to_blackbird` | Email → SocialAccount nodes (Blackbird) |

Tookie has roughly a 20% false-positive rate — treat its hits as leads,
not proof. Sherlock and Maigret overlap; the custom enrichers use the
Kali-local host API rather than the upstream ones.

### PhoneInfoga — 1

| Enricher | Input → Output |
|---|---|
| `phone_to_phoneinfoga` | Phone → Phone (SAME_AS) with country set |

Only the `local` scanner section is parsed. The `googlesearch` scanner
is disabled — it returns links, not information. Bare 10-digit US
numbers are prefixed `+1`. Carrier lookup needs a paid Numverify key
(not available).

### FamilyTreeNow — 1

| Enricher | Input → Output |
|---|---|
| `individual_to_ftn` | Individual → enriched Individual + Locations (LIVES_AT / LIVED_AT), Phones, relatives (RELATED_TO), associates (ASSOCIATED_WITH) |

Cross-validates TPS. Candidate scoring: last name +40, first +30,
age +20, city +10.

### Beacon / Schneider — 2

| Enricher | Input → Output |
|---|---|
| `individual_to_beacon` | Individual → parcel Location (OWNS) + co-owner Individuals |
| `location_to_beacon` | Location → parcel Location with valuation, dwelling details, media |

The Location node carries `parcel_id`, `tax_id`, `legal_description`,
`acreage`, `property_class`, `year_built`, `bed_rooms`, `full_baths`,
`finished_area`, `assessed_value` (+ year), `beacon_url`, and the
downloaded photo/sketch files. Owner names like
"Conder Malcolm L Jr & Rhonda L" are split into two Individuals (the
second inherits the last name).

### Entity resolution (merge) — 1

| Enricher | Input → Output |
|---|---|
| `individual_to_merge` | Individual → merged canonical Individual |

Compares eligible Individual nodes in the sketch. Related people,
associates, witnesses and other entities marked `enrichment_allowed=false`
are excluded. Strong deterministic matches and LLM recommendations are
flagged for investigator review by default; no identity is automatically
merged unless `OSINT_ENTITY_AUTO_MERGE=true` is explicitly configured.
When an authorized merge is enabled, the duplicate is marked
`status="merged"` with a `merged_into` pointer and a `MERGED_INTO` edge;
graph mutation warnings are returned as `partial_failure` rather than
silently ignored. Pairs checked and found distinct are recorded in
`distinct_from`; uncertain pairs get a `needs_review` flag and a
`NEEDS_REVIEW` edge. Run it one Individual at a time (or
`POST /trigger-merge` on the authenticated host API).

Shared data-quality rules across all enrichers: nickname → formal-name
retry (`Jim` → `James`, 40+ mappings), TPS/FTN birth month-year +
age on every person, Beacon address searches send the street only
then verify city/state from the parcel report, every node carries a
`collected_at` timestamp, and Beacon parcel photos + sketch become
`Document` nodes (`HAS_PHOTO` / `HAS_SKETCH`).

### Wave 1 — people search, obituaries, photos, reports (11)

| Enricher | Input → Output |
|---|---|
| `individual_to_findagrave` | Individual → memorial, burial Location, family fan-out, obituary parse of the bio |
| `document_to_obituary` | Document (obituary text) → deceased + survivors/predeceased family structure |
| `individual_to_thatsthem` | Individual → birth month/year, aliases, partial addresses, family, partial-evidence Document |
| `email_to_behindtheemail` | Email → service Websites + profile Document (names, locations, dates) |
| `email_to_zehef` | Email → Gravatar/GitHub Websites, Username nodes, breach/paste Document |
| `phone_to_validator` | Phone → E164/carrier/line-type props + validation Document |
| `phone_to_variants` | Phone → Website hits per format variant |
| `username_to_whatsmyname` | Username → SocialAccount nodes (~690 sites, marker-verified) |
| `individual_to_photos` | Individual → collected/deduped photos + HAS_PHOTOS Document |
| `individual_to_dossier` | Individual → structured sourced dossier Document (graph-local) |
| `individual_to_timeline` | Individual → dated event timeline Document (graph-local) |

### Wave 2 — more people search, social, breaches, inference (23)

| Enricher | Input → Output |
|---|---|
| `individual_to_anywho` | Individual → address history with year ranges, relatives, partial-evidence Document |
| `individual_to_idcrawl` | Individual → background record, relatives, candidate profiles/usernames |
| `individual_to_nuwber` | Individual → full DOB/phones, address history, FAQ family (explicit error while Cloudflare-blocked) |
| `individual_to_legacy` | Individual → obituary Document + family fan-out |
| `username_to_deepfind` | Username → candidate SocialAccounts by category |
| `username_to_tiktok` | Username → TikTok SocialAccount + profile Document |
| `username_to_instagram` | Username → Instagram SocialAccount + profile Document |
| `username_to_x` | Username → X SocialAccount + profile Document |
| `username_to_bluesky` | Username → Bluesky SocialAccount (ATProto) + posts Document |
| `username_to_github_emails` | Username → published Email nodes + GitHub account |
| `username_to_socialscan` | Username → taken-platform candidate accounts + availability Document |
| `email_to_socialscan` | Email → registration-signal Document + exposed Username nodes |
| `email_to_xposedornot` | Email → breach Document |
| `email_to_hibp` | Email → HIBP breach/paste Document (fail-loud) |
| `individual_to_email_permutations` | Individual → validated candidate Email nodes + leads Document |
| `individual_to_dorks` | Individual → Website evidence from templated searches (DDG/Bing/Google/Yandex) |
| `individual_to_records` | Individual → official-records routes Document for the jurisdiction |
| `individual_to_reverse_image` | Individual → Lens/Yandex/TinEye match Websites for graph photos |
| `document_to_reverse_image` | Document (image URL) → reverse-image match Websites |
| `document_to_exif` | Document (file) → EXIF metadata Document + GPS Location + serial pivots |
| `phone_to_prior_holder` | Phone → restricted holder nodes + POSSIBLE_CONNECTION flags vs the POI |
| `individual_to_family_graph` | Individual → family-tree Document + composed two-hop kinship edges (graph-local) |
| `individual_to_coresidence` | Individual → possible family-role inferences from shared addresses (graph-local) |

`individual_to_mycase` also carries the T28 children inference: a
dissolution case with children indicators (DC type code, "with
children", docket custody/support mentions) yields a
possible-minor-children Document — child names are never invented.

## The scrapers

### `tps.py` — TruePeopleSearch

Class-based scraper (`TruePeopleSearch`) plus one-call functions
`lookup_person`, `lookup_phone`, `lookup_email`, `lookup_address`.
Uses Scrapling's StealthyFetcher with a headful real Chrome under Xvfb
and a persistent profile — now fronted by CDP (see below). Live-DOM
readiness polling extracts candidate cards and detail text; challenge
pages raise instead of being mistaken for empty results. HTML snapshots
and debug JSON land in the capture dir.

### `ftn.py` — FamilyTreeNow

Search by name + city/state, open the best candidate's detail page,
return structured data (name, birth month/year, age, aliases, current +
past addresses, phones with type/carrier, relatives, associates).
Plain HTTP gets 403 + Captcha; a real browser is required.

### `beacon.py` — Beacon / Schneider (Vigo County, IN)

Search API `GET /api/v4/globalsearch/basic/<query>` returns parcels
(address/owner redacted as `[LIMITED ACCESS]`); the parcel report page
(`/portal/...` → `Application.aspx`) carries the full record: parcel/tax
IDs, legal description, acreage, class, taxing district/rate, deeded
owner + mailing address, dwelling details, transfer history, assessed
values by year. Property photos and the building sketch live on Azure
Blob Storage with SAS tokens expiring ~24h after page generation — the
scraper downloads them to `data/beacon/<parcel_id>/` (the downloader
sniffs magic bytes; the sketch is a PNG, not a JPEG).

### `mycase_docs.py` — MyCase documents

Downloads case PDFs from MyCase event documents and extracts text with
pdfplumber. Works even though the API reports `CanDown=false`.

### `mlpl.py` — Indiana marriage licenses

Searches the Indiana Marriage License Public Lookup (form POST to
`/mlpl/`, detail pages need `?LicenseID=`). Returns the spouse via
`record_spouse`.

## The CDP bot-avoidance pattern

This is the pattern every bot-facing scraper in this repo uses. Use it
for any new scraper that has to avoid bot detection.

**The rule:** use Mat's real Chrome via CDP (Chrome DevTools Protocol).
Never a bare HTTP client, never a standalone automation profile.

`scrapers/chrome_cdp.py` provides `ChromeSession`, a context manager:

1. **Try Mat's running Chrome first** — connect to the DevTools server
   on `http://127.0.0.1:9222`. His Chrome is the browser Cloudflare and
   DataDome trust: it holds his cookies, extensions, and fingerprint.
2. **If Chrome is not running, launch a new instance** — headful Chrome
   under Xvfb with his main profile (`~/.config/chrome-main`) plus
   `--remote-debugging-port=9222`, then connect to it.
3. **Never close Chrome.** Close only the tab (page) the scraper opened.
   A launched Chrome stays running so the next run — and Mat — can reuse
   it. Each fetch closes its own page in a `finally: page.close()` block.

Why this exists:

- Chrome 152 refuses `--remote-debugging-port` on the default profile
  ("DevTools remote debugging requires a non-default data directory").
  The profile therefore lives at `~/.config/chrome-main` (moved from
  `~/.config/google-chrome`), and the desktop launcher runs
  `google-chrome-stable --user-data-dir=~/.config/chrome-main --remote-debugging-port=9222`.
- **Copying the profile does not work.** Chrome's cookies are encrypted
  with a keyring key; a copied profile shows 0 cookies (decryption fails
  outside the desktop session).
- **HAR cookie injection is a last resort.** An injected `cf_clearance`
  works briefly, then Cloudflare invalidates it (minutes). The tools in
  `scrapers/tools/` exist for this path, but CDP is the reliable one.
- **Fetch gotchas:** API/JSON URLs must be fetched with `fetch()` inside
  the page (navigating to a JSON URL wraps it in HTML). HTML pages must
  be waited on until `networkidle` — report tables are populated by AJAX
  after the initial load, and the label cells are empty until then. The
  live DOM renders label cells as `<th>` where the raw server HTML uses
  `<td>` — parsers must accept both.

Environment variables (all optional, with the defaults shown):

| Variable | Default |
|---|---|
| `CHROME_MAIN_PROFILE` | `~/.config/chrome-main` |
| `CHROME_BIN` | auto-detected Google Chrome / Chromium, or explicit executable path |
| `TPS_PROFILE_DIR` | `~/.maltego/tps/_tps_profile` |
| `FTN_PROFILE_DIR` | `~/.maltego/ftn/_ftn_profile` |
| `BEACON_PROFILE_DIR` | `~/.maltego/beacon/_beacon_profile` |
| `BEACON_MEDIA_DIR` | `<scrapers>/data/beacon` |
| `BLACKBIRD_DIR` | `~/Projects/OSINT/Tools/blackbird` |
| `MYCASE_DATA_DIR` | `<maltego>/data/mycase` |

## The host API

`host-api/tps_host_api.py` — a stdlib `http.server` on port 8000. Every
POST requires `Authorization: Bearer <TPS_HOST_API_TOKEN>`; the health
endpoint is public. Keep the service on a trusted network and do not expose
it directly to the internet. The enrichers call it from Docker via
`host.docker.internal:8000`.

| Endpoint | Body | What it does |
|---|---|---|
| `GET /health` | — | liveness check |
| `POST /trigger-tps` | `{name, location?, age?}` | TPS person lookup |
| `POST /trigger-tps-phone` | `{phone}` | TPS reverse phone |
| `POST /trigger-tps-email` | `{email}` | TPS reverse email |
| `POST /trigger-tps-address` | `{address}` | TPS reverse address |
| `POST /trigger-mycase` | `{name, dob?}` | MyCase full record per case |
| `POST /trigger-imll` | `{name}` | Indiana marriage licenses |
| `POST /trigger-mycase-case` | `{case_number}` | MyCase case detail |
| `POST /trigger-mycase-docs` | `{case_number}` | MyCase case documents |
| `POST /trigger-sherlock` | `{username}` | Sherlock |
| `POST /trigger-holehe` | `{email}` | Holehe |
| `POST /trigger-maigret` | `{username}` | Maigret |
| `POST /trigger-tookie` | `{username}` | Tookie-OSINT |
| `POST /trigger-phoneinfoga` | `{phone}` | PhoneInfoga (local scanner) |
| `POST /trigger-blackbird` | `{username?, email?}` | Blackbird |
| `POST /trigger-ftn` | `{first, middle?, last, citystatezip?, age?}` | FamilyTreeNow |
| `POST /trigger-beacon-name` | `{name}` | Beacon by owner name |
| `POST /trigger-beacon-address` | `{address}` | Beacon by address |

Every endpoint returns HTTP 200 with an `error` field set on failure —
never fatal. Run it with the systemd unit (`tps-host-api.service`) or
directly: `xvfb-run -a .venv-sdk/bin/python tps_host_api.py`.

## Maltego transforms

`maltego/sdk_transforms.py` — 13 transforms on the `conder.tps.*` set,
served by the maltego-transforms SDK on `https://127.0.0.1:3000`
(HTTPS on loopback only; the seed URL is `https://127.0.0.1:3000/seed`).
The self-signed cert covers `127.0.0.1`; import it if Maltego prompts.

| Transform | Input → Output |
|---|---|
| `tps_person_search` / `tps_individual_search` | Person/Individual → best TPS candidate + fan-out |
| `tps_person_detail` / `tps_individual_detail` | Candidate → full detail |
| `tps_phone_search` / `tps_email_search` / `tps_address_search` | Phone/Email/Address → owner/residents |
| `mycase_search` | Person → MyCase cases + parties (DOB filter supported) |
| `mlpl_search` | Person → marriage licenses + spouses |
| `llm_docket_summary` | CourtCase → docket summary (local LLM) |
| `llm_relationship_inference` | Person → inferred parents/siblings/spouse (local LLM) |
| `llm_document_summary` | CourtCase → case-document summary (local LLM) |
| `llm_profile_summary` | Person → profile summary (local LLM) |

Search transforms emit only the best-scoring candidate plus its detail
fan-out; set `TPS_EMIT_ALL_CANDIDATES=1` to restore all candidates.
Maltego results pagination: `eventPointer` is the offset of the page's
first event.

The relationship-inference prompt (v3) returns parents and siblings as
well as the spouse, with concrete age bands. The document summary
downloads and extracts case PDFs directly on the box, so no transform
depends on a remote machine.

## Prerequisites

- **Linux** (developed on Kali; any Debian-based distro works).
- **Docker + docker compose v2** — for the Flowsint stack.
- **Python 3.12** — for the scrapers, host API, and Maltego server.
- **Google Chrome** — the scrapers drive it via CDP. `setup.sh` installs
  it if missing.
- **FLM (FastFlowLM)** — optional but recommended; provides the local LLM
  for the chat assistant and LLM transforms. Install from
  https://github.com/fastflowlm/flm (or use any OpenAI-compatible
  endpoint and point `OPENAI_BASE_URL` at it).
- **Upstream Flowsint** — `setup.sh` clones it; or bring your own
  checkout (see `docker/docker-compose.override.yml`).
- **Systemd user services** — for the host API / Maltego / FLM units.
  `loginctl enable-linger` is needed so they survive logout.

## Quickstart

```bash
git clone https://github.com/cyberiseeyou/flowsint-osint.git
cd flowsint-osint
./setup.sh --help          # see all options
./setup.sh --yes           # full install, non-interactive
```

What `setup.sh` does, in order:

1. Checks privileges (uses `sudo` for apt/docker steps only).
2. Installs base packages (curl, git, jq, xvfb, python3-venv).
3. Installs Google Chrome if missing; creates the CDP profile dir.
4. Creates the data directories (`~/.maltego/tps`, `~/.maltego/ftn`,
   `~/.maltego/beacon`, capture/data dirs).
5. Creates a Python venv and installs `requirements-sdk.txt` + Playwright.
6. Installs Docker if missing, clones upstream Flowsint, generates
   `.env` with random `AUTH_SECRET` / `MASTER_VAULT_KEY_V1` (never
   overwrites an existing `.env`), applies the compose override, copies
   the enrichers into the tree, and starts the stack.
7. Installs the runtime files (scrapers, host API, Maltego) and the
   systemd user units, and enables linger.

Skip steps with flags: `--skip-docker`, `--skip-chrome`, `--skip-python`,
`--skip-services` (alias `--no-systemd`). Override paths with
`--data-dir`, `--profile-dir`, `--flowsint-dir`, `--install-dir`.
The script is idempotent — safe to re-run.

Then:

```bash
# 1. Launch Chrome with the CDP flag (or let a scraper launch it):
google-chrome-stable \
  --user-data-dir=~/.config/chrome-main \
  --remote-debugging-port=9222

# 2. Visit TruePeopleSearch / Beacon once in that Chrome so the
#    session cookies are established.

# 3. Open the Flowsint UI and enrich:
open http://localhost:5173
```

## Configuration

### Ports

| Service | Port | Notes |
|---|---|---|
| Flowsint UI | 5173 | dev stack |
| Flowsint API | 5001 | dev stack |
| Neo4j browser / Bolt | 7474 / 7687 | dev stack |
| Postgres | 5433 | dev stack |
| Redis | 6380 (host) / 6379 | dev stack (override) |
| Host API | 8000 | authenticated POST bridge; public health check |
| FLM | 52625 | OpenAI-compatible LLM API |
| Maltego server | 3000 | HTTPS loopback only |

### Environment variables

`.env` (in the upstream Flowsint checkout — generated by `setup.sh`):

| Variable | Purpose |
|---|---|
| `AUTH_SECRET` | JWT signing secret (generated) |
| `MASTER_VAULT_KEY_V1` | Flowsint vault key (generated) |
| `NEO4J_USERNAME` / `NEO4J_PASSWORD` | Neo4j credentials |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | Postgres credentials |
| `LLM_PROVIDER` | `openai` (FLM via OpenAI-compatible API) |
| `LLM_MODEL` | FLM model tag, e.g. `qwen3.5:9b` |
| `OPENAI_API_KEY` | Ignored by FLM; any non-empty value |
| `OPENAI_BASE_URL` | `http://host.docker.internal:52625/v1` |
| `TPS_HOST_API_TOKEN` | Dedicated bearer token shared with the host API service |

Scraper env vars are listed in [The CDP bot-avoidance pattern](#the-cdp-bot-avoidance-pattern).
The host API also reads `TPS_CAPTURE_DIR`, `TPS_HEADLESS` (0 = headful),
`TPS_REAL_CHROME` (1 = system Chrome), and `FLOWSINT_SERVICE_SUBJECT`
(the dedicated Flowsint service-account subject used only by merge resolution).
The setup script stores the host-side variables in
`~/.config/flowsint-osint/host-api.env`; add `FLOWSINT_SERVICE_SUBJECT` there
after creating a dedicated least-privilege Flowsint account.

### Upstream Flowsint patches

The stock Flowsint chat assistant cannot talk to a local LLM without
these patches (in `docker/patches/` — apply them to the upstream
checkout; `setup.sh` does not apply them automatically, see below):

- **`openai_provider.py`** — the stock `OpenAIProvider` hard-codes
  `api.openai.com` and takes no `base_url`. This version accepts one,
  so the provider can point at FLM, and adds `complete_with_tools()`
  for native tool calling. Copy to
  `flowsint-core/src/flowsint_core/core/llm/providers/openai.py`.
  The factory must also read `OPENAI_BASE_URL` from the environment.
- **`factory.py`** — the provider factory reads `OPENAI_BASE_URL`
  from the environment. Copy to
  `flowsint-core/src/flowsint_core/core/llm/factory.py`.
- **`llm_types.py`** — adds tool-call support to the chat types
  (`tool_calls` on `ChatMessage`, `TOOL` role). Copy to
  `flowsint-core/src/flowsint_core/core/llm/types.py`.
- **`chat_service.py`** — strict grounding system prompt (use ONLY the
  provided context; never invent a name, phone, email, or address),
  `temperature=0.1, top_p=0.9`, context cap raised 2000 → 12000
  chars, plus the tool loop: the assistant reads the graph, runs
  enrichers, merges nodes, and adds notes via the 8 tools in
  `chat_tools.py`. Without the grounding prompt the assistant
  hallucinates relatives and contact details.
- **`chat_tools.py`** — NEW file (not a patch to an existing one):
  the 8 graph tools (`get_graph`, `list_sketches`, `list_enrichers`,
  `get_node`, `update_node_properties`, `add_note`, `merge_nodes`,
  `run_enricher`). Copy to
  `flowsint-core/src/flowsint_core/core/services/chat_tools.py`.
  Merges never delete nodes; every touched node gets a
  `collected_at` stamp.
- **`chat_route.py`** — the chat stream endpoint accepts an optional
  `sketch_id` in the request body, and the enricher catalog endpoint
  lists the live registry. Copy to
  `flowsint-api/app/api/routes/chat.py`.
- **`key_repository.py`** — `CHAT_KEY_NAMES` extended with
  `OPENAI_API_KEY`, so the UI key-gate recognises the FLM key.
- **`key_service.py`** — environment fallback for the chat key.
- **`chat_inactive.tsx`** — the frontend key-gate mentions
  `OPENAI_API_KEY` as well as `MISTRAL_API_KEY`. Copy to
  `flowsint-app/src/components/chat/chat-inactive.tsx`.

Apply them with:

```bash
F=~/Github/flowsint
cp docker/patches/openai_provider.py \
   $F/flowsint-core/src/flowsint_core/core/llm/providers/openai.py
cp docker/patches/factory.py \
   $F/flowsint-core/src/flowsint_core/core/llm/factory.py
cp docker/patches/llm_types.py \
   $F/flowsint-core/src/flowsint_core/core/llm/types.py
cp docker/patches/chat_service.py \
   $F/flowsint-core/src/flowsint_core/core/services/chat_service.py
cp docker/patches/chat_tools.py \
   $F/flowsint-core/src/flowsint_core/core/services/chat_tools.py
cp docker/patches/chat_route.py \
   $F/flowsint-api/app/api/routes/chat.py
cp docker/patches/key_repository.py \
   $F/flowsint-core/src/flowsint_core/core/repositories/key_repository.py
cp docker/patches/key_service.py \
   $F/flowsint-core/src/flowsint_core/core/services/key_service.py
cp docker/patches/chat_inactive.tsx \
   $F/flowsint-app/src/components/chat/chat-inactive.tsx
# then rebuild / restart the api container
```

> **Gotcha:** `docker compose up -d api` (recreate) wipes anything
> pip-installed into the api container. A plain `docker compose restart
> api` does not. If the `openai` SDK goes missing after a recreate,
> reinstall it into the container venv.

### Advanced Collections

A collections layer on top of the stock Flowsint graph, in
`docker/patches/collections/` (59 files mirroring upstream paths —
`setup.sh` applies them automatically). Collections organize an
investigation without changing its facts: Neo4j stays the source of
truth for entities and relationships, while PostgreSQL holds the
organization.

- **Collections** — manual and automatic (rule-based) groupings of
  nodes and relationships, nestable, with graph collapse/expand: a
  collapsed collection renders as one virtual node with a
  Maltego-style hover card.
- **Relationship classifications** — hybrid taxonomy labels on
  relationships, with Admiralty Code confidence (source A–F ×
  credibility 1–6) and a verification status kept separate from
  confidence. Setting a classification to Verified requires the
  Owner/Admin `manage` permission.
- **Evidence records** — documents and notes linked to collections,
  nodes, or relationships, with their own tabs in the details panel.
- **Suggestions** — deterministic rules propose collection members;
  nothing is added until the investigator approves it in the
  suggestion review UI.
- **UUID prerequisite** — every Neo4j node/relationship write
  guarantees a durable `uuid` property (in
  `core/graph/repository.py`); collections reference entities by
  that UUID, never by Neo4j's internal element id.
- **Reload fix** — the patched `flowsint-api/Dockerfile` caps
  uvicorn's graceful shutdown at 10s in dev. Without it, the graph
  page's open SSE streams hang `--reload` for minutes.

Apply manually with:

```bash
F=~/Github/flowsint
cp -r docker/patches/collections/. $F/
cd $F && docker compose -f docker-compose.dev.yml \
    -f docker-compose.override.yml up -d --build api celery app
docker compose -f docker-compose.dev.yml \
    -f docker-compose.override.yml exec api alembic upgrade head
```

> **Notes:** the collections root routes require a trailing slash
> (the api runs with `redirect_slashes=False`). The classification
> upsert treats an explicit `null` as "leave unchanged", so fields
> cannot be cleared through the API yet — a known backend limitation.

## Usage examples

### Run a Beacon lookup from the CLI

```bash
cd ~/Projects/OSINT_TOOLS/maltego/tps_project
.venv-sdk/bin/python -c "
import beacon
r = beacon.search_by_name('Malcolm Conder Jr')
print(r['status'], r['parcel']['parcel_id'])
print(r['parcel']['owner']['name'], r['parcel']['address'])
"
```

### Run a TPS lookup

```bash
.venv-sdk/bin/python -c "
from tps import lookup_phone
r = lookup_phone('8122516879', auto_select_best=True)
print(len(r.candidates), 'candidates')
"
```

### Call the host API

```bash
curl -s -X POST http://127.0.0.1:8000/trigger-beacon-name \
  -H 'Content-Type: application/json' \
  -d '{"name": "Malcolm Conder Jr"}' | jq .status

curl -s -X POST http://127.0.0.1:8000/trigger-ftn \
  -H 'Content-Type: application/json' \
  -d '{"first": "Malcolm", "last": "Conder", "citystatezip": "Terre Haute, IN", "age": 70}' | jq .status
```

### Run an enricher in Flowsint

1. Open http://localhost:5173, create an investigation and a sketch.
2. Add a seed node (e.g. an Individual with `full_name`).
3. Select the node → **Enrich** → pick an enricher (e.g.
   `individual_to_beacon`).
4. The graph grows with the returned nodes and edges. The enricher
   runs as a Celery task; watch the sketch update.

To verify the registry picked up the custom enrichers:

```bash
docker exec flowsint-api-dev python -c \
  "from flowsint_enrichers.registry import load_all_enrichers, ENRICHER_REGISTRY; \
   load_all_enrichers(); print(len(ENRICHER_REGISTRY))"
# expect 104 (50 upstream + 54 custom)
```

A module with a syntax error fails import **silently** and vanishes from
the registry — always check the count after deploying.

## Troubleshooting

### Chrome / CDP

- **"CDP not available" / enrichers fall back to StealthyFetcher and get
  403.** Chrome must be running with the flag, or the scraper must be
  able to launch it. Check `curl http://127.0.0.1:9222/json/version`.
  If it fails, launch Chrome with
  `--user-data-dir=~/.config/chrome-main --remote-debugging-port=9222`.
- **Chrome refuses the flag:** "DevTools remote debugging requires a
  non-default data directory." You are on the default profile — use
  `--user-data-dir` pointing at `~/.config/chrome-main`.
- **The scraper opened tabs in your browser.** That is by design (CDP
  uses your live Chrome). It closes only its own tab when done; it never
  closes Chrome.
- **Profile lock ("Opening in existing browser session").** Two Chromes
  cannot share one profile directory. Use the CDP connection to the
  running instance instead of launching a second one.

### TPS cookies / Cloudflare

- **TPS returns a challenge / "Request failed, please go back."** The
  session cookies in the profile have expired. Visit
  truepeoplesearch.com once in the CDP Chrome to re-establish them, or
  use `scrapers/tools/inject_tps_cookies.py` with a fresh HAR from your
  browser (see the script's docstring). Do not hammer TPS — it
  rate-limits bursts; space live tests apart.
- **Beacon 403 even with cookies.** The `cf_clearance` is tied to the
  solving browser's TLS fingerprint and IP. Cookies that work in a real
  browser get 403 via curl or a different browser. Use CDP to the live
  Chrome; do not copy the profile (cookie decryption fails outside the
  desktop session).

### Redis keeps dying

The Flowsint Redis container has been observed shutting down cleanly
(SIGTERM, not a crash) at irregular intervals. If Celery stops picking
up tasks, check `docker compose ps` and restart the stack:

```bash
cd ~/Github/flowsint
docker compose -f docker-compose.dev.yml -f docker-compose.override.yml up -d
```

### Enricher not in the registry

Check the count (see "Run an enricher in Flowsint" above). A syntax
error in one enricher module fails import silently. Check the api
container logs: `docker logs flowsint-api-dev`.

### FLM / LLM

- **Assistant hallucinates relatives or contact details.** Make sure the
  patched `chat_service.py` is applied (grounding prompt +
  temperature 0.1). The stock prompt tells the model to "answer the best
  you can" from its own knowledge.
- **FLM 500 "runlist failed execution (ERT_CMD_STATE_TIMEOUT)".**
  Transient NPU decode failure — retry the request.
- **Model switch:** `flm pull <tag>` then point `LLM_MODEL` at it and
  restart the api container and the FLM service.

### Disk / RAM

The FLM models directory is large and the dev stack is heavy. Keep
~20 GB free. If the box is tight on RAM, lower Celery concurrency in
the compose file.

## License

MIT — see [LICENSE](LICENSE).

## Credits

Designed by [CyberISeeYou](https://github.com/cyberiseeyou).

Built on [Flowsint](https://github.com/reconurge/flowsint) (upstream),
[Scrapling](https://github.com/D4Vinci/Scrapling),
[Playwright](https://playwright.dev/), [FastFlowLM](https://github.com/fastflowlm/flm),
and the [maltego-transforms SDK](https://github.com/maltego/maltego-transforms).
