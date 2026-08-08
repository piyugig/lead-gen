# Step 6 — Chrome Extension (MV3) — Design Contract

> **Status:** APPROVED 2026-07-21. Authoritative contract for Step 6; implemented
> **exactly as written**, one module per response, each with complete runnable
> files (no TODOs/placeholders), verified before the next. Mirrors the design-first
> discipline of Steps 3b-ii / 4 / 5. **Verification approach confirmed:** manual
> load-unpacked against the live backend (no JS toolchain, per D2).
>
> **Progress:** Modules 6.1–6.4 DONE (2026-07-21): shell+health+settings, API
> client+types+errors, search form+providers+submit, and poller+status+cancel+
> re-attach. Next: Module 6.5 (Results table + CSV export — final integration).
>
> **Minor build-order note (6.1):** the `ApiClient` request core (`api/client.js`)
> and `ApiError` (`api/errors.js`) were introduced in 6.1 rather than 6.2, because
> `ui/health.js` must call the backend and the architecture forbids `ui/*` calling
> `fetch` directly. This is foundation code (the shared `_request` + the error
> envelope parser), not throwaway; 6.2 extends `client.js` with the remaining
> endpoint methods and adds `api/types.js`.

---

## 1. Purpose & scope

Step 6 delivers the **user-facing UI** for the Lead Generator: a Chrome MV3
extension that drives the already-complete backend API. The user enters a
**Category + Location**, the extension submits an async search, polls it to
completion showing live progress, renders the enriched leads, and lets the user
download them as CSV.

**In scope:** the extension only. It is a thin client over the HTTP API — it owns
no scraping, enrichment, storage, or business logic. All of that lives in the
backend and is done.

**Out of scope (unchanged from the locked project boundaries):** no CRM, no email
sending, no campaign automation, no auth/accounts (local-first, single user), no
new backend endpoints. If the extension needs something the API doesn't expose, we
stop and add it to the backend in its own step — we do **not** invent client-side
workarounds.

---

## 2. Locked decisions (approved 2026-07-21 — do not relitigate)

| # | Decision | Choice | Consequence |
|---|---|---|---|
| D1 | UI surface | **Side Panel** (`chrome.sidePanel`, Chrome 114+) | Stays open during multi-minute scrapes; roomy for a live results table. Toolbar-icon click opens the panel. |
| D2 | Tech stack | **Vanilla JS (ES modules) + HTML/CSS, no build step** | Files load directly as MV3 expects; zero npm/node toolchain; every file complete and runnable as shipped. Types documented via JSDoc. |
| D3 | Job tracking | **UI-only polling + re-attach** | Poll `GET /search/{id}` only while the panel is open; persist the active `job_id` to `chrome.storage` so reopening re-attaches to the still-running backend job. No background service worker poll loop, no desktop notifications. |
| D4 | Backend URL | **Editable default** | Default `http://127.0.0.1:8000`; editable in a small in-panel settings view, saved to `chrome.storage`. |

**Why these fit:** the backend already persists job state in SQLite and runs jobs
independently of any client, so the extension never needs to *own* a running job —
it only needs to submit, observe, and re-attach by id. The Side Panel keeps the
observer alive for the normal case; `chrome.storage` covers the close-and-reopen
case. That makes a background service-worker poll loop and its extra
permissions/lifecycle unnecessary. Vanilla JS keeps the client as toolchain-free
as the "local-first" project intends.

---

## 3. The backend contract this client binds to (verified against code)

Base: `http://<host>:<port>/api/v1` (default `127.0.0.1:8000`). CORS on the
backend already allows `^chrome-extension://[a-p]{32}$`, so the extension's real
origin is accepted with no backend change.

| Method & path | Purpose | Success | Notable failures |
|---|---|---|---|
| `GET /health` | Is the backend up/serving | `200` healthy or degraded; `503` unhealthy | body is `HealthResponse`; `Cache-Control: no-store` |
| `GET /providers` | Selectable scraper sources | `200 {providers: ["google_maps"]}` | — |
| `POST /search` | Submit a search | `202 {job_id, status}` + `Location` header | `422` validation, `404` provider not found |
| `GET /search/{id}` | Poll one job | `200 SearchStatusResponse` | `404` job not found |
| `GET /search` | Recent jobs, newest first | `200 {jobs: [...]}` | — |
| `DELETE /search/{id}` | Cancel pending/running | `200 SearchStatusResponse` | `404`, `409` (already terminal) |
| `GET /search/{id}/results` | A job's leads | `200 {job_id, count, leads: [...]}` | `404` |
| `GET /search/{id}/export` | Leads as CSV | `200 text/csv` attachment | `404` |

**`SearchStatusResponse` fields the UI consumes:** `job_id`, `status`
(`pending|running|completed|partial|failed|cancelled`), `query{category,
location, max_results, providers}`, `leads_found` (live while running),
`created_at`, `started_at`, `finished_at`, `duration_seconds`, `message`,
`error_code`, `error_message`.

**`LeadResponse` fields the table renders:** `name`, `category`, `phone`,
`primary_email`, `emails[]`, `website`, `address`, `city`, `rating`,
`reviews_count`, `source`, `source_ref`, `status`.

**Error envelope (every non-2xx):** `{ error: { code, message, retryable,
details, request_id } }`. The client **branches on `error.code`** (stable),
**displays `error.message`** (human-safe), respects `retryable`, and surfaces
`request_id` in a details/debug affordance so a user can quote it.

---

## 4. Extension architecture (SOLID — one responsibility per file)

No build step, so the on-disk layout **is** the shipped extension. ES modules
(`import`/`export`) load natively in MV3 pages and workers (`"type": "module"`).

```
extension/
  manifest.json            # MV3 manifest (D1/D3/D4 → permissions, side_panel, action)
  service_worker.js        # minimal: sidePanel.setPanelBehavior (open-on-action-click) ONLY
  sidepanel.html           # the panel shell: form region, status region, results region, settings
  sidepanel.js             # composition root: wires modules to the DOM, owns the view-state machine
  styles.css               # all styling; light/dark via prefers-color-scheme; no external CSS

  core/
    config.js              # backend base URL: default + get/set via chrome.storage; buildApiBase()
    storage.js             # thin async wrapper over chrome.storage.local (get/set/remove, namespaced)
    log.js                 # tiny leveled console logger (mirrors the backend's "logging everywhere")

  api/
    client.js              # ApiClient: fetch wrapper + one method per endpoint; returns typed data
    errors.js              # ApiError (code/message/retryable/details/requestId) + fromResponse()
    types.js               # JSDoc @typedef for SearchStatus, Lead, Provider, etc. (no runtime code)

  ui/
    state.js               # ViewState enum + reducer: idle→submitting→tracking→done/failed/cancelled
    form.js                # search form: fields, provider <select>, validation, emits a SearchRequest
    poller.js              # Poller: interval loop over getJob(); start/stop; onTick/onTerminal; backoff
    status.js              # renders the status panel (progress, leads_found, message, error, cancel)
    results.js             # renders the leads table + empty/partial states
    export.js              # CSV download: fetch blob → object URL → <a download> click
    settings.js            # settings view: edit + save backend URL; re-runs health check
    health.js              # health dot: calls client.health(); green/amber/red + label

  icons/
    icon16.png icon32.png icon48.png icon128.png   # toolbar/store icons (generated, checked in)
```

**Dependency direction (enforced by convention, mirroring the backend's layering):**
`ui/*` → `api/*` + `core/*`; `api/*` → `core/*`; `core/*` → nothing but browser
APIs. `sidepanel.js` is the only place that touches both the DOM tree and the
module graph (composition root). `api/*` and `core/*` never touch the DOM; `ui/*`
never calls `fetch` directly (always through `ApiClient`). This keeps the client
testable by inspection and swappable (e.g. a future full-page surface reuses
`api/` + `core/` untouched).

---

## 5. manifest.json (the exact shape)

```jsonc
{
  "manifest_version": 3,
  "name": "Lead Generator",
  "version": "0.1.0",
  "description": "Search a category + location and collect enriched business leads.",
  "minimum_chrome_version": "114",              // sidePanel API
  "permissions": ["sidePanel", "storage"],
  "host_permissions": ["http://127.0.0.1/*", "http://localhost/*"],
  "action": { "default_title": "Lead Generator", "default_icon": { ... } },
  "side_panel": { "default_path": "sidepanel.html" },
  "background": { "service_worker": "service_worker.js", "type": "module" },
  "icons": { "16": ..., "32": ..., "48": ..., "128": ... }
}
```

- **`permissions`:** `sidePanel` (open/host the panel) + `storage` (persist
  backend URL and active `job_id`). Nothing else — no `tabs`, `notifications`,
  `downloads`, or `<all_urls>`.
- **`host_permissions`:** localhost only, matching D4's editable-but-local URL.
  Both `127.0.0.1` and `localhost` so either form of the configured URL works.
- **`service_worker`:** exists **only** to call
  `chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true })` so clicking
  the toolbar icon opens the panel. It runs **no** poll loop (per D3). This is the
  single, deliberate use of the SW.

---

## 6. View-state machine (`ui/state.js`)

One explicit state at a time; the panel renders from it. Transitions are the only
way state changes, so the UI can never show a stale mix.

```
        ┌─────────────────────────── new search / reset ───────────────────────────┐
        ▼                                                                            │
   ┌────────┐  submit valid   ┌───────────┐  202 job_id   ┌──────────┐  terminal    │
   │  IDLE  │ ───────────────▶│ SUBMITTING│ ─────────────▶│ TRACKING │ ────────────▶ DONE
   └────────┘                 └───────────┘               └──────────┘   (completed/
        ▲  ▲                        │ 4xx/5xx                 │ cancel     partial)
        │  │ backend down           ▼                         ▼           FAILED / CANCELLED
   DISCONNECTED ◀── health fail  ERROR (inline, stay IDLE)  (DELETE)      └─▶ results shown
```

- **IDLE:** form enabled; health dot reflects last `GET /health`.
- **SUBMITTING:** form disabled, submitting spinner; on `202` store `job_id` →
  TRACKING; on error → back to IDLE with an inline error (branched on `error.code`).
- **TRACKING:** `Poller` runs; show status + live `leads_found`; Cancel enabled.
- **Terminal (completed/partial/failed/cancelled):** poller stops; fetch results;
  render table (partial still shows what was found); Failed shows
  `error_code`/`error_message`; export enabled when `count > 0`.
- **Re-attach on open:** if `chrome.storage` holds an active `job_id`, the panel
  opens straight into TRACKING/terminal for that job (one `GET /search/{id}`),
  not IDLE.
- **DISCONNECTED:** any request failing to reach the backend flips the health dot
  red and shows a "backend unreachable — check it's running / open settings"
  banner; Search is blocked until health recovers.

---

## 7. Polling strategy (`ui/poller.js`)

- Interval: **2s** while `pending`/`running` (config constant, not magic-scattered).
- Stop conditions: job `status.is_terminal` (completed/partial/failed/cancelled),
  Cancel pressed, panel closed (poller torn down), or the job 404s (treat as gone
  → clear stored `job_id`, return to IDLE with a notice).
- Transient network error mid-poll: don't kill the job view — mark the health dot
  amber, keep polling with a short capped backoff (2s → 4s → 8s, reset on success).
- Single in-flight poll at a time (no overlap): each tick awaits the previous.
- Live rendering: every tick updates `leads_found` and elapsed time from
  `SearchStatusResponse`; the results table is fetched **once** on reaching a
  terminal state (not every tick) — polling watches status, not the full lead set.

---

## 8. Data & persistence (`chrome.storage.local`, via `core/storage.js`)

Namespaced keys, nothing sensitive stored:

| Key | Value | Set when | Read when |
|---|---|---|---|
| `backendBaseUrl` | string (default `http://127.0.0.1:8000`) | settings save | app start, every request |
| `activeJobId` | string \| null | on `202` submit; cleared on reset / job-gone | panel open (re-attach) |
| `lastQuery` | `{category, location, max_results, provider}` | on submit | panel open (repopulate form) |

No leads are cached client-side — they always come from
`GET /search/{id}/results`, the backend's source of truth. Reopening re-fetches.

---

## 9. Export (`ui/export.js`)

CSV comes from the backend (`GET /search/{id}/export`, `text/csv` attachment). To
avoid a `downloads` permission, the client **fetches the CSV** (CORS-allowed),
wraps it in a `Blob`, creates an object URL, and clicks a synthetic
`<a download="search-<id>.csv">`. Filename mirrors the backend's
`Content-Disposition`. Disabled unless the terminal job has `count > 0`.

---

## 10. Error handling (`api/errors.js` + UI)

- `ApiClient` parses every non-2xx into an `ApiError` from the standard envelope;
  a body that isn't the envelope (shouldn't happen, but e.g. a proxy 502) becomes
  an `ApiError` with a synthetic code (`UNEXPECTED_RESPONSE`).
- A `fetch` that never reached the server (backend down) → `ApiError` with code
  `BACKEND_UNREACHABLE`, `retryable: true`.
- UI branches on `error.code` for behavior (e.g. `VALIDATION_ERROR` → highlight the
  form; `PROVIDER_NOT_FOUND` → reload providers; `BACKEND_UNREACHABLE` →
  disconnected banner), always **shows `error.message`**, and exposes `request_id`
  in a collapsible "details" line for support. Never invents its own copy for a
  failure the backend already described.

---

## 11. Step 6 build order (one module per response, each verified before the next)

| M | Deliverable | Files | Verify (load-unpacked, backend running) |
|---|---|---|---|
| **6.1** | **Shell + health + settings** | `manifest.json`, `service_worker.js`, `sidepanel.html`, `styles.css`, `core/{config,storage,log}.js`, `ui/{settings,health}.js`, icons | Icon opens the side panel; health dot goes green against a live backend, red when it's down; edit+save backend URL persists across reopen. |
| **6.2** | **API client + types + errors** | `api/{client,errors,types}.js` | Drive each method from the panel console against the live backend; verify success shapes and that a forced 404/422 yields a typed `ApiError` with `code`/`request_id`. |
| **6.3** | **Search form + providers + submit** | `ui/{form,state}.js`, wire into `sidepanel.js` | Providers populate from `/providers`; invalid input is blocked client-side; a valid submit returns `202`, stores `activeJobId`, and enters TRACKING. |
| **6.4** | **Poller + status + cancel + re-attach** | `ui/{poller,status}.js` | Live `leads_found`/elapsed tick every 2s; job reaches a terminal state and stops cleanly; Cancel drives DELETE→CANCELLED; closing and reopening the panel re-attaches to the running job. |
| **6.5** | **Results table + CSV export (integration)** | `ui/{results,export}.js` | Full path Category+Location → running → table of enriched leads (all fields) → CSV downloads and opens correctly; partial and empty states render; "New search" resets to IDLE. |

Each response: **what/why → complete files → how to run → how to verify → stop.**

---

## 12. Verification approach (honest, given "no build")

The repo's `scripts\test.ps1` is **pytest (Python)** — it does not and will not
cover extension JS, because D2 deliberately adds no JS toolchain. So Step 6
verification is **manual, scripted, and reproducible**, not automated:

- Each module ships a **written verification checklist** (the "Verify" column
  above, expanded) driven by loading the unpacked extension
  (`chrome://extensions` → Developer mode → Load unpacked → `extension/`) against a
  locally running backend (`scripts\run.ps1`).
- The backend's own **494 pytest tests stay the contract's guarantee** for the API
  the client depends on; the extension is verified against that real, running API,
  not mocks.
- `core/` and `api/` are written as pure, DOM-free modules specifically so their
  logic is inspectable and, if we later choose, unit-testable without a browser.

> **One thing to confirm at approval:** are you happy with **manual load-unpacked
> verification** for the extension (consistent with the no-build decision), or do
> you want a lightweight JS test setup added later as its own step? Default, unless
> you say otherwise: manual verification now; revisit a JS test harness in Step 7
> (Tests + Docs) if desired.

---

## 13. Risks & anti-patterns to avoid

| Risk / anti-pattern | Mitigation |
|---|---|
| Popup-style assumptions leaking in (UI teardown killing a job) | Jobs live in the backend; the client only observes. Closing the panel never cancels a job — only DELETE does. |
| Service worker growing a poll loop / business logic | The SW is frozen at one line (panel behavior). All polling is in `ui/poller.js`, alive only while the panel is open (D3). |
| `fetch` scattered through UI code | All network access goes through `ApiClient`; `ui/*` never calls `fetch` directly. |
| Magic numbers (interval, backoff, default URL) | Centralized as named constants in `core/config.js`; nothing hardcoded inline (matches backend "config-driven"). |
| CORS/origin mismatch | Backend regex `^chrome-extension://[a-p]{32}$` already matches a real unpacked-extension origin; no backend change. `host_permissions` cover localhost. |
| Client re-deriving error copy | Always display `error.message` from the envelope; branch only on `error.code`. |
| Stale results after re-attach | Leads are never cached; always re-fetched from `/results` on reaching terminal. |

---

## 14. Definition of done for Step 6

- All 5 modules delivered, each with complete runnable files (no TODOs/placeholders).
- Loading the unpacked extension against a running backend completes the full loop:
  enter Category + Location → submit → live progress → enriched leads table → CSV
  download — including the partial (CAPTCHA), empty, failed, and cancelled paths.
- Re-attach works: close the panel mid-job, reopen, and it resumes tracking.
- Settings: backend URL is editable and persists; health dot reflects reality.
- No new backend endpoints were needed (or, if one genuinely was, it was added in
  its own backend step first, not worked around in the client).
- `docs/HANDOFF.md` and the memory files updated to mark Step 6 complete and point
  at Step 7 (Tests + Docs).
```
