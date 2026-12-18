# Lead Generator

A local-first lead scraping system. You enter a **category** and a **location**
(e.g. *Dentist* in *Jaipur*); the system scrapes business leads from pluggable
providers, visits each business's website to extract email addresses, stores
everything in a local SQLite database, and exports it to an Excel workbook.

Driven from a Chrome side-panel extension. Nothing leaves your machine.

```
Chrome Extension  ->  FastAPI (localhost)  ->  Scraper  ->  Enricher  ->  SQLite  ->  XLSX
```

Full design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Task-oriented usage
guide: [`docs/USER-GUIDE.md`](docs/USER-GUIDE.md).

---

## What it does

- **Async search jobs.** Submit a search; the backend runs it in the background
  and you poll for progress. Partial results are kept, never discarded.
- **Two providers.** **Google Maps** (a real browser scrape) and
  **OpenStreetMap** (a free, legal, browser-free HTTP source via Nominatim +
  Overpass). Pick one per search. See [Providers](#providers).
- **Email enrichment.** Each lead's website is fetched and mined for contact
  email addresses (homepage plus a few contact/about pages, robots-aware).
- **Category autocomplete.** The Category field suggests from a curated
  catalogue (`/categories`).
- **City / area targeting.** Type a city or area to autocomplete it (and fill
  the pincode), or type a 5-digit US ZIP / 6-digit India pincode to autofill the
  area (`/locations/...`), backed by bundled India + USA catalogues with coordinates.
- **Auto-expanding coverage.** By default a search grows outward from your
  location across the nearest areas — city-first, then neighbours — merging and
  deduplicating until it reaches Max results. It is the way past Google Maps'
  ~100-results-per-query ceiling; tick "Search only this exact location" to opt out.
- **Excel export.** Download results as `.xlsx` with phone numbers and pincodes
  kept as text (no scientific-notation mangling).

---

## Status

The application is feature-complete: backend, both providers, and the Chrome
extension are all built and tested.

| Step | Module | State |
|------|--------|-------|
| 1 | Foundation — config, logging, errors, DI, FastAPI, `/health` | **Done** |
| 2 | Domain + Database — entities, ORM, migrations, repositories, dedup | **Done** |
| 3 | Scraper Engine — `BaseScraper`, registry, Playwright, Google Maps | **Done** |
| 4 | Enrichment — website crawler, email extractor | **Done** |
| 5 | Application + API — `/search`, `/results`, `/export`, jobs | **Done** |
| 6 | Chrome Extension — MV3 side panel, service worker, settings | **Done** |
| M2 | Coverage & Targeting — categories, pincode/area, whole-city | **Done** |
| M3 | Additional providers — OpenStreetMap (JustDial: no-go) | **Done** |
| 7 | Tests + Docs | **Done** |
| M4 | US expansion + social/contact enrichment | **Done** |
| M5 | Target-driven auto-expanding coverage (nearest-first, city-first) | **Done** |

---

## Requirements

- **Python 3.13** (3.14 is not yet reliable for the scraping stack; 3.12 is the floor)
- **Google Chrome 114+** (the extension uses MV3 side panels)
- **Node.js** — only to run the extension's JavaScript tests; not needed to use the app
- Windows, PowerShell

Check what you have:

```powershell
py -0p
```

Install 3.13 if it is missing:

```powershell
winget install Python.Python.3.13
```

---

## Quick start

```powershell
# 1. Create the venv and install the backend (editable, with dev tools).
.\scripts\setup.ps1

# 2. Seed the India pincode/area catalogue (needed for area/pincode autocomplete).
.\scripts\seed_locations.ps1

# 3. Start the backend (host/port/reload all come from config).
.\scripts\run.ps1
```

Then load the extension:

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and choose the `extension/` folder.
4. Click the extension's toolbar icon to open the side panel.

The header shows a health dot; when it is green, enter a Category and Location
and click **Search**. Full walkthrough in [`docs/USER-GUIDE.md`](docs/USER-GUIDE.md).

Useful backend URLs while it is running:

- **API docs:** http://127.0.0.1:8000/docs
- **Health:** http://127.0.0.1:8000/api/v1/health

Stop the backend with `Ctrl+C`.

---

## Providers

| Provider | Value | How it works | Email | Notes |
|---|---|---|---|---|
| Google Maps | `google_maps` | Headless Chromium scrape **on the server** | Rare on Maps directly; the enricher mines the business website | Best coverage; a single query lists only ~100 places (auto-expansion goes further). Against Google's ToS. |
| Google Maps (in your browser) | `google_maps_client` | The extension scrapes **in the user's own tab**; the server only receives and stores | Same — the server enriches from the business website | Same coverage as above, but each user's requests leave from their own IP instead of the server's. See below. |
| Google Places API | `google_places` | The official Places API (New) Text Search over HTTP + JSON. **No browser** | Phone and website come from the API; the enricher mines the website for email | About 1 s per area, no CAPTCHA, legal. Paid per request (Text Search Enterprise SKU, 1,000 free a month), at most 60 places per query. Off until both `LG_GOOGLE_PLACES__ENABLED=true` and an API key are set; see DEPLOYMENT.md §4.4. |
| OpenStreetMap | `open_street_map` | HTTP + JSON via Nominatim (geocode) + Overpass (POIs) | None from OSM itself, but a listed `website` is enriched for email | Free, legal, no anti-bot. Coverage varies by area. |

### Where Google scraping runs

A hosted deployment sends every user's Google traffic from **one** IP address,
which is the signal anti-bot systems key on — and when it trips, it stops the
product for everyone at once. `client_scrape.google_execution` decides who does
the fetching:

| Value | Who fetches | Trade |
|---|---|---|
| `server` (default) | This backend, from its own IP | Simple, nothing to install. Fine for a local or single-user install; a shared one gets blocked as it grows. |
| `client` | Each user's own browser, via the extension | Every user's requests carry their own address, so one user's block does not affect anyone else — and a CAPTCHA can be solved by the person sitting there. In exchange, the activity is associated with **that user's** signed-in Google account, which the extension discloses and asks consent for before its first search. |

The two are mutually exclusive: in `client` mode the server-side Google provider
is not registered at all, so it cannot be selected by accident. Operator guidance
is in [`DEPLOYMENT.md`](DEPLOYMENT.md) §4.3.

**JustDial is not available.** A feasibility spike found it behind Akamai Bot
Manager (empty HTML shell to plain HTTP, protocol errors to a stealth browser),
so no provider was built. Details: [`docs/JUSTDIAL-SPIKE.md`](docs/JUSTDIAL-SPIKE.md).

The Provider dropdown in the extension is populated from `GET /api/v1/providers`,
so it only ever offers providers the backend has actually registered.

---

## API surface

All endpoints sit behind `/api/v1`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Aggregate health probe (200 healthy/degraded, 503 unhealthy) |
| `GET` | `/providers` | Registered scraper providers |
| `GET` | `/categories?q=&limit=` | Business-category autocomplete |
| `GET` | `/locations/pincode/{pincode}` | Areas registered under a 6-digit pincode |
| `GET` | `/locations/search?q=&limit=` | Area-name autocomplete, ranked |
| `POST` | `/search` | Submit a search → `202` + `job_id` |
| `GET` | `/search` | List recent jobs |
| `GET` | `/search/{job_id}` | Poll a job's status |
| `DELETE` | `/search/{job_id}` | Cancel a pending/running job |
| `GET` | `/search/{job_id}/results` | The job's leads |
| `GET` | `/search/{job_id}/export` | Download the job's leads as `.xlsx` |

---

## Scripts

All scripts live in `scripts/` and are run from the project root.

```powershell
.\scripts\setup.ps1            # create .venv, install backend[dev], seed .env
.\scripts\setup.ps1 -Force     # rebuild the virtual environment from scratch

.\scripts\seed_locations.ps1   # load the pincode/area catalogue (idempotent)
.\scripts\seed_locations.ps1 -Force   # wipe and reload it

.\scripts\run.ps1              # start the backend
.\scripts\run.ps1 -Environment production

.\scripts\migrate.ps1          # apply DB migrations (the app also does this at startup)

.\scripts\test.ps1             # everything
.\scripts\test.ps1 -Unit       # fast, isolated
.\scripts\test.ps1 -Integration # drives the real ASGI app
.\scripts\test.ps1 -Coverage   # + coverage report

.\scripts\lint.ps1             # ruff + ruff format + mypy (strict)
.\scripts\lint.ps1 -Fix        # apply what can be fixed automatically
```

A change is not done until `lint.ps1` and `test.ps1` are both green.

---

## Configuration

Layered. Highest priority wins:

| Priority | Source | Purpose |
|---|---|---|
| 1 | Environment variables (`LG_SERVER__PORT=9000`) | Ad-hoc overrides |
| 2 | `.env` | Secrets and machine-specific settings. Git-ignored. |
| 3 | `config/<environment>.yaml` | Per-environment differences |
| 4 | `config/default.yaml` | Every default. Committed. |

Nested keys map to environment variables with a `__` delimiter and an `LG_`
prefix: `logging.level` → `LG_LOGGING__LEVEL`.

Layers deep-merge, so an overlay only states what actually differs. An unknown
key is a hard error, not a silent no-op — a typo in a config file will not
quietly do nothing.

The main sections in `config/default.yaml`:

| Section | Controls |
|---|---|
| `server` | Host, port, reload, CORS origin regex, graceful-shutdown timeout |
| `database` | SQLite URL, WAL, `busy_timeout_ms` (15s — the wait a writer gets before erroring, sized for parallel jobs) |
| `scraping` | Headless flag, timeouts, `default_max_results`, stealth, pagination guardrails, detail-page fetch |
| `enrichment` | Website fetch timeout, robots, contact-page depth, email denylist |
| `jobs` | Job scheduling and fairness (below), enrichment concurrency, progress interval, auto-expansion bounds |
| `openstreetmap` | Nominatim/Overpass URLs, user agent, `max_elements`, retry/backoff |

### Job scheduling

Searches are queued, not run on the request. Jobs sit in **one FIFO queue per
owner**, served **round-robin**, so no tenant's backlog can push another's job
behind it — a single expanding search may legitimately hold a slot for the full
30-minute budget. Separate pools then bound the expensive parts, because a
browser scrape and an HTTP scrape do not cost the same thing:

| `jobs.*` key | Default | Controls |
|---|---|---|
| `max_concurrent_jobs` | `3` | Jobs running at once across all owners. The global ceiling. |
| `max_concurrent_jobs_per_owner` | `1` | How many of those slots one owner may hold. At `1` a single-user install runs one job at a time, exactly as before fair scheduling. |
| `browser_scrape_concurrency` | `1` | Browser scrapes (Google Maps) at once. Keep at `1` without a proxy pool: parallel sweeps from one IP invite a block. |
| `browserless_scrape_concurrency` | `3` | HTTP-only scrapes (OpenStreetMap) at once. Wider — the limit is the free endpoint's politeness policy, not local resources. |
| `global_enrichment_concurrency` | `10` | Website fetches in flight across all jobs, so parallel jobs cannot multiply into a crawler. |
| `lead_enrichment_concurrency` | `5` | Website fetches within one job. |

The startup log line `Search runner started.` prints the first five, so the
values in force are readable without tracing config layers. Deployment guidance for a
shared server is in [`DEPLOYMENT.md`](DEPLOYMENT.md) §4.2.

Switch environment:

```powershell
$env:LG_APP__ENVIRONMENT = "production"
```

---

## Layout

```
backend/
  app/
    core/            config, logging, exceptions, DI container
    domain/          entities, enums, ports  (plain Python -- no frameworks)
    modules/         feature modules: system (health), scraping
    api/             FastAPI routers, error handling, middleware
    schemas/         Pydantic wire-format DTOs
    infrastructure/  adapters: SQLAlchemy, Playwright, httpx, export
    common/          shared utilities
  tests/             unit/ and integration/
config/              default.yaml + per-environment overlays
data/                SQLite database, logs, exports  (git-ignored)
extension/           Chrome extension (MV3 side panel)
scripts/             setup.ps1, run.ps1, migrate.ps1, seed_locations.ps1, test.ps1, lint.ps1
docs/                ARCHITECTURE.md, USER-GUIDE.md, design docs
```

### The architectural rule

The dependency arrow points **inwards**:

- `domain` imports nothing but the standard library.
- `modules` import `domain` and `core`, never each other.
- `infrastructure` implements the ports that `domain` declares.
- `api` translates HTTP and holds no business logic.
- `core/container.py` is the **only** place a port is bound to an adapter.

This is what lets a new provider be added without touching business logic, and
SQLite be swapped for Postgres. `backend/tests/unit/test_architecture.py`
enforces it mechanically — a violation fails the build.

---

## Documentation

- [`docs/USER-GUIDE.md`](docs/USER-GUIDE.md) — run the app, do a search, get more leads, export.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — the durable design record.
- [`docs/MILESTONE-2-DESIGN.md`](docs/MILESTONE-2-DESIGN.md) — coverage & targeting (categories, pincode, whole-city).
- [`docs/MILESTONE-3-DESIGN.md`](docs/MILESTONE-3-DESIGN.md) — additional providers (OpenStreetMap).
- [`docs/JUSTDIAL-SPIKE.md`](docs/JUSTDIAL-SPIKE.md) — why JustDial is not a provider.

---

## Logs

`data/logs/app.log` — everything, as JSON, one object per line.
`data/logs/error.log` — errors only, so a failure is never buried in debug noise.
Console output is short and human-readable.

Every log line carries a `request_id` (and, for search work, a `job_id`). When
something fails, the API response includes that id — one search over `app.log`
finds every line the failing request produced, including lines emitted deep
inside the scraper.

---

## Legal

Scraping Google Maps is contrary to Google's Terms of Service, and business
contact details are personal data under India's DPDP Act and the GDPR. This tool
stores everything locally and rate-limits itself, but the lawful basis for
collecting and later contacting these leads is the operator's responsibility.
OpenStreetMap is an openly licensed alternative with no anti-bot terms, but the
same data-protection duties apply to any personal data you collect from it.
