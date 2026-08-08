# Step 5 — App + API / Job Runner: Design

**Date:** 2026-07-20 · **Status:** proposed (awaiting approval) · **Depends on:**
Steps 1–4 (foundation, domain+DB, scraper engine, enrichment — all complete).

> Honours the locked constraints: layered hexagonal (domain imports stdlib only;
> ports & adapters; the container is the sole composition root); additive only;
> reuse existing pieces. Locked project decisions this step implements: `POST
> /search` is **async → `202 + job_id`, client polls**; an **in-process asyncio**
> runner with **state in SQLite** (no Celery); scrapers **stream** so partial
> results survive a CAPTCHA.

---

## 1. Objective & scope

Turn the finished engine (scrape → enrich → persist) into a running application: a
REST API that accepts a search, runs it asynchronously, and lets the client poll
for status, read the leads, and export them to CSV.

**Full API surface (approved D4):**

```
POST   /api/v1/search              -> 202 { job_id, status }   (submit)
GET    /api/v1/search/{job_id}     -> job status               (poll)
GET    /api/v1/search              -> recent jobs
DELETE /api/v1/search/{job_id}     -> cancel a pending/running job
GET    /api/v1/search/{job_id}/results -> the job's leads
GET    /api/v1/search/{job_id}/export  -> the job's leads as CSV
GET    /api/v1/providers           -> available scraper sources
```

**Out of scope (later):** auth, pagination beyond a simple limit, WebSocket push
(polling only, as locked), the Chrome extension (Step 6), and multi-provider
merge policy beyond fingerprint dedup.

---

## 2. Locked decisions

| # | Decision | Choice |
|---|---|---|
| D1 | Job concurrency | **Serial** — one job runs at a time; a single worker drains a FIFO queue, extras stay PENDING in submission order. |
| D2 | Per-lead enrichment | **Bounded-concurrent pool** — up to N (config) websites enriched in parallel within a job. |
| D3 | Persistence cadence | **Incremental** — each lead is upserted the moment it is scraped + enriched; job progress ticks as it goes. |
| D4 | API surface | **Full** (the table above). |
| — | (project) | Async `202`+poll; in-process asyncio; SQLite state; streaming/PARTIAL. |

---

## 3. Data flow

```
POST /search
   │  validate -> SearchQuery (translate InvalidSearchQueryError -> 422)
   ▼
SearchRunner.submit(query)
   │  job_id = uuid4().hex ; SearchJob(PENDING, created_at=now)
   │  job_repo.create(job) ; queue.put_nowait(job_id)
   └─▶ return job  ───────────────────────────────▶  202 { job_id, status: pending }

[single worker loop]  job_id = await queue.get()
   ▼
SearchRunner._run_job(job_id)                     with job_context(job_id):
   │  load job; if cancelled-while-queued -> skip
   │  job.start(now) -> RUNNING ; job_repo.update
   │
   │  producer:  for provider in query.providers:
   │               async for business in registry.get(provider).scrape(query):
   │                 lead = build_lead(business, default_country_code=…)   (skip InvalidLead/Fingerprint)
   │                 await work_queue.put(lead)                            (bounded -> backpressure)
   │               (CaptchaDetected/Blocked -> stop producing, remember PARTIAL)
   │
   │  N enrichment workers (bounded pool):  lead = await work_queue.get()
   │      enriched = await enricher.enrich(lead)     (never raises for a site failure)
   │      persisted = await lead_repo.upsert(enriched)     (incremental)
   │      await job_lead_repo.link(job_id, persisted.lead_id)   (job-scoped results)
   │      counter += 1
   │
   │  progress ticker (single job-row writer during RUNNING):
   │      every progress_interval_s: job.report_progress(counter) ; job_repo.update
   │
   ▼  terminal transition (ticker stopped first, so one writer):
      exhausted        -> job.complete(now, leads_found=counter)          COMPLETED
      captcha/blocked  -> job.complete_partial(now, counter, message)     PARTIAL
      no results       -> job.complete(now, leads_found=0, message)       COMPLETED (empty)
      other ScraperError/timeout/parse/provider-missing -> job.fail(…)    FAILED
      cancelled mid-run-> job.cancel(now)                                 CANCELLED
```

Poll `GET /search/{job_id}` reads the job row; `GET …/results` reads the job's
leads via the association; both reflect incremental progress live.

---

## 4. Persistence addition — job↔lead linkage

Leads are **deduplicated across runs** (one row per fingerprint), so "the leads of
job X" cannot be recovered from the leads table alone. A small association table
records which job produced which lead (the chosen D4 endpoint needs it):

`job_leads` (NEW): `job_id` (FK→search_jobs, cascade), `lead_id` (FK→leads,
cascade), `UNIQUE(job_id, lead_id)`, index on `job_id`. Populated by the runner as
each lead is upserted; queried by the results/export endpoints.

This is **additive** (a new table + Alembic migration; in-memory DBs pick it up
from ORM metadata). No change to the leads/lead_emails schema. A repository method
lists a job's leads in discovery order.

Everything else is **reused**: `SearchJob` (full state machine), `SearchQuery`,
`JobStatus`, `JobRepositoryPort` (create/update/get/list_recent), `SqlJobRepository`
+ `SearchJobORM` + mappers, `LeadRepositoryPort.upsert`, `build_lead`,
`ScraperRegistry`, `EnricherPort`, `job_context`, and the API/deps/errors/schema
conventions.

---

## 5. Components & responsibilities

**`modules/search/runner.py` — `SearchRunner`** *(new `search` module)*
- Owns the FIFO queue + the single worker task; `submit`, `cancel`, `start`, `stop`.
- Executes one job: resolve providers, stream-scrape, build leads, enrich via a
  bounded worker pool, upsert + link incrementally, tick progress, and drive the
  `SearchJob` state machine. Owns error→state *meaning*.
- Injects `job_repository`, `lead_repository`, `job_lead_repository`,
  `scraper_registry`, `enricher`, the config, and an injectable `clock`/`sleep`.
- **MUST NOT** touch FastAPI/HTTP, Playwright, or httpx directly — it drives ports.

**`api/v1/search.py`** — the endpoints; thin. Validate → call `SearchRunner` /
repositories → map domain entities to schemas. Raises `AppError`s (auto-mapped).

**`api/v1/providers.py`** — `GET /providers` → `scraper_registry.available`.

**`schemas/search.py`** — frozen Pydantic: `SearchRequest` (category, location,
optional max_results, optional providers), `SearchAcceptedResponse` (job_id,
status), `SearchStatusResponse.from_domain(job)`, `LeadResponse.from_domain(lead)`,
`SearchResultsResponse`, `ProvidersResponse`.

**`infrastructure/export/csv_exporter.py` — `CsvExporter(ExporterPort)`** — turns
an iterable of `Lead` into CSV rows (stdlib `csv`); the endpoint streams it as a
download. New domain port `ExporterPort`.

**`infrastructure/repositories/job_lead_repository.py`** — the association adapter;
new `JobLeadRepositoryPort` in domain.

**Container** — new cached properties: `search_runner`, `job_lead_repository`,
`exporter`; `startup()` calls `search_runner.start()` and registers
`("job_runner", search_runner.stop)` so in-flight work is cancelled/drained on
shutdown (LIFO, before the browser/http/db it depends on).

---

## 6. Concurrency & lifecycle

- **Serial jobs (D1):** one worker task consumes the queue; a job fully finishes
  before the next dequeues. Submission returns immediately (job PENDING).
- **Bounded enrichment (D2):** within a job, a producer (the scrape stream) feeds a
  bounded `asyncio.Queue`; N enrichment workers drain it concurrently. Backpressure
  (a max queue size) stops a fast scrape from outrunning enrichment and ballooning
  memory. `enricher.enrich` never raises for a site failure, so a worker never dies.
- **Single job-row writer:** only the progress ticker writes the job row during
  RUNNING; it is stopped before the terminal transition — so job writes never race
  even though many workers run. Workers write only *lead* rows (+ associations).
- **Cancellation:** `DELETE` marks the job CANCELLED (repo + an in-memory set the
  runner checks between leads); a queued job is skipped, a running one stops
  cooperatively and finalises CANCELLED with the partial leads kept.
- **Shutdown:** `search_runner.stop()` cancels the worker (and the in-flight job's
  tasks), awaits them within the graceful window; the lifespan `finally` already
  calls `container.shutdown()`.

---

## 7. Error handling & job states

| Situation | Job outcome | HTTP (where surfaced) |
|---|---|---|
| Stream exhausts normally | `complete` → COMPLETED | — (async) |
| `NoResultsError` | `complete`, leads_found=0, message | — |
| `CaptchaDetectedError` / `BlockedByTargetError` after partials | `complete_partial` → PARTIAL | — |
| `OperationTimeout`/`Browser`/`Parse`/other `ScraperError` | `fail` → FAILED (error_code/message) | — |
| User cancels | `cancel` → CANCELLED | `DELETE` 200; 409 if already terminal |
| Invalid request body (blank, bad max_results/providers) | not created | 422 `VALIDATION_ERROR` |
| Unknown provider requested | not created | 404 `PROVIDER_NOT_FOUND` |
| `GET`/`DELETE` unknown job_id | — | 404 `JOB_NOT_FOUND` |

Per-lead failures never fail the job: a lead that won't build (`InvalidLeadError`/
`InvalidFingerprintError`) is skipped with a debug log; enrichment failure just
marks that lead ENRICHMENT_FAILED. Domain `InvalidSearchQueryError` is caught at
the endpoint and re-raised as `app.core.exceptions.ValidationError`.

---

## 8. Config — `JobsSection` (new)

| Field | Type | Default | Purpose |
|---|---|---|---|
| `lead_enrichment_concurrency` | int > 0 | `5` | N parallel website enrichments per job (D2). |
| `enrichment_queue_size` | int > 0 | `50` | Backpressure buffer between scrape and enrichment. |
| `progress_interval_s` | float > 0 | `2.0` | How often the job's `leads_found` is flushed while RUNNING. |
| `recent_jobs_limit` | int > 0 | `50` | Cap for `GET /search`. |

`max_results` per request defaults to and is capped by the existing
`scraping.default_max_results`.

---

## 9. API contract (shapes)

- **POST /search** body: `{ category, location, max_results?, providers? }` →
  **202** `{ job_id, status }` + `Location: /api/v1/search/{job_id}`.
- **GET /search/{job_id}** → `{ job_id, status, query{category,location,max_results,
  providers}, leads_found, created_at, started_at?, finished_at?, duration_seconds?,
  message?, error_code?, error_message? }`. 404 if unknown.
- **GET /search** → `{ jobs: [SearchStatusResponse, …] }` (recent first).
- **DELETE /search/{job_id}** → 200 status; 404 unknown; 409 if terminal.
- **GET /search/{job_id}/results** → `{ job_id, count, leads: [LeadResponse, …] }`;
  404 unknown.
- **GET /search/{job_id}/export** → `text/csv` attachment
  (`Content-Disposition`), one row per lead; 404 unknown.
- **GET /providers** → `{ providers: ["google_maps", …] }`.

---

## 10. Testing plan

- **Unit — `SearchRunner`** (fakes for scraper/enricher/repos): a happy scrape →
  COMPLETED with all leads upserted + linked; CAPTCHA mid-stream → PARTIAL keeping
  prior leads; scraper error → FAILED; empty → COMPLETED(0); unbuildable lead
  skipped; enrichment concurrency respected; cancellation stops mid-run → CANCELLED;
  serial ordering (second job waits).
- **Unit — `CsvExporter`**: header + rows, multiple emails joined, None fields
  blank, quoting/escaping.
- **Unit — schemas**: `from_domain` round-trips for job + lead.
- **Integration — job_lead_repository** (real SQLite): link + list-by-job in order.
- **Integration — the API** (real app via the in-process test client, a **fake
  scraper injected into the container** so no browser/network): submit → 202 →
  poll to COMPLETED → results → CSV export; validation 422; unknown job 404; cancel
  409-when-terminal; `GET /providers`; the whole submit→poll→results→export flow.

---

## 11. Module breakdown (one per response)

1. **Persistence linkage + config** — `job_leads` table (ORM + Alembic migration +
   mapper), `JobLeadRepositoryPort` + `SqlJobLeadRepository`, `JobsSection` config +
   YAML. Repo integration-tested.
2. **Job runner** — `modules/search/runner.py` `SearchRunner` (serial queue,
   bounded enrichment pool, incremental upsert+link, progress ticker, cancellation,
   state machine); container wiring (`search_runner` property, start/stop hook).
   Unit-tested with fakes.
3. **Search endpoints** — `schemas/search.py`, `api/v1/search.py` (POST/GET/GET-list/
   DELETE), deps, router line, domain→AppError translation. API integration tests.
4. **Results + CSV export** — `ExporterPort` + `CsvExporter`, results & export
   endpoints (+ schemas). Unit + API integration tests.
5. **Providers + final e2e** — `GET /providers`; full submit→poll→results→export
   integration test with a fake scraper; update `docs/HANDOFF.md`.

---

## 12. Directory tree

```
backend/app/
  domain/ports/
    exporter.py            (NEW)  ExporterPort
    repository.py          (EXTEND) JobLeadRepositoryPort
    __init__.py            (EXTEND) export the new ports
  infrastructure/
    db/
      models.py            (EXTEND) JobLeadORM (job_leads)
      mappers.py           (EXTEND) association mapping if needed
      migrations/          (EXTEND) new Alembic revision: job_leads
    repositories/
      job_lead_repository.py (NEW)  SqlJobLeadRepository
      __init__.py          (EXTEND)
    export/
      __init__.py          (EXTEND) export CsvExporter (was a stub)
      csv_exporter.py      (NEW)  CsvExporter(ExporterPort)
  modules/search/          (NEW module)
    __init__.py            (NEW)
    runner.py              (NEW)  SearchRunner
  api/v1/
    search.py              (NEW)  search endpoints
    providers.py           (NEW)  providers endpoint
  api/
    router.py              (EXTEND) include search + providers routers
    deps.py                (EXTEND) get_search_runner / get_job_repository / …
  schemas/
    search.py              (NEW)  request/response models
  core/
    config.py              (EXTEND) JobsSection + Settings.jobs
    container.py           (EXTEND) search_runner, job_lead_repository, exporter; start/stop hook
config/
  default.yaml             (EXTEND) jobs: block
backend/tests/             (NEW) unit + integration tests per module
```

---

## 13. Open questions (defaults chosen; flag to change)

- **O1 — job-scoped results via a `job_leads` table.** Chosen because D4's
  `/search/{id}/results` needs it and leads are cross-run deduplicated. Alternative:
  drop job-scoping and expose a global `GET /leads` + global export. Default: the
  association table (job-scoped, as the endpoint promises).
- **O2 — cancellation granularity.** Cooperative: a running job checks for cancel
  between leads, so cancel takes effect within one lead's enrichment, not instantly.
  Default: cooperative (simple, safe). Alternative: hard task-cancel (risk of a
  half-written lead).
```
