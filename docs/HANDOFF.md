# Handoff — resume here

> ✅ **MILESTONE 5 (Target-Driven Auto-Expanding Coverage) COMPLETE (2026-07-25)** —
> `docs/MILESTONE-5-DESIGN.md`. Fixes "1000 asked, ~100 returned": every search now
> auto-expands (default on) from its location across the **nearest** areas —
> **city-first, then outward** via real lat/lon in the catalogue — deduping until it
> hits Max results, a ~30-min/300-area safety stop, or coverage runs out. 5 modules
> done: M5.1 location coordinates (migration 0007 + GeoNames reseed, 198,399 rows
> 99.7% geocoded; `origin_of`/`nearest_areas`), M5.2 expanding runner (`_produce_expanding`),
> M5.3 domain/API default (`whole_city`→`expand: bool = True`, migration 0008), M5.4
> extension UX (single Location field + "Search only this exact location" checkbox),
> M5.5 docs + **live verify** (OSM Brooklyn restaurants: `expand=false`=100 vs
> `expand=true`=246 leads = 2.46×). Backend 661 tests + extension 58 tests, lint clean;
> durable DB at head 0008. **To use: restart backend (`scripts\run.ps1`, auto-migrates)
> + reload the extension.** For the real IT/NYC/1000 run, use Google Maps + Country USA.
> Full current state lives in the memory files under `.claude/projects/D--Lead-Generator/memory/`.
>
> ---
>
> 🚧 **MILESTONE 2 (Coverage & Targeting) IN PROGRESS (2026-07-22)** — approved design
> `docs/MILESTONE-2-DESIGN.md`. Adds category autocomplete, India pincode/area targeting, and
> multi-area coverage. **Done:** M2.1 (India Post pincode data → `locations` table + repo + gzip
> seeder; run `scripts\seed_locations.ps1`), M2.2 (`GET /locations/pincode/{}` + `/locations/search`),
> M2.3 (`GET /categories` curated autocomplete), M2.4 (extension: category autocomplete + pincode/area
> two-way autofill in the search form). **Plus two user-requested fixes:** pincode-only search;
> **I1** Google Maps detail-page phone fallback (list card rarely shows phone → open the detail page
> for phone-less leads; `scraping.detail_fetch_enabled`); **I2** export is now **XLSX** (openpyxl;
> phone/pincode as text so Excel doesn't mangle them; extension "Export Excel"). Also **removed the
> `max_results` server cap** (was clamping every search to 50). **M2.5 (multi-area coverage —
> domain + runner) DONE (2026-07-23):** a `whole_city` flag on the search request now fans a job
> out across the submitted location's district (`location_repository` expansion), scrapes each
> locality, dedups leads by fingerprint ACROSS areas, and merges them into ONE job — the real fix
> for the ~55-per-query ceiling. Bounded by `jobs.max_areas` (15) + `jobs.max_area_time_budget_s`
> (1200s); an erroring/anti-bot area is skipped (job→PARTIAL, not FAILED); cancel is honoured
> between areas. New migration `0004` adds `search_jobs.whole_city`; single-area behaviour is
> unchanged. Suite: **552 tests, lint clean (150 files)**; durable DB migrated to head 0004.
>
> ✅ **M2.6 (F3 extension UI) DONE (2026-07-23) — MILESTONE 2 IS FEATURE-COMPLETE.** A "Search
> whole city" checkbox in `extension/ui/form.js` flows `wholeCity`→`whole_city` through
> `api/client.js` (`submitSearch` sends it only when set; `mapQuery` reads it back, default false)
> and `api/types.js`; `ui/status.js` shows a "Whole-city search" tag + a city-aware PARTIAL summary
> (single-area wording unchanged); `styles.css` gains `.field-check*` + `.status-card__tag`.
> Verified: `node --check` all 17 JS + a Node DOM-stub harness (8 client/form checks) + a status
> render smoke (3). Backend untouched. All three M2 features shipped (F1 categories, F2 pincode/area,
> F3 multi-area coverage). Only the manual load-unpacked browser check of the whole-city UI remains.
> **NEXT: Step 7 — Tests + Docs** (needs light scoping first; candidates: run.ps1/migrate.ps1
> CWD-vs-root fix, an optional committed extension JS test harness, README for the whole-city
> feature + its per-area `max_results` semantic). KNOWN: the flaky search-runner test stays
> diagnosed + mitigated (see `.continue-here.md` `i2_and_flaky_finding` — a timing artifact, not a prod bug).
>
> ✅ **STEP 6 (CHROME EXTENSION — MV3) COMPLETE (2026-07-22) — all 5 modules done.** Approved
> design in `docs/STEP-6-DESIGN.md` (decisions: **Side Panel**; **vanilla JS, no build**;
> **UI-only polling + re-attach**; **editable localhost backend URL**). The `extension/` folder
> is now the full user-facing app: enter Category + Location → live progress → enriched leads →
> CSV. Modules: **6.1** shell + health dot + settings (`manifest.json` MV3 sidePanel+storage;
> one-line `service_worker.js`; `sidepanel.html/.js/.css`; `core/{config,storage,log}.js`;
> generated PNG icons). **6.2** API client (`api/{client,errors,types}.js` — one method per
> endpoint, snake→camel mappers, typed `ApiError` from the envelope). **6.3** search form +
> providers + submit (`ui/{form,state}.js`; ViewState machine). **6.4** poller + status +
> cancel + re-attach (`ui/{poller,status}.js`; 2s poll, capped backoff, terminal handling,
> re-attach to a running job on reopen). **6.5** results table + CSV export (`ui/{results,export}.js`
> — lead cards for all fields, empty state, CSV via Blob→`<a download>`, no `downloads` perm).
> Backend needs no change — CORS already allows `chrome-extension://[a-p]{32}`. **Verified
> automatable parts:** `node --check` all 16 JS, import graph, HTML-id cross-check, Node tests
> (state store, poller happy/transient/gone/stop, results render + export), and a stub-DOM boot
> of the whole panel — all clean. Live-browser UX (spinner/cancel/re-attach/download) is the
> user's load-unpacked check (`chrome://extensions` → Load unpacked → `extension/`).
> **How to run for testing:** boot the backend from the PROJECT ROOT (the SQLite path resolves
> against CWD): `PYTHONPATH=backend python -m app.main` (or `scripts\run.ps1`), then load the
> unpacked extension. **Next per build order: Step 7 — Tests + Docs** (final hardening/docs pass;
> candidate items: a JS test harness for the extension if desired, and fixing `run.ps1`'s
> CWD-vs-root quirk).
>
> **Mid-Step-6 backend change (2026-07-22):** removed the `max_results` server cap — a request
> may now ask for any size (`default_max_results` is only the default when omitted; no ceiling).
> Was clamping every request to 50. Updated `_to_query` + schema + config comment + 2 tests.
> **503 tests pass, lint clean.** Removed a leftover debug script `backend/_repro_hang.py`.
>
> ✅ **STEP 5 (APP + API / JOB RUNNER) COMPLETE (2026-07-21) — all 5 modules done.** Approved
> design in `docs/STEP-5-DESIGN.md`. Delivered: `job_leads` linkage table (+ migration 0002)
> + `JobLeadRepositoryPort`/`SqlJobLeadRepository` + `JobsSection` config (M1); `SearchRunner`
> (`modules/scraping/runner.py` — serial FIFO worker, bounded enrichment pool, incremental
> upsert+link, single-writer progress ticker, cooperative cancel, `SearchJob` state machine)
> wired into the container with a start/stop shutdown hook (M2); search endpoints —
> `POST /search`→202+job_id, `GET /search/{id}`, `GET /search`, `DELETE /search/{id}` (M3);
> `ExporterPort`+`CsvExporter` + `GET /search/{id}/results` + `/export` CSV download (M4);
> `GET /providers` + full submit→poll→results→export e2e test (M5). Error→state: CAPTCHA→PARTIAL,
> empty→COMPLETED(0), scraper error→FAILED, cancel→CANCELLED; `enrich()` never fails a job.
> Verified: lint clean (138 files), **494 tests**; real boot logs `Search runner started`.
> **The backend is now a running application** (`POST /search` async + poll + results + CSV).
> **Next per build order: Step 6 — Chrome Extension** (MV3; calls this API). Then Step 7 (Tests+Docs).
>
> ✅ **STEP 4 (ENRICHMENT) COMPLETE (2026-07-20) — all 5 modules done.** Approved design
> in `docs/STEP-4-DESIGN.md` (httpx; homepage + bounded contact/about pages;
> mailto+text+de-obfuscation; respect robots). Delivered: `HttpClientPort` +
> `HttpxClient` (Module 1); `email_extractor` + `email_filter` (Module 2);
> `link_finder` + `RobotsGate` (Module 3); `EnricherPort` + `WebsiteEnricher`
> (Module 4); container wiring — `http_client` + `enricher` properties, `("http",
> aclose)` shutdown hook, config-driven `EnrichmentSection` — plus a real-httpx
> loopback integration test (Module 5). Semantics: unreachable homepage →
> ENRICHMENT_FAILED; reachable (even empty/non-2xx/robots-skipped) → ENRICHED;
> no website / disabled → unchanged; `enrich()` never raises for a site failure.
> Verified: lint clean (126 files), **464 tests**, real boot logs `enrichment=True`
> + the `http` shutdown hook. Scraper engine (Step 3) also complete.
> **Next per build order: Step 5 — App + API / job runner** (`POST /search` returns
> `202 + job_id`; in-process asyncio runner scrapes via `scraper_registry`, enriches
> via `enricher`, persists via `lead_repository`; client polls). Nothing wires the
> enricher into a job yet — Step 5 does.

**Last updated:** 2026-07-17, during Step 3b-ii (impl Module 5 of 7 done).
**State:** Steps 1–2 complete; scraping core (3a) + browser layer (3b-i) done.
**Maxun review** done → `docs/MAXUN-REVIEW.md`. **Step 3b-ii design approved** →
`docs/STEP-3B-II-DESIGN.md` (authoritative — implement exactly as written). Now
**executing 3b-ii in 7 logical modules**; each ships impl + unit tests + docs and
must pass tests/lint/types before the next.
- **Done:** impl Module 1 — shared extraction; Module 2 — **Collector +
  normalization** (`domain/navigation.py` [`PageSnapshot`], `extraction/
  normalize.py`, `modules/scraping/collector.py`); Module 3 — **browser engine
  enhancements** (`browser/{stealth,resource_blocking,waiting,consent}.py`);
  Module 4 — **pagination engine** (`browser/pagination.py`, `paginate()` on the
  port + adapter, `NavigationPlan`/`PaginationStrategy` in `domain/navigation.py`);
  Module 5 — **Google Maps provider** (`providers/google_maps/{selectors,parser,
  provider}.py` + 7 HTML fixtures). `GoogleMapsScraper` is unregistered so far.
- **Next:** impl Module 6 — **wiring** (`core/container.py`): build the
  `GoogleMapsScraper` (inject `browser`, `fingerprint`=partial(fingerprint_for,
  default_country_code), `RetryPolicy` from `ScrapingSection`), register it in a
  `ScraperRegistry`, and expose the registry for the Step-5 job runner.
- Verified: **396 tests pass** (391 non-browser + 5 Chromium smoke), ruff +
  ruff-format + mypy (strict, 107 files) clean.
- **NOTE — deliberate deviation (Module 3):** `playwright-stealth` was **not**
  added; a self-contained config-driven stealth was implemented instead.

**3b-ii implementation order (from the design doc):** 1 shared extraction (DONE) →
2 collector + normalization → 3 browser engine enhancements (stealth/consent/
resource-block/waiting) → 4 pagination engine → 5 Google Maps provider
(selectors+parser+provider) → 6 wiring (container + registry) → 7 integration tests.

**Rules the user set for 3b-ii:** one logical module per response; no redesign,
no jumping ahead; after each module give What/Files/Why/Tests/Risks/Next. New deps
already added: `selectolax` (HTML parse), and `playwright-stealth` will be added in
Module 3. Sibling-recovery robustness deliberately placed in the collector
(Module 2), not the extractor (needs the `max_results` count hint).

---

## How to pick this back up

```powershell
cd "D:\Lead Generator"
.\scripts\test.ps1      # expect: 273 passed
.\scripts\lint.ps1      # expect: Clean (ruff lint + ruff format + mypy strict)
.\scripts\migrate.ps1   # apply DB migrations without booting the server
.\scripts\run.ps1       # then open http://127.0.0.1:8000/docs
```

If all three are green, the foundation is intact and Step 2 can begin. Nothing
needs reinstalling — `.venv` survives a reboot.

---

## Decisions already locked in (do not relitigate)

| Decision | Choice |
|---|---|
| Architecture | Layered hexagonal (ports & adapters), modular monolith |
| Python | **3.13.14** — installed at `C:\Users\Admin\AppData\Local\Programs\Python\Python313` |
| Email storage | `lead_emails` one-to-many table **plus** the flat `leads.email` column |
| Search API | Asynchronous: `POST /search` returns `202 + job_id`; the client polls |
| Job execution | In-process `asyncio` task with state persisted in SQLite. No Celery. |
| Scrapers | Stream results (`AsyncIterator`) so partial results survive a CAPTCHA |
| Config | Layered YAML → `.env` → env vars. Nothing hardcoded. |
| DI | Hand-written container at `backend/app/core/container.py` |

---

## What exists (Step 1)

**Verified working:** 103 tests pass, ruff + mypy (strict) clean, the server boots
and `GET /api/v1/health` returns `200 healthy` with three real component probes.

- `backend/pyproject.toml` — deps, ruff, mypy strict, pytest
- `config/` — `default.yaml`, `development.yaml`, `production.yaml`, `test.yaml`
- `.env.example`, `.gitignore`
- `backend/app/core/` — `constants`, `context` (correlation ids), `exceptions`
  (full hierarchy), `config` (layered loader), `logging_config` (JSON + console),
  `container` (composition root)
- `backend/app/domain/` — `enums.HealthStatus`, `entities.{ComponentHealth,SystemHealth}`,
  `ports/health.HealthCheckPort`
- `backend/app/modules/system/` — `checks.py` (3 real probes), `service.py` (aggregation)
- `backend/app/api/` — `deps`, `errors` (one error envelope for every failure),
  `middleware` (pure ASGI, correlation + timing), `router`, `v1/health`
- `backend/app/schemas/` — `common.ErrorResponse`, `health.HealthResponse`
- `backend/app/main.py` — app factory + lifespan
- `backend/tests/` — 103 tests, including `test_architecture.py` which enforces
  the layer boundaries mechanically
- `scripts/` — `setup.ps1`, `run.ps1`, `test.ps1`, `lint.ps1`
- `README.md`, `backend/README.md`

**Deliberately empty**, with a docstring stating which step fills them:
`app/infrastructure/{db,repositories,browser,http,export}/`,
`app/modules/scraping/{providers,enrichment}/`, `app/common/`, `extension/`.

---

## Loose ends carried into Step 2

1. ~~**`docs/ARCHITECTURE.md` is not written to disk yet.**~~ **Done in Module 2a** —
   written to `docs/ARCHITECTURE.md`, the target the README links to.
2. **Uvicorn access logs are duplicating our request log.** `access_log=False` is
   passed in `main.py:run()`, but `uvicorn.access` lines still reach `app.log`
   (visible when run with `reload=True`). Harmless — they are correctly formatted
   and carry the correlation id — but it is redundant. Silence `uvicorn.access` in
   `logging_config._adopt_third_party_loggers` when `log_requests` is on.
3. **Starlette deprecation warning** about `httpx` in `TestClient`. Cosmetic; it
   will resolve when the pinned versions move.

---

## Module 2a — Domain layer (DONE, 2026-07-15)

Pure-stdlib domain, enforced by `test_architecture.py`. 84 new tests.

- `domain/enums.py` — added `LeadStatus`, `JobStatus` (with `is_terminal` /
  `is_successful`), `SourceType`
- `domain/errors.py` (NEW) — domain-pure error hierarchy subclassing `ValueError`
  (`DomainError` → `InvalidValueError` → `Invalid{PhoneNumber,Email,Website,
  Fingerprint,Lead,SearchQuery}Error`, plus `IllegalJobTransitionError`). Needed
  because the domain may not import `app.core.exceptions`; the API maps these to
  `ValidationError` in Step 5.
- `domain/value_objects.py` (NEW) — `PhoneNumber` (E.164, `parse` needs a required
  region code), `EmailAddress`, `Website`, `Fingerprint` (SHA-256 of parts; the
  *strategy* stays in the deduplicator for 2b)
- `domain/entities.py` — added `RawBusiness`, `Lead` (emails stored once,
  `primary_email` derived), `SearchQuery` (`max_results` required, no default),
  `SearchJob` (frozen state machine with transition guards)
- `domain/ports/repository.py` (NEW) — `LeadRepositoryPort`, `JobRepositoryPort`;
  exported from `domain/ports/__init__.py`

## Module 2b — Database (DONE, 2026-07-15)

New deps installed and pinned in `pyproject.toml`: `SQLAlchemy[asyncio]`,
`aiosqlite`, `alembic`.

- `infrastructure/db/base.py` — `Base` (declarative, with a constraint naming
  convention) and `UtcDateTime` (a `TypeDecorator` that guarantees tz-aware UTC
  round-trips, closing SQLite's timezone gap)
- `infrastructure/db/models.py` — `LeadORM`, `LeadEmailORM`, `SearchJobORM`
- `infrastructure/db/engine.py` — `Database` + `create_database`: async engine,
  per-connection PRAGMAs (`foreign_keys=ON`, WAL, `busy_timeout`), `StaticPool`
  for in-memory so the schema is shared, session factory, `ping`/`create_all`/`dispose`
- `infrastructure/db/mappers.py` — ORM ↔ domain translation (the only place that
  knows a `Lead` is a row + child email rows)
- `infrastructure/db/migrations.py` — `apply_migrations` (sync Alembic, run via
  `to_thread` so it never nests an event loop)
- `infrastructure/repositories/` — `SqlLeadRepository` (upsert via
  `INSERT ... ON CONFLICT(fingerprint) DO UPDATE ... RETURNING`, emails replaced
  wholesale) and `SqlJobRepository`
- `modules/scraping/deduplicator.py` — `fingerprint_for`: `source+source_ref` →
  else normalised phone (source-agnostic, so providers merge) → else
  `name+address+city`
- `modules/system/checks.py` — `DatabaseHealthCheck` (critical), injected a
  `probe` callable so the module stays free of SQLAlchemy
- `container.py` — builds the `Database`, exposes `lead_repository` /
  `job_repository`, registers the database check, and in `_init_database` creates
  the schema (in-memory → `create_all`; durable → Alembic `upgrade head`) and
  registers the dispose hook
- `backend/alembic/` — `env.py` (sync, single-source URL from Settings),
  `versions/0001_initial_schema.py`
- `scripts/migrate.ps1` — apply migrations without booting

## FIXED — the slow PowerShell test suite (async test client)

Previously `test.ps1` took ~100s under Windows PowerShell (vs ~12s under Git
Bash). Cause: every integration test drove the app through Starlette's sync
`TestClient`, which runs the ASGI app (and SQLAlchemy's greenlet async bridge) in
an anyio **portal thread**; tearing that thread down cost ~2.7s per test on this
machine (security-software first-chance-exception monitoring of `powershell.exe`
children).

**Fix (2026-07-16):** `tests/_client.py` provides `lifespan_client`, an async
`httpx.AsyncClient` bound to the app via `app.router.lifespan_context` and run in
pytest's **own** event loop — no portal thread. The `client`/`failing_client`
fixtures and every integration test are now `async`. Result: **~5s in both
shells** (was 100s in PowerShell). The greenlet access-violation noise is gone
too, so `-p no:faulthandler` was removed and crash diagnostics are back on. Bonus:
the app is now tested the way uvicorn runs it — a single event loop, no thread hop.

## Module 3a — Scraping core (DONE, 2026-07-16)

Framework-free, fully unit-tested without a browser.

- `domain/ports/scraper.py` — `ScraperPort` (streams `RawBusiness` via
  `AsyncIterator`, so a mid-scrape CAPTCHA still yields `PARTIAL` results);
  exported from `domain/ports/__init__.py`
- `common/retry.py` — `RetryPolicy` + `retry_async`: exponential backoff, capped,
  jittered; retries **only** `AppError`s marked `retryable`; `CancelledError`
  never retried; injectable `sleep`/`jitter_source` so the schedule is asserted
  without real waiting
- `modules/scraping/lead_builder.py` — `build_lead`: `RawBusiness` → `Lead`,
  parses phone/website into value objects (bad ones dropped, lead kept), computes
  the fingerprint, starts at `NEW` with no emails (enrichment fills them in 3b/4)
- `modules/scraping/registry.py` — `ScraperRegistry`: `SourceType` → `ScraperPort`
  lookup; unknown → `ProviderNotFoundError`, duplicate registration → loud `ValueError`
- **Bug fixed in passing:** `Website` value object (2a) accepted `"not a url"`
  because `urlparse` reads it as a host-with-spaces. Added a hostname regex; now
  rejected. Regression test added.

## Module 3b-i — Browser layer (DONE, 2026-07-16)

New dep `playwright` installed; `playwright install chromium` run.

- `domain/ports/browser.py` — `BrowserPort` (domain-pure): `fetch(url, wait_for_
  selector, scroll_selector, max_scrolls) -> html`; exported from `ports/__init__`
- `infrastructure/browser/playwright_browser.py` — `PlaywrightBrowser`: **lazy**
  Chromium (launches on first fetch, not at startup, so tests/read-only runs pay
  nothing), fresh context per fetch, scroll-to-load, Playwright errors → retryable
  `OperationTimeoutError`/`BrowserError`, `health_snapshot()`, `stop()`
- `config` — new `scraping:` section (headless, timeout, `default_country_code`,
  locale, user_agent, viewport, max_scrolls, scroll_settle_ms, default_max_results)
  + `ScrapingSection` in `Settings`
- `modules/system/checks.py` — `BrowserHealthCheck` (non-critical; idle/running →
  healthy, crashed → degraded; never launches Chromium)
- `container.py` — `browser` property (lazy), health check wired into `/health`,
  stop hook registered
- Real-Chromium smoke test drives local `file://` pages: render, wait-for-selector,
  scroll-loads-lazy-content, timeout→retryable error

## Step 3b-ii Module 2 — Collector + normalization (DONE, 2026-07-17)

Pure, browser-free library code; +42 tests (27 normalize, 8 collector, 7 snapshot).

- `domain/navigation.py` (NEW) — `PageSnapshot` (html + url + step), the pure-data
  engine→collector contract. Introduced now because the collector consumes it;
  the *input* half (`NavigationPlan`, `PaginationStrategy`) is deferred to the
  browser-engine module (Module 3/4) that consumes it, and will EXTEND this file.
- `modules/scraping/extraction/normalize.py` (NEW) — the **reusable, provider-
  agnostic** normalization layer the user asked for. A registry of named, pure
  `(value, ctx) -> value|None` transforms (`whitespace`, `lowercase`, `digits`,
  `integer`, `decimal`, `absolute_url`, `strip_tracking_params`, `clean_url`) +
  `NormalizationContext(base_url)`, `normalize_value`, `apply_field_transforms`,
  `validate_transforms`, `UnknownTransformError`. **No Google-Maps specifics** —
  provider-specific transforms stay in the provider's parser (Module 5), never here.
  Serves future providers (websites/JustDial/IndiaMART/Yellow Pages/directories)
  unchanged.
- `modules/scraping/collector.py` (NEW) — `ResultCollector`: snapshots → provider
  `parse` → dedupe by fingerprint → cap at `max_results` → stream `RawBusiness`.
  The fingerprint function is **injected** (`FingerprintFn`) so the collector holds
  no region/phone detail; `InvalidFingerprintError` → skip record (not fatal).
  Async-generator: hitting the limit `return`s and `aclose()`s the snapshot source
  (tears the browser page down); a mid-stream CAPTCHA propagates *after* prior
  records are yielded (PARTIAL semantics). Exposes `count` for the Step-5 runner.
- `extraction/__init__.py` (EXTEND) — re-exports the normalize public surface.
- **Design deviations from the tree, both deliberate & noted:** `PageSnapshot`
  landed one module early (collector needs it); `test_navigation_plan.py` becomes
  `test_page_snapshot.py` (the plan doesn't exist yet). Module 1 untouched.

## Step 3b-ii Module 3 — Browser engine enhancements (DONE, 2026-07-17)

Provider-agnostic browser capabilities, all config-driven; +27 tests. No Google
Maps assumptions anywhere in the engine.

- `config.py` `ScrapingSection` (EXTEND) — new knobs: `stealth_enabled`,
  `timezone_id`, `launch_args`; `block_resources`, `blocked_resource_types`
  (validated against Playwright's category set), `blocked_url_keywords`;
  `stability_window_ms`, `stability_poll_ms`, `stability_timeout_ms`,
  `networkidle_timeout_ms`. `config/default.yaml` mirrors them. Everything the
  engine does is a config value — nothing hardcoded on/off.
- `browser/stealth.py` (NEW) — pure, config-driven policy: `launch_args`,
  `context_options` (coherent timezone), `init_scripts` (`navigator.webdriver`
  patch). All gated on `stealth_enabled`; provider-agnostic (uniform stealth).
- `browser/resource_blocking.py` (NEW) — `should_block` (pure predicate, by
  request *category* + configurable URL *keywords*, never hardcoded domains) +
  `install` (Playwright routing). Blocks images/media/fonts by default.
- `browser/waiting.py` (NEW) — `wait_for_selector`, `settle_network` (capped,
  non-fatal networkidle), and `wait_for_stable_count` — a deterministic
  count-debounce (injected clock/sleep/count-source) that replaces fixed
  post-scroll sleeps and logs each poll (reason/poll/elapsed).
- `browser/consent.py` (NEW) — `dismiss(page, selectors, timeout)`: Escape +
  first-present-click. Provider-agnostic (selectors supplied by caller). Used by
  paginate in Module 4.
- `playwright_browser.py` (EXTEND) — `fetch` now launches with stealth args,
  merges stealth context options + init scripts, and installs resource blocking
  before navigation. `fetch`'s public contract is unchanged.
- `common/retry.py` (EXTEND) — retry warnings now carry `reason`, `attempt`, and
  `elapsed_ms` (injectable `clock`), so every retry is observable.
- **Consumed by Module 4:** `waiting.wait_for_stable_count`/`settle_network` and
  `consent.dismiss` are the primitives `paginate` will drive per `NavigationPlan`.

## Step 3b-ii Module 4 — Pagination engine (DONE, 2026-07-17)

Provider-agnostic multi-page navigation; +25 tests. Dispatches on strategy, never
on provider; never assumes infinite scroll.

- `domain/navigation.py` (EXTEND) — `PaginationStrategy` (SCROLL_FEED / CLICK_NEXT
  / CLICK_LOAD_MORE) + `NavigationPlan` (strategy + structural selectors +
  optional `block_resources` override). Self-validating: each strategy requires
  its driving selector; item/consent selectors non-blank.
- `domain/ports/browser.py` (EXTEND) — new abstract `paginate(url, plan) ->
  AsyncIterator[PageSnapshot]` alongside `fetch`.
- `infrastructure/browser/pagination.py` (NEW) — **Playwright-free** engine: a
  `PageController` Protocol + `paginate()` loop. Stops on content-signature
  no-progress (`max_no_progress_steps`), signature cycle (revisited page),
  end-sentinel, or hard caps (`max_steps`/`max_time_s`). `_advance` dispatches by
  strategy via `match`/`assert_never`; CLICK_LOAD_MORE falls back to scroll.
  Every step + advance + stop is a structured log line. `StepObservation` +
  `PaginationLimits` are its DTOs.
- `playwright_browser.py` (EXTEND) — implements `paginate` (reuses new
  `_new_context`; installs resource blocking with the plan's optional override);
  private `_PlaywrightPageController` backs the Protocol using Module 3's
  `waiting`/`consent` primitives (deterministic — no arbitrary sleeps); `_signature`
  = sha256(url + count + first-5 item texts).
- `config.py` + `default.yaml` (EXTEND) — `max_pagination_steps` (60),
  `max_no_progress_steps` (3), `max_pagination_time_s` (120).
- **Reviewability note:** `fetch`'s context creation was extracted into
  `_new_context` (behaviour-identical) so `fetch` and `paginate` share it; the
  existing browser smoke tests still pass unchanged.
- **Consumed by Module 5:** the provider builds a `NavigationPlan` + URL and does
  `collector.collect(browser.paginate(url, plan), limit=max_results)`.

## Step 3b-ii Module 5 — Google Maps provider (DONE, 2026-07-17)

The reference `ScraperPort`. All Google assumptions inside the package; shared
modules untouched (only an additive `element_present` helper added to the shared
`html_extractor`). +29 tests, all fixture-driven.

- `providers/google_maps/selectors.py` (NEW) — pure data: `SEARCH_URL_TEMPLATE`,
  structural selectors (`RESULTS_FEED`, `RESULT_CARD`, `END_SENTINEL`,
  `CONSENT_BUTTONS`), the `FIELD_MAP` (each `FieldSpec` documented with why it
  exists + when its fallback fires), and text signatures (`NO_RESULTS`/`CAPTCHA`/
  `BLOCK`). The one file to edit on a Google markup change.
- `providers/google_maps/parser.py` (NEW) — `parse_snapshot(html) ->
  list[RawBusiness]` (generic extractor + Maps quirks: `source_ref` from the
  place link, category·address split, rating/reviews coercion) and
  `detect_block(html)`. Browser-free. Distinguishes empty search (`[]`) /
  anti-bot wall (`[]`, provider raises) / stale selectors (`ParseError`).
- `providers/google_maps/provider.py` (NEW) — `GoogleMapsScraper(ScraperPort)`:
  builds URL + `NavigationPlan`, drives `paginate` → `_guarded_snapshots`
  (CAPTCHA/block detection) → `ResultCollector`. Translates every engine/DOM
  signal to a domain error **with provider/term context**; empty run →
  `NoResultsError`; retries a transient failure only while nothing has yielded
  (idempotent), never mid-stream (PARTIAL preserved).
- `extraction/html_extractor.py` (EXTEND, additive) — `element_present(html,
  selector)`: keeps selectolax behind the shared extractor so the parser stays
  backend-free. Provider-agnostic.
- `tests/fixtures/google_maps/` (NEW) — `results_feed`, `missing_fields`,
  `layout_variation`, `duplicates`, `no_results`, `consent_wall`, `captcha`.
- **Fingerprint injection:** provider takes a `fingerprint` callable (Module 6
  supplies `partial(fingerprint_for, default_country_code=cfg)`), so the provider
  itself stays free of region/phone detail.
- **CAPTCHA/block detection** landed here (deferred from Module 4 as noted): the
  provider inspects each snapshot's HTML via `detect_block` and raises the typed
  error — the engine stays provider-agnostic.

## Module 3b-ii — Google Maps provider (next, not yet approved)

- `modules/scraping/providers/selectors.py` — the Google Maps DOM contract
  (the file a `PARSE_ERROR` spike points at)
- `modules/scraping/providers/parser.py` — pure `html -> Iterator[RawBusiness]`,
  unit-tested against fixture HTML (no browser)
- `modules/scraping/providers/google_maps.py` — `GoogleMapsScraper(ScraperPort)`:
  builds the search URL, drives `BrowserPort` (scroll the results feed), feeds the
  parser, streams `RawBusiness`; CAPTCHA/anti-bot → yield-so-far then raise → `PARTIAL`
- container wiring: build `ScraperRegistry`, register the provider, expose the
  registry for the Step 5 job runner
- NOTE: live Google Maps selectors can't be verified offline here; the parser is
  tested against representative fixtures, live-DOM validation is an operational task
