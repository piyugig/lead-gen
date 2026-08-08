# Milestone 7 — Hybrid Execution (client-side Google scraping)

**Status:** **COMPLETE (2026-07-29)** — all six modules built and verified. M7.0 returned
a conditional GO (`M7.0-WEBSTORE-POLICY-SPIKE.md`); M7.1–M7.5 delivered the design
below with two recorded deviations, both noted in §8. Outstanding from the spike:
**C1** (a privacy-policy URL on nqd.ai, the owner's action) and **C5** (submit to
the store once, with the final permission set) — both belong to P5.
**Date:** 2026-07-28 (design), 2026-07-29 (completed)
**Amends:** `MILESTONE-6-DESIGN.md` §P4 (provider policy) and its "OSM-first" mitigation.
**Depends on:** M6 P1–P4 (Docker, auth, subscription, multi-tenancy) — all complete.

---

## 1. The problem this solves

M6 turned a local-first tool into a centralized, multi-tenant service: one backend
on the owner's server, every user's extension calling it. That is what makes the
subscription un-bypassable — and it is also what creates the defect:

> **Every user's every Google search leaves from one IP: the owner's.**

A hundred users searching ten times a day is a thousand Google Maps sessions from
a single address. Google's anti-bot systems key on exactly that. When it trips,
it does not degrade one user — it stops the product for everyone at once.

The standard fix is a paid rotating-proxy pool. `ProxySection` was built for it in
P4.2 (b) and is live-verified. **The owner cannot fund proxies at this stage**, so
the mitigation exists but cannot be switched on.

### 1.1 Why "just default to OpenStreetMap" was rejected

The M6 provider policy said "OSM-first, Google opt-in". Measured on the owner's
real target (2026-07-28, live, both providers, same query, `expand=false`,
`max_results=100`, category "software company" / location "New York"):

| Metric | Google Maps | OpenStreetMap |
|---|---|---|
| Leads returned | **100** (hit the cap — more were available) | **47** (exhausted) |
| Phone present | 94% | 55% |
| Website present | 93% | 68% |
| Email harvested | 50% | 28% |
| Socials harvested | 64% | 43% |
| Category / rating | 100% / 95% | 0% / 0% |
| **Leads with email or socials** | **70** | **21** |
| **Leads with any contact** | **97** | **30** |

Worse, only ~19 of the 47 OSM records were actually in New York City: Nominatim's
bounding box for "New York" crosses the Hudson, so Hoboken, Jersey City, Wayne and
Little Falls came back as matches, and 16 records carried no city at all.

OpenStreetMap is community-mapped, so it covers what people physically map —
cafés, shops, restaurants (a Brooklyn restaurant sweep returned 246 leads in M4) —
and barely covers office-based businesses, which is precisely the target market.
**Defaulting to OSM would cut reachable leads from 70 to 21 in the one category the
product is being sold for.** Rejected on the evidence.

### 1.2 The insight

The IP problem and the lead-quality problem are two different problems, and the
OSM-default proposal tried to solve both with one lever, paying for the first with
the second. They separate cleanly:

- **Lead quality** is a provider question → keep Google Maps as the default.
- **Ban exposure** is a *network origin* question → stop sending everyone's Google
  traffic from one address.

There is a way to fix the origin that costs nothing: **each user already has a
browser and an IP address.** Let their Google scraping run there.

---

## 2. The design in one line

> **The extension becomes a remote worker for browser scrapes. The server stays
> the brain.**

The server still owns the job, the search strategy, the location catalogue,
deduplication, enrichment, storage, export and the subscription gate. The only
thing that moves to the user's machine is the part that touches Google: fetching
and reading the results pages.

```
  User's Chrome                              Owner's server
  ┌───────────────────────┐                  ┌────────────────────────────┐
  │ Side panel (UI)       │  submit search   │ SearchRunner (unchanged)   │
  │                       │ ───────────────► │  ├ area expansion (M5)     │
  │ Scrape worker         │  pull task       │  ├ dedup by fingerprint    │
  │  ├ opens a Maps tab   │ ◄─────────────── │  ├ enrichment (emails/     │
  │  ├ scrolls, reads DOM │                  │  │   socials from sites)   │
  │  └ posts raw results  │ ───────────────► │  ├ SQLite + owner_id       │
  │                       │  batches         │  └ XLSX export             │
  │  ▲ USER'S OWN IP      │                  │ auth + subscription gate   │
  └───────────────────────┘                  └────────────────────────────┘
```

---

## 3. What moves, what stays

| Concern | Today | After M7 | Why |
|---|---|---|---|
| Google Maps page fetch + parse | Server (Playwright) | **User's Chrome** | The whole point: the user's own IP. |
| OpenStreetMap | Server | **Server** | HTTP API, no ban risk, no browser needed. |
| Website enrichment (emails/socials) | Server | **Server** | Thousands of unrelated small-business sites — not a ban vector, and moving it would multiply client work for no benefit. |
| Area expansion (M5) | Server | **Server** | Needs the 198k-row location catalogue. The client never sees it. |
| Lead building, fingerprint, dedup | Server | **Server** | Client output is untrusted; identity must be decided by us. |
| Storage, export, job state | Server | **Server** | Also what keeps the subscription un-bypassable. |
| Auth, entitlement, rate limits | Server | **Server** | Unchanged. |

Everything in the "stays" column is code that already exists and is already tested.
M7 adds an input path; it does not rewrite the pipeline.

---

## 4. Decisions to lock (approve or amend before any code)

**D1 — Server orchestrates, client executes.** The client never owns a job, never
decides what to search next, and never writes to the database. It asks "what
should I scrape?", scrapes it, and posts what it saw. *Rejected alternative:* the
client owning the whole search and uploading finished leads — it would move dedup
and expansion into untrusted code and make the subscription gate cosmetic.

**D2 — Only Google Maps moves.** OSM and enrichment stay server-side. *Rejected
alternative:* moving enrichment too — it triples client work and website fetches
are not what gets banned.

**D3 — Client-submitted data is untrusted input.** This is a genuinely new
security surface: until now every business record was produced by our own code.
Every posted record is schema-validated, length-capped, count-capped against the
task's `max_results`, and rate-limited per owner. Malformed records are dropped,
not stored.

**D4 — Selectors travel from the server in the task payload.** The extension ships
the *algorithm* (scroll, detect no-progress, read fields); the server sends the
*CSS selectors and field map*. A Google redesign then stays a server-side config
change — as it is today — instead of an extension release waiting on Web Store
review. This is the single most important structural decision in the milestone.

**D5 — The scrape runs in a visible tab.** Not an offscreen document. It costs a
visible tab, and it buys something no server-side scrape can have: **when Google
shows a CAPTCHA, the user can solve it themselves** and the scrape continues.
Today a CAPTCHA ends the run as `PARTIAL`.

**D6 — The worker loop lives in the side panel, not the service worker.** An MV3
service worker is killed after ~30s idle and cannot be relied on for a multi-minute
scrape. Consequence to accept and document: **closing the side panel pauses the
scrape**; the task lease then expires and the job finishes `PARTIAL` with a clear
message.

**D7 — `ScraperPort.scrape` gains a `job_id` keyword.** A client-fed scraper must
know which job's channel it is draining, and the runner already has the job at the
call site (`_scrape_query_into`). *Rejected alternative:* a job-scoped scraper
factory or an `isinstance` branch in the runner — both put knowledge of a specific
provider back into the runner, which A2 deliberately removed.

**D8 — Server-side Google stays, config-gated, as a fallback.** Deleting it would
strand the owner's own local runs and leave no recourse if a user's browser cannot
scrape. `scraping.google_execution: client | server` (default `client` in
production, `server` for local single-user use).

---

## 5. The protocol

Three endpoints, all mounted behind the existing `require_subscription` dependency
(so an expired subscription cannot scrape), all scoped by `_require_owned_job`
(so one tenant cannot pull another tenant's task).

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/search/{job_id}/scrape-task` | Ask for work. `200` with a task, `204` if the server has nothing ready yet (poll again), `409` once the job is terminal. |
| `POST /api/v1/search/{job_id}/scrape-task/{task_id}/batch` | Post a chunk of raw businesses as they are found. Called repeatedly — this is what preserves streaming and therefore `PARTIAL` semantics. |
| `POST /api/v1/search/{job_id}/scrape-task/{task_id}/complete` | Report the outcome: `ok`, `no_results`, `blocked`, or `error`. |

**Task payload** (server → client): `task_id`, `term`, `location`, `max_results`,
the search URL template, the navigation plan (feed selector, card selector, end
sentinel, consent buttons) and the field map — i.e. today's `selectors.py`
content, serialised (D4).

**Outcome mapping** (client → server): each `outcome` maps to the *same domain
error the server-side provider raises today* — `no_results` → `NoResultsError`,
`blocked` → the CAPTCHA/blocked error, `error` → a retryable scraper error. This
is why the job state machine, the expansion loop's skip-an-area behaviour and the
`COMPLETED`/`PARTIAL`/`FAILED` mapping all need **no changes**: the new adapter
speaks the vocabulary the runner already understands.

**Leases.** Each task carries a deadline. If the client stops answering (browser
closed, panel closed, machine slept) the lease expires, the server treats it as an
errored area, and the existing rules apply — skip the area and continue in an
expanding search, finish `PARTIAL` otherwise. **No job may hang on a missing client.**

---

## 6. Server-side shape

- `SourceType.GOOGLE_MAPS_CLIENT = "google_maps_client"` — a registered provider,
  so it appears in `/providers` and is selectable exactly like the others.
- `ClientScrapeBrokerPort` (domain) + an in-memory adapter: per-job channels of
  posted batches, plus task creation, lease tracking and completion signalling.
  In-memory is correct for a single-instance deployment; a multi-instance
  deployment would need Redis, and that is called out in `DEPLOYMENT.md` exactly
  as the rate limiter's single-process limit already is.
- `ClientScraper(ScraperPort)` — `scrape(query, job_id=...)` opens a task on the
  broker and yields each posted business until the client completes it or the
  lease expires. `requires_browser = False`: it uses **the user's** browser, not
  the server's Chromium, so it must not consume the scarce browser slot. Per-user
  concurrency is already bounded by `max_concurrent_jobs_per_owner`.
- `_scrape_query_into` passes `job_id` through (D7). Nothing else in the runner
  changes.

## 7. Extension-side shape

New `extension/scraping/`:

| File | Ported from | Note |
|---|---|---|
| `engine.js` | — | Opens/closes the Maps tab, injects the content script, drives the loop. |
| `pagination.js` | `infrastructure/browser/pagination.py` (265 lines) | The algorithm is already Playwright-free — signature/no-progress/cycle/limits port directly. |
| `parser.js` | `providers/google_maps/parser.py` (277 lines) | **Simpler in the extension**: a content script has a real DOM, so `querySelector` replaces selectolax. |
| `worker.js` | — | Pull task → scrape → post batches → complete. |

`selectors.js` is deliberately **absent** — selectors arrive from the server (D4).

Manifest changes: add `"scripting"` and `"tabs"` permissions and
`https://www.google.com/maps/*` to `host_permissions`. Note that
`extension/core/config.js` currently restricts the backend URL to localhost
(`config.js:72`); relaxing that to the hosted https origin is already P5 work.

**Test strategy:** `backend/tests/fixtures/google_maps/` already holds 7 real
saved result pages (results feed, missing fields, layout variation, duplicates, no
results, consent wall, CAPTCHA). The JS parser is tested against those same
fixtures, so both implementations are pinned to identical evidence and can be
compared record-for-record.

---

## 8. Build order

| Module | Delivers | Exit criteria |
|---|---|---|
| **M7.0** | **Chrome Web Store policy spike** (see R1) — read the current program policies, and establish whether a Google-scraping extension is publishable at all. No code. | A written go/no-go. **The rest of the milestone is gated on it.** |
| **M7.1** | Domain + broker: `SourceType`, `ClientScrapeBrokerPort` + in-memory adapter, task/lease model, outcome→error mapping, `ScraperPort` `job_id` widening, `ClientScraper`. | Unit tests; runner drives a fake client end to end; full suite green. |
| **M7.2** | The three endpoints + untrusted-input validation, caps and per-owner limits; auth + subscription gating; config `google_execution`. | Integration tests incl. abuse cases (oversized batch, foreign task, expired lease, cross-tenant pull → 404). |
| **M7.3** | Extension scraping engine: `pagination.js`, `parser.js`, server-supplied selectors. | Node tests against the 7 existing fixtures, matching the Python parser's output. |
| **M7.4** | Extension worker loop, tab lifecycle, manifest permissions, UI (progress, CAPTCHA prompt, cancel). | Node tests for the loop; manual load-unpacked scrape of a real search. |
| **M7.5** | Hardening + docs + live E2E: two real users on two machines, DEPLOYMENT/README/USER-GUIDE. | Two users' searches leave from **their own IPs** (verified), both jobs complete, server IP does no Google traffic. |

### Deviations from this plan, and why

**M7.3 — the parser is tested from the Python side, in real Chromium.** The plan
said Node tests against the fixtures. There is no `package.json` anywhere in this
repo and the extension is deliberately dependency-free, so a Node DOM library
would have meant introducing npm and a `node_modules` tree. Instead
`backend/tests/integration/test_client_parser_parity.py` runs the shipped
`parser.js` inside the Chromium the suite already depends on, against the same
fixtures, comparing record for record with the server's parser. That is stronger
than the original plan: it tests the CSS engine that actually runs in production
rather than an emulator's.

**M7.5 — the per-user-IP half of the E2E is documented, not executed.** Proving
that two users' requests carry two different addresses requires two machines on
two connections, which is not something this environment can do. What *was*
verified live: two tenants each receive their own tasks, cannot read or write each
other's (404 both ways), both jobs complete from browser-delivered data, and — the
mechanical equivalent of "the server fetched nothing" — the server's Chromium never
launches during a client-mode search, confirmed both through `/health` and by there
being no browser process under the backend. The two-machine procedure is written up
in `DEPLOYMENT.md` §4.3 as the operator's own check.

---

## 9. Risks

**R1 — Chrome Web Store policy (HIGH, gates the milestone).** An extension that
scrapes Google from the user's browser may be rejected, and rejection is
discovered *after* the work is done. This is why M7.0 is a spike with no code and
why the whole milestone is gated on it. If the answer is no, the fallback options
are: keep server-side Google with a small user cap; fund proxies later; or
distribute outside the store (which on Windows means enterprise policy
installation — acceptable for a B2B tool, not for self-serve signup).

**R2 — The user's Google session (MEDIUM).** Scraping happens in the user's own
browser, where they are probably signed in to Google, so the activity is
associated with their account and rate limits apply per account. Must be disclosed
in-product before the first client scrape, not buried in a document.

**R3 — Side-panel lifecycle (MEDIUM, accepted).** Closing the panel pauses the
scrape (D6). Mitigated by leases and a clear `PARTIAL` message, not eliminated.

**R4 — Untrusted input (MEDIUM, mitigated).** A new attack surface (D3). Validation,
caps and rate limits are part of M7.2, not a later hardening pass.

**R5 — Two parsers to keep in step (MEDIUM, mitigated).** Server-side Google
remains (D8), so a Python and a JavaScript parser both exist. Shared fixtures
(M7.3) keep them honest; server-supplied selectors (D4) keep the volatile part in
one place.

**R6 — Per-user throughput drops (LOW, inherent).** One user's browser is slower
than a server pool, and only one scrape runs per user at a time. This is the
intended trade: slower per user, but it never stops for everyone at once.

---

## 10. Open questions for the owner

1. **Run M7.0 (the policy spike) before anything else?** Recommended: yes. It is
   cheap and it is the only thing that can invalidate the milestone.
2. **Should M7 come before or after P5 (Web Store publish)?** Recommended: publish
   *after* M7, once. Publishing first and then adding `google.com` host permissions
   triggers a fresh review with a much harder permission story.
3. **Is a visible Maps tab acceptable UX?** It is what makes user-solved CAPTCHAs
   possible (D5), but the user watches a tab scroll during a search.
4. **Keep the extension usable with the server-side path for the owner's own
   machine?** D8 assumes yes.
