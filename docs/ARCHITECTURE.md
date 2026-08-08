# Architecture

Lead Generator is a **local-first lead scraper**. A user enters a category and a
location; a Chrome MV3 extension calls a local FastAPI backend; the backend
scrapes providers (Google Maps first), enriches each lead with an email pulled
from the business's own website, stores the results in SQLite, and exports CSV.

It is deliberately **not** a CRM, not an email-marketing tool, and not a
campaign automator. Those are separate future modules; keeping them out is what
lets this one stay small and correct.

This document is the durable record of the decisions the code is built on. It is
authoritative — where a comment and this file disagree, this file is the bug.

---

## Guiding principles

1. **Local-first.** The backend binds to `127.0.0.1` only. No data leaves the
   machine unless the user exports it. There is no cloud, no account, no
   telemetry.
2. **The domain is the centre, and it is pure.** Business rules depend on
   nothing — not the web framework, not the database, not the browser. Every
   outward dependency is inverted behind a *port*.
3. **Nothing is hardcoded.** Every tunable lives in `config/` (layered YAML →
   `.env` → environment variables). Constants in code are reserved for
   structural facts, never for values a user might reasonably change.
4. **Fail loud, fail early.** Misconfiguration raises at startup, not twenty
   minutes into a scrape. Every expected failure is a typed `AppError` with a
   stable code the extension can branch on.
5. **Partial results are results.** Scrapers stream, so a CAPTCHA halfway
   through a run finalises the job as `PARTIAL` with everything found so far
   kept — never discarded.

---

## Layered hexagonal (ports & adapters)

The codebase is a **modular monolith** arranged as concentric layers. The
**dependency rule** is absolute: source dependencies point *inward only*. An
inner layer never imports an outer one.

```
        ┌───────────────────────────────────────────────┐
        │                    api/                        │  HTTP: translates
        │        (routers, middleware, schemas)          │  requests ↔ responses
        │   ┌───────────────────────────────────────┐    │
        │   │              modules/                  │    │  application: the
        │   │   (scraping, enrichment, system)       │    │  use-cases / services
        │   │   ┌───────────────────────────────┐    │    │
        │   │   │           domain/             │    │    │  entities, value
        │   │   │  entities · value objects ·   │    │    │  objects, enums,
        │   │   │      enums · ports · errors   │    │    │  PORT interfaces
        │   │   └───────────────────────────────┘    │    │  (stdlib only)
        │   └───────────────────────────────────────┘    │
        │              infrastructure/                    │  adapters: db, http,
        │        (db, repositories, browser, http)        │  browser, export
        └───────────────────────────────────────────────┘
                          core/  — cross-cutting kernel
              (config, logging, constants, exceptions, container)
```

### The layers

| Layer | Package | May depend on | Responsibility |
|---|---|---|---|
| **Domain** | `app.domain` | the standard library **only** | Entities, value objects, enums, port interfaces, domain errors. The rules that would be true even if there were no HTTP and no database. |
| **Application** | `app.modules.*` | domain, core | Use-cases. Orchestrates ports to get work done (run a search, enrich a lead, aggregate health). One feature per module; modules never import each other. |
| **API** | `app.api` | domain, application, core | Translates HTTP ↔ domain. Depends on *ports and services*, never on adapters. Decides nothing; it validates, calls, and formats. |
| **Infrastructure** | `app.infrastructure` | domain, core | Adapters that *implement* the ports: SQLAlchemy repositories, the Playwright browser, the HTTP client, the CSV exporter. |
| **Core** | `app.core` | domain (+ everyone imports core) | The cross-cutting kernel: config, logging, constants, the exception hierarchy, and the composition root. |

### Why the domain imports nothing

The domain is plain Python — no FastAPI, no SQLAlchemy, no Pydantic, not even a
phone-number library. That purity is what lets us change the database schema
without touching a business rule, and test every rule with no I/O at all.

It has one sharp consequence, worth stating because it surprises people:

> The domain may not import `app.core.exceptions`.

`core` is an outer layer. So the domain raises its **own** errors from
`app.domain.errors`, which subclass the builtin `ValueError`. The API layer maps
those to the application's `ValidationError` (and its `VALIDATION_ERROR` wire
code) at the boundary. Two small hierarchies, kept separate on purpose, so the
inner one stays framework-free.

This rule is **not** enforced by convention. It is enforced by
`tests/unit/test_architecture.py`, which parses every module's imports with
`ast` and fails the build if the domain reaches outward, if two feature modules
import each other, or if the API imports an adapter directly. The layering is a
test, not a code-review argument.

---

## Ports & adapters

A *port* is an abstract interface the application depends on; an *adapter* is a
concrete implementation of it. The application only ever holds the port.

| Port (`app.domain.ports`) | Adapter (`app.infrastructure`) | Introduced |
|---|---|---|
| `HealthCheckPort` | `modules.system.checks.*` | Step 1 |
| `LeadRepositoryPort` | `infrastructure.repositories` | Step 2 |
| `JobRepositoryPort` | `infrastructure.repositories` | Step 2 |
| `ScraperPort` | `modules.scraping.providers.*` | Step 3 |
| `EnricherPort` | `modules.scraping.enrichment` | Step 4 |
| `ExporterPort` | `infrastructure.export` | Step 5 |

This is what makes the health endpoint honest as the system grows: each step
registers a new `HealthCheckPort`, and `GET /health` reports on it without a
line of the endpoint changing. It is the same reason Google Maps can be swapped
for JustDial, or SQLite for Postgres, without business logic noticing.

Adapters are wired to services in exactly one place — the **composition root**
at `app.core.container`. Nothing else constructs an adapter. This is the only
module in `core` permitted to import from `modules` and `infrastructure`, and
the architecture test grants it that single exception explicitly.

---

## The domain model (Step 2)

**Value objects** (`app.domain.value_objects`) are immutable, self-validating,
and defined entirely by their value, so equality means sameness:

- `PhoneNumber` — canonical **E.164** (`+919876543210`). `parse()` normalises a
  scraped string given a required region code; two spellings of one number
  compare equal, which is what deduplication rests on.
- `EmailAddress` — lower-cased and syntactically validated; exposes `.domain`.
- `Website` — an `http(s)` URL with scheme and host normalised; exposes `.domain`.
- `Fingerprint` — a SHA-256 digest of normalised parts. The value object only
  holds and validates the digest; *which* parts go into it is a policy owned by
  `modules.scraping.deduplicator`.

**Entities** (`app.domain.entities`):

- `RawBusiness` — a scraper's raw output, all optional strings. The untrusted
  edge, so one malformed field never aborts a whole scrape.
- `Lead` — the cleaned, deduplicated core record. Carries value objects and a
  `Fingerprint` identity. Emails are stored once as a tuple; `primary_email`
  (the first) is derived, so the flat `leads.email` column and the
  `lead_emails` table can never drift apart.
- `SearchQuery` — validated user input. `max_results` is required and has **no**
  default, so the ceiling always comes from configuration, never a hidden
  literal.
- `SearchJob` — the state machine behind the async search. Frozen: every
  transition (`start`, `complete`, `complete_partial`, `fail`, `cancel`) returns
  a new instance, and an illegal transition raises `IllegalJobTransitionError`
  rather than corrupting the record. Timestamps are injected, never read from
  the clock, so the entity is deterministic under test.

---

## Data & persistence

| Decision | Choice | Rationale |
|---|---|---|
| Store | **SQLite** via `sqlalchemy[asyncio]` + `aiosqlite` | Zero-config, single-file, perfect for a local tool. |
| Concurrency | **WAL** mode + `busy_timeout` | Lets `/results` read while a scrape job writes. |
| Emails | `lead_emails` one-to-many table **plus** a flat `leads.email` column | The table is the truth; the flat column makes CSV export and quick filters trivial. |
| Writes | `INSERT … ON CONFLICT(fingerprint) DO UPDATE` | Re-running a search refreshes rows instead of duplicating them. |
| Migrations | **Alembic** | Schema changes are versioned and reviewable. |

Relative database and artefact paths resolve against the project root, so the
app behaves identically however it is launched.

---

## The search flow (async by design)

`POST /search` does **not** block until the scrape finishes. It:

1. Validates the request into a `SearchQuery`, creates a `PENDING` `SearchJob`,
   persists it, and returns **`202 Accepted` + `job_id`** immediately.
2. Runs the scrape in an **in-process `asyncio` task** — no Celery, no broker.
   Job state is persisted in SQLite so a poll from any request sees it.
3. Streams leads from the scraper (`AsyncIterator`), enriches and upserts each,
   and advances the job's state as it goes.

The client polls `GET /search/{job_id}` until the status is terminal
(`COMPLETED`, `PARTIAL`, `FAILED`, or `CANCELLED`), then reads `GET /results`.
Streaming is what makes `PARTIAL` meaningful: interrupted work is kept, not lost.

---

## Cross-cutting concerns (`app.core`)

- **Config** — a layered loader: `config/default.yaml` → `config/<env>.yaml` →
  `.env` → environment variables (prefix `LG_`, nested delimiter `__`). Validated
  once at startup into a `Settings` object; nothing reads raw env vars elsewhere.
- **Logging** — structured JSON to file, human-readable to console, both carrying
  a per-request **correlation id** set by the ASGI middleware. Third-party
  loggers (uvicorn) are adopted so every line goes through the same formatters.
- **Errors** — one hierarchy (`AppError`) with a stable `code`, an HTTP status,
  and a `retryable` flag. One error envelope is emitted for every failure, so
  the extension has exactly one shape to parse.
- **Container** — the composition root. Opens the database engine on startup,
  registers shutdown hooks, and wires every adapter to its service.

---

## Build order

| Step | Scope | State |
|---|---|---|
| 1 | Foundation — config, logging, errors, health endpoint, architecture tests | ✅ Done |
| 2 | Domain + Database — entities, value objects, ports; SQLite engine, ORM, migrations, repositories | 🔨 In progress |
| 3 | Scraper engine — `ScraperPort`, Google Maps provider, streaming, retry/backoff | ⬜ |
| 4 | Enrichment — visit the business website, extract emails | ⬜ |
| 5 | Application + API — the async search flow, `/results`, CSV export | ⬜ |
| 6 | Chrome extension — MV3 UI over the API | ⬜ |
| 7 | Tests + docs — end-to-end coverage, user guide | ⬜ |

Each step is built, verified (tests + `ruff` + `mypy --strict` + a booting
server), and reviewed before the next begins.
