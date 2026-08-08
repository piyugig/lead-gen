# Maxun Reference Review — Architecture Comparison & Adoption Roadmap

**Date:** 2026-07-16
**Reference:** `getmaxun/maxun` (AGPL-3.0, v0.0.44) — studied in full (maxun-core engine,
browser/session management, job/queue/scheduler/storage, contact-extraction & stack).
**Our project:** Lead Generator — local-first, single-user, Python 3.13 / FastAPI / Playwright /
SQLite, Clean (hexagonal) Architecture, in-process asyncio jobs (no broker).

> **Rule honoured throughout:** do not redesign our architecture, do not turn this into Maxun,
> do not add unnecessary abstractions. Maxun is treated as a **parts bin**, not a template.

---

## 1. Executive summary

Three findings reshape how we should read Maxun:

1. **Maxun has _no_ contact-extraction logic at all.** No email/phone/social/address parsing
   anywhere in the codebase — it cleans HTML to Markdown/text and hands it to an **LLM**. Our
   single most important differentiator (find name / phone / email / website / contact & about
   pages / socials / WhatsApp / address) is **something we must build ourselves.** Maxun helps
   with the _plumbing around it_ (HTML cleaning, multi-page crawl, consent dismissal), not the
   extraction itself.

2. **Maxun validates our "no broker" instinct.** It does **not** use Redis/BullMQ/Celery. It runs
   on `graphile-worker` — a **Postgres-backed** queue — plus a **DB-polled** scheduler. Our
   asyncio-`Semaphore` + SQLite-job-rows + poll design is a legitimate _downscale of the same
   design_, not a compromise.

3. **maxun-core's "robot"/workflow rules engine is the wrong altitude for us — and is partly dead
   code.** Its where/what interpreter exists so non-programmers can record arbitrary sites. We
   build a **fixed, small set of provider adapters**, which is simpler, type-safe and testable.
   We take Maxun's _extraction primitives_ and _reliability patterns_, and leave the no-code
   machinery behind.

**Where we already align with Maxun (reassuring):** in-process/no-broker jobs, `202 + job_id`
+ poll, `domcontentloaded`-first navigation, a fresh browser context per fetch, lazy browser
launch, request/timeout error translation, retry-with-backoff, health checks, and
fingerprint-based dedup are **already in our codebase or plan.** The adoptions below are net-new
_additions_, not rewrites.

---

## 2. What we already have vs. Maxun

| Capability | Maxun | Us (current) | Action |
|---|---|---|---|
| No-broker async jobs | Postgres queue | asyncio + SQLite (planned Step 5) | ✅ aligned |
| `202 + job_id` + poll | yes | yes (locked) | ✅ aligned |
| `domcontentloaded`-first nav | yes | **yes** (`PlaywrightBrowser.fetch`) | ✅ aligned |
| Fresh context per fetch | yes | **yes** | ✅ aligned |
| Lazy browser launch | no (pool) | **yes** | ✅ we're leaner |
| Retry + backoff (per request) | scattered | **yes** (`common/retry.py`) | ✅ aligned |
| Error translation (timeout/browser) | yes | **yes** (`BrowserError`/`OperationTimeoutError`) | ✅ aligned |
| Health checks | HTTP probe | **yes** (config/fs/db/browser/export) | ✅ we're richer |
| Dedup | row-hash per run | **yes** (`Fingerprint`, cross-run) | ✅ we're stronger |
| Scroll-to-load feed | rich | **basic** (`_scroll_feed`) | ⬆ enhance (§4.A) |
| Contact extraction | **none** | none yet | 🔨 build (§4.A, §6) |
| Stealth / anti-bot | strong | **none** | ⬆ adopt (§4.A) |
| Consent/overlay dismissal | yes | none | ⬆ adopt (§4.A) |
| Resource blocking | **disabled** | none | ⬆ add — beat Maxun (§4.A) |
| Live partial persistence | yes | planned | ⬆ adopt (§4.A) |
| Startup orphan / stuck-run recovery | yes | none | ⬆ adopt (§4.A) |

---

## 3. Categorization overview

- **A. Must Adopt** — clear, in-scope improvements that raise reliability or unlock our core value.
- **B. Nice to Have** — real value, but later / optional / provider-dependent.
- **C. Ignore** — Maxun's multi-tenant/cloud/no-code machinery that would violate local-first or
  add unnecessary abstraction.

---

## 4. Findings

### A. MUST ADOPT

Ordered by priority. "Layer" = where it lands in our Clean Architecture.

**A1. Website contact-extraction layer (our core value — Maxun has none).** *(Step 4)*
- **What:** email regex (incl. de-obfuscation of `name [at] domain [dot] com`, `mailto:`),
  phone extraction via the `phonenumbers` library (matches our E.164 `PhoneNumber` VO), social-link
  detection by host (`facebook / linkedin(/company|/in) / instagram / x|twitter / wa.me |
  api.whatsapp.com / t.me`), WhatsApp & `tel:` hrefs, address capture, contact-form detection.
- **Layer:** a new `EnricherPort` (domain) + `modules/scraping/enrichment` (regexes/heuristics,
  pure & unit-tested) + `infrastructure/http` (fetching pages).
- **Effort:** L · **Benefit:** High (this _is_ the product) · **Risk:** Low (pure functions).

**A2. Multi-page website crawl (home → contact → about → footer).** *(Step 4)*
- **What:** Maxun's BFS blueprint (`interpret.ts:1415-1624`): `visited` set + `{url,depth}` queue,
  `normalizeUrl` (strip `#` + trailing `/`), `maxDepth`/`limit` caps, domain/subdomain/path scoping.
  For us: from a lead's website, discover and visit a **small fixed set** of high-value pages
  (home, `/contact`, `/about`, `/impressum|kontakt`, footer links) and mine each for contacts.
- **Layer:** `modules/scraping/enrichment` (a bounded crawler use-case).
- **Effort:** M · **Benefit:** High · **Risk:** Low. **Keep it bounded** (depth 1–2, N pages) — do
  not import Maxun's full generic crawler (sitemaps/robots are §B).

**A3. HTML → clean text, done by a library.** *(Step 4)*
- **What:** Maxun uses Turndown + cheerio + a `tidyHtml` readability-lite pass (strip
  `script/style/svg/iframe`, strip cookie/consent overlays by selector list, pick main content).
  Python equivalent: **`selectolax`** (fast HTML parse) or **BeautifulSoup**, optionally
  **`trafilatura`** for main-content extraction. **Important divergence:** Maxun strips `<footer>` /
  `[role=contentinfo]` — we must **keep footers**, that's where addresses/phones live.
- **Layer:** `modules/scraping/enrichment`.
- **Effort:** S–M · **Benefit:** High (cleaner input → better regex hits) · **Risk:** Low.
- **New deps:** `phonenumbers` (certain), `selectolax`/`beautifulsoup4` (one), `trafilatura` (optional).

**A4. Stealth / anti-detection baseline.** *(Step 3b-ii, browser layer)*
- **What:** (a) `playwright-stealth` (Python) plugin; (b) `navigator.webdriver` patch via
  `add_init_script`; (c) explicit `locale='en-IN'` + `timezone_id='Asia/Kolkata'` on the context
  (Maxun _omits_ timezone — a gap); (d) a curated subset of launch args
  (`--disable-blink-features=AutomationControlled`, `--disable-dev-shm-usage`, `--mute-audio`,
  `--force-color-profile=srgb`). **Do NOT** blindly copy `--no-sandbox` / `--disable-web-security` /
  `--ignore-certificate-errors` (cloud/container concessions that weaken local security).
- **Layer:** `infrastructure/browser/playwright_browser.py` (+ config toggles in `ScrapingSection`).
- **Effort:** S · **Benefit:** High (Google/JustDial fingerprint aggressively) · **Risk:** Med
  (`playwright-stealth` maintenance; keep UA and fingerprint _consistent_ — a mismatched UA is
  itself a detection signal, cf. Maxun's stale Chrome-58 bug).

**A5. Consent / overlay dismissal before extraction.** *(Step 3b-ii)*
- **What:** inject a consent-killer + press `Escape` + click close buttons by a selector/label
  kill-list (Maxun: `idcac-playwright` + `dismissOverlays`, `scrape.ts:50-105`). For fixed
  providers, prefer **hard-coded exact consent selectors** (Google/JustDial) over the generic sweep.
- **Layer:** `infrastructure/browser` (a `fetch` option) or per-provider.
- **Effort:** S · **Benefit:** High (modals block content) · **Risk:** Low.

**A6. Request-level resource blocking (do better than Maxun — it ships without it).** *(Step 3b-ii)*
- **What:** a `page.route()` handler that aborts `image`/`font`/`media` (and optionally stylesheet)
  requests. Well-known 2–5× speedup + lighter load on targets (politeness).
- **Layer:** `infrastructure/browser` (config-toggled).
- **Effort:** S · **Benefit:** High (speed + politeness) · **Risk:** Low (make it a toggle; some
  providers need CSS/images for layout-driven selectors).

**A7. Richer pagination + progress detection + dedup guardrails.** *(Step 3b-ii)*
- **What:** upgrade our `_scroll_feed` with Maxun's reliability core (`interpret.ts:2249-2951`):
  **content-signature** progress detection (url + item-count + first-N text hash), stop after
  `MAX_UNCHANGED` unchanged rounds, hard caps (max iterations / max time), and per-row-hash dedup
  as we scroll. Add `click-next` and `load-more` strategies (JustDial/IndiaMART) with the
  click→`dispatch_event`→fallback ladder and the "prune permanently-failing selectors" finder.
- **Layer:** `infrastructure/browser` (generic scroll/paginate helpers) + provider config.
- **Effort:** M · **Benefit:** High (stops infinite loops & double-counting) · **Risk:** Low.

**A8. Stability-debounce waiting for dynamic lists.** *(Step 3b-ii)*
- **What:** `waitForContentSelector` (`interpret.ts:693-757`): poll a selector's match count until
  it is `>= minCount` **and unchanged for a stability window**. Far more reliable than a fixed sleep
  or single `wait_for_selector` for streamed results (Maps/JustDial). Plus the empty-result retry
  (retry the extract twice with a short delay if 0 rows).
- **Layer:** `infrastructure/browser` helper.
- **Effort:** S · **Benefit:** High · **Risk:** Low.

**A9. Selector fallback ladder + field-map config per provider.** *(Step 3b-ii)*
- **What:** represent each provider's extraction as a **declarative field-map**
  `{field: {selector, attribute, fallback_selector}}`; on miss, degrade `nth-child(k)` downward then
  drop it; recover sibling cards by class-name Jaccard similarity ≥ 0.7 (`scraper.js:1053-1138`).
  This is the heart of "survives DOM changes."
- **Layer:** `modules/scraping/providers/<provider>/selectors.py` (data) + a shared parser.
- **Effort:** M · **Benefit:** High (provider longevity) · **Risk:** Low.

**A10. `extractValue` per-field normalization.** *(Step 3b-ii / Step 4)*
- **What:** the edge-case handling that breaks naïve `.textContent` (`scraper.js:873-952`): `href`
  on a non-anchor climbs to the parent `<a>`; missing `src` → CSS `background-image` URL; relative
  URLs resolved against base; `innerText` → `data-*` fallback.
- **Layer:** page-side JS in the browser gateway (+ a small Python normalizer).
- **Effort:** S · **Benefit:** Med-High · **Risk:** Low.

**A11. Layered timeouts + ordered, individually-timed teardown.** *(Step 3b-ii, hardening)*
- **What:** wrap overall `fetch`, and each teardown step (page/context close), in `asyncio.wait_for`
  with short budgets so one hung page/resource can't stall a batch (Maxun `switchOff`,
  `RemoteBrowser.ts:743-846`). We already translate errors and set per-page timeouts; add the
  **overall** and **teardown** guards.
- **Layer:** `infrastructure/browser`.
- **Effort:** S · **Benefit:** Med-High · **Risk:** Low.

**A12. Job-runner resilience trio (for the Step 5 async runner).** *(Step 5)*
- **What:** (1) `retry_count` capped on the **job row**, distinct from per-request retries; (2)
  **startup orphan recovery** — on boot, sweep jobs stuck `running` (our process died) → re-queue or
  fail; (3) **stuck-run watchdog** on an interval, threshold **safely above** the execution timeout
  so healthy runs are never reaped (`storage.ts:1685-1891`). Essential for a local app that gets
  killed/restarted.
- **Layer:** `modules/` job runner + `JobRepositoryPort` (already exists).
- **Effort:** M · **Benefit:** High (trustworthiness) · **Risk:** Low.

**A13. Live incremental persistence of partial results + `progress` field.** *(Step 5)*
- **What:** write each found lead to SQLite **as it is found** (via a small batched writer:
  flush every N items or T ms, single-flight, force-flush on stop/cancel; persist only the _new
  slice_, not the cumulative array — `Interpreter.ts:137-165`). Update a `progress {current,total}`
  field on the job row. This makes poll-based partial results and crash-safe salvage work — and it
  fits our `202 + poll` model perfectly (no websockets needed).
- **Layer:** job runner + repository. This is also what makes our `PARTIAL` job status meaningful.
- **Effort:** M · **Benefit:** High · **Risk:** Low.

**A14. Idempotent, fail-soft export.** *(Step 5)*
- **What:** on CSV/JSON export, pass through already-exported items and **keep raw data on failure**
  rather than dropping it; run export as a **post-run step decoupled from run success** (a failed
  export must not fail the scrape). Wrap each terminal side-effect (write, notify) in its own
  try/except so bookkeeping always completes.
- **Layer:** `infrastructure/export` + job runner.
- **Effort:** S-M · **Benefit:** Med-High · **Risk:** Low.

---

### B. NICE TO HAVE

| # | Idea | Why later / conditional | Effort | Benefit | Risk |
|---|---|---|---|---|---|
| B1 | **Per-provider persistent sessions** (`storage_state`) | Preserves dismissed consent / fewer CAPTCHAs; **go beyond Maxun** (it throws sessions away). Add once base scraping is stable. | M | Med-High | Med (stale cookies) |
| B2 | **CAPTCHA detection + local manual-solve handoff** | Maxun has _none_ (prevention only). Because we're local + single-user we can surface the browser (headed) for the user to solve, then resume. Real gap to close later. | M-L | High (Maps at volume) | Med |
| B3 | **In-flight XHR/fetch readiness counter** | Elegant for SPA-heavy pages (Maps); more complex than most providers need. Adopt only if `networkidle` proves flaky. | M | Med | Low |
| B4 | **Per-target-domain politeness (token bucket)** | Rate-limit hits to the same host. Maxun has none at run level — a genuine gap for polite lead-gen at scale. | M | Med | Low |
| B5 | **Optional local LLM (Ollama) field-extraction fallback** | Maxun's actual extraction path. For us, a _fallback_ when regex/heuristics fail — kept local-first, never the primary path. | M | Med | Med (adds a heavy optional dep) |
| B6 | **robots.txt + crawl-delay honoring** (toggle) | Politeness for the website-enrichment crawler. `interpret.ts:1156-1276`. | S-M | Med | Low |
| B7 | **Sitemap.xml discovery** | Fast way to find a site's contact page without deep crawl. | S | Med | Low |
| B8 | **DB-polled scheduler** (`next_run_at` + poll + compute-next-on-fire + claim-lease) | Only when we want recurring searches. Restart-safe, no daemon; use `croniter`. `schedule-worker.ts`. | M | Med | Low |
| B9 | **Webhook module** (per-target config + `allSettled` + exp-backoff + honor 429) | Near-verbatim portable to `httpx`+asyncio, but only if/when we add outbound notifications. | S-M | Med | Low |
| B10 | **Meta/OG harvest** during enrichment (title, description, og:*, favicon) | Cheap extra structured signal about the business. | S | Low-Med | Low |
| B11 | **Redirect unwrapping** (SafeLinks / Google `/url?q=` / `redirect_uri`) | Social/contact links are often tracking-wrapped. `markdown.ts:209-229`. | S | Low-Med | Low |
| B12 | **Table-aware / shadow-DOM / iframe extraction** | Provider-dependent (some IndiaMART tables; Maps web components). Playwright locators already pierce open shadow DOM, so reach for this only when a target demands it. | M | Low-Med | Low |
| B13 | **Idempotent page-script injection** (probe `typeof fn === 'function'`, inject if missing) | Useful once we inject shared extraction JS helpers. `interpret.ts:3183-3214`. | S | Low | Low |
| B14 | **Bounded concurrency for multi-page fan-out** | Visiting several website pages per lead in parallel — use `asyncio.Semaphore` + `gather`, **not** Maxun's hand-rolled LIFO queue class. | S | Med | Low |

---

### C. IGNORE (Maxun platform / cloud / no-code machinery)

Adopting any of these would violate local-first or add unnecessary abstraction.

| Area | Maxun | Why we ignore it |
|---|---|---|
| **Separate browser microservice** (WS browser server over CDP, own Docker) | `browser/server.ts` | Multi-tenant Chromium fleet. We run Playwright **in-process**. |
| **Browser pool** (2-phase reservation, "1 user–2 browser", atomic locks, stale-GC) | `BrowserPool.ts` | Manages multi-tenant contention. We're single-user; a lazy shared browser + a small semaphore suffices. |
| **Socket.IO live-view** (rrweb DOM streaming, reconnect, dummy socket) | `RemoteBrowser.ts` | Exists to stream an editable browser to a web UI. Our poll model needs none of it. |
| **No-code recorder / workflow engine** (Where/What rules, `applicable()`, operator algebra, Joi workflow schema, rrweb recording) | `interpret.ts`, `preprocessor.ts` | The heart of a generic no-code platform — and partly **dead code**. We build fixed, typed provider adapters. |
| **Heuristic `scrape()` grid-sampling** (unlabeled `record_000N` columns) | `scraper.js:41-182` | Useless when we have fixed, named target fields. |
| **PostgreSQL + Sequelize** | server/db | We use **SQLite + Alembic** (local-first, locked). |
| **`graphile-worker` / Redis / LISTEN-NOTIFY / PG pool sizing** | task-runner | Broker machinery. We use asyncio + SQLite job rows + a waker. |
| **MinIO / S3 object storage** | `mino.ts` | We store files on the **local filesystem** (keep the _idempotency & fail-soft lessons_). |
| **Multi-tenant auth** (JWT, bcrypt, express-session, `connect-pg-simple`, CSRF) | routes/middlewares | Single-user local app; loopback-only bind. None needed. |
| **OAuth integrations** (Google Sheets, Airtable via OAuth) | integrations/ | We export local **CSV/XLSX**. |
| **MCP server, SDK, CLI, Swagger, PostHog telemetry** | server/src | Platform surface area irrelevant to a local tool. |
| **PDF/OCR stack** (tesseract/paddle/mupdf/sharp/canvas) | utils/document | Only if we ever mine PDFs — heavy; keep out unless a real need appears (then §B, optional). |
| **`fingerprint-generator/injector`** (exact libs) | `RemoteBrowser.ts` | JS-only Apify libs. We adopt the _principle_ (coherent fingerprint) via `playwright-stealth`, not these packages. |
| **Free-form string job statuses** | `Run.ts` | Anti-pattern (scattered `if status==='x'`). We already use typed `JobStatus`/`LeadStatus` enums. |

---

## 5. Provider architecture (multi-provider, minimal code to add one)

Our existing `ScraperPort` + `ScraperRegistry` already give us the plug-in seam. Maxun's lesson,
re-cast for a fixed-provider product, is: **push everything provider-specific into _data_ and small
adapters, keep the engine shared.** Target shape so adding IndiaMART/Yellow Pages is minimal:

```
domain/ports/
  scraper.py         ScraperPort         (have)
  browser.py         BrowserPort         (have)
  enricher.py        EnricherPort        (NEW, Step 4)

infrastructure/browser/     shared engine: fetch, stealth, consent-dismiss,
                            resource-block, scroll/paginate, stability-wait, extractValue JS
modules/scraping/
  registry.py                 (have)
  lead_builder.py             (have)
  paginate.py    (NEW)        generic scroll/click-next/load-more + dedup guardrails (A7)
  providers/
    google_maps/
      selectors.py            field-map + fallbacks (data)      (A9)
      provider.py             GoogleMapsScraper(ScraperPort)     (Step 3b-ii)
    justdial/  indiamart/  yellowpages/ ...  ← each = selectors.py (data) + a thin provider.py
  enrichment/                 website contact mining (A1–A3, A2)
```

**Adding a provider ≈** one `selectors.py` (data) + a thin `provider.py` (search-URL builder +
which pagination strategy) + one registry line. The engine (browser, pagination, waiting,
normalization, enrichment) is shared. This honours "think beyond Google Maps" without new
abstractions — it's the ports we already have, plus a shared pagination/parse helper.

---

## 6. Website enrichment design (your emphasis — item 7)

Because Maxun offers **zero** contact extraction, this is net-new and is our core value. Recommended
shape (all in `modules/scraping/enrichment`, pure & unit-testable; fetching via `infrastructure/http`
or the browser for JS-heavy sites):

1. **Discover pages:** from the lead's `website`, collect same-domain links; prioritise
   `home, /contact*, /about*, /impressum, /kontakt`, and footer/header links (bounded: depth ≤ 2,
   ≤ ~6 pages). (A2)
2. **Fetch + clean:** fetch each page (httpx for static, browser for JS-rendered), clean HTML but
   **keep footer/header** (that's where contacts live). (A3)
3. **Extract per page:** emails (+ de-obfuscation), phones (`phonenumbers` → E.164 → our
   `PhoneNumber` VO), `tel:`/`mailto:`/`wa.me` hrefs, social profiles by host, address, contact-form
   presence. (A1)
4. **Aggregate & dedupe** across pages into the lead; set `LeadStatus.ENRICHED` (or
   `ENRICHMENT_FAILED` if unreachable). Emails flow into our existing `lead_emails` one-to-many +
   flat `leads.email` mirror.

Priority data (name, phone, email, website, contact/about pages, socials, address, categories) maps
cleanly onto our `Lead` entity — mostly already fields; **socials / contact-page / about-page URLs
are the fields we'd add.**

---

## 7. Implementation roadmap

Sequenced onto our existing plan. Nothing here changes our locked architecture.

### Adopt immediately (fold into the steps we're already on)

| When | Item(s) | Effort | Benefit | Risk |
|---|---|---|---|---|
| **Step 3b-ii** (Google Maps provider — next) | A4 stealth, A5 consent-dismiss, A6 resource-block, A7 pagination+dedup, A8 stability-wait, A9 selector-fallback+field-map, A10 extractValue, A11 timeouts/teardown | A4/A5/A6/A8/A10/A11 = S; A7/A9 = M | High | Low-Med (A4) |
| **Step 4** (Enrichment) | A1 contact regex/`phonenumbers`, A2 bounded site crawl, A3 HTML-clean lib | A1/A2 = L/M; A3 = S-M | **Highest** (core value) | Low |
| **Step 5** (Async API + runner) | A12 resilience trio, A13 live partial persistence + `progress`, A14 fail-soft export | A12/A13 = M; A14 = S-M | High | Low |

### Wait (deliberately later)

- **After base scraping is solid:** B1 persistent sessions, B2 CAPTCHA detection + manual handoff,
  B4 per-domain politeness, B3 XHR readiness counter (only if `networkidle` flaky).
- **When we add recurring/outbound features:** B8 scheduler, B9 webhooks.
- **Opportunistic / provider-triggered:** B6 robots.txt, B7 sitemap, B10 meta harvest, B11 redirect
  unwrap, B12 table/shadow/iframe, B13 idempotent injection, B14 bounded fan-out.
- **Only on real need:** B5 local-LLM fallback, PDF/OCR.

### Never copy

Everything in §C — the microservice/pool/socket/recorder/workflow-engine, Postgres/Redis/MinIO,
multi-tenant auth, OAuth integrations, MCP/SDK/CLI/telemetry, heuristic grid-scrape, free-form
statuses, and the exact JS-only fingerprint libraries.

### New dependencies implied (all lightweight, local-first)

- **Certain:** `phonenumbers` (phone → E.164; complements our VO).
- **One of:** `selectolax` (fast) **or** `beautifulsoup4` for HTML cleaning; optionally `trafilatura`
  for main-content extraction.
- **Likely:** `playwright-stealth` (A4) — accept the maintenance risk; keep UA/fingerprint coherent.
- **Later/optional:** `croniter` (B8 scheduler), `ollama`/LLM client (B5).

### Top risks & mitigations

| Risk | Mitigation |
|---|---|
| Live selectors for Maps/JustDial can't be verified offline | Ship provider selectors as **data with fallbacks** (A9); pure-parser unit tests on **fixture HTML**; treat live-DOM validation as an operational task; `PARSE_ERROR` spikes point at `selectors.py`. |
| `playwright-stealth` maintenance / detection arms race | Make stealth **config-toggleable**; keep UA and fingerprint **consistent**; prefer one current coherent UA over rotation. |
| Scraping legality / ToS / politeness | Local-first + single-user + bounded concurrency + resource-block + (later) per-domain politeness & robots honoring; document intended-use. |
| Enrichment over-crawling a business site | Hard caps (depth ≤ 2, ≤ N pages, per-host budget); fail-soft (a lead survives with no email). |
| New deps creeping toward "Maxun" | Every dep above is a small library, not a service; no Postgres/Redis/MinIO/queue. Re-check each against local-first before adding. |

---

## 8. One-paragraph bottom line

Maxun is an excellent **reliability & browser-automation parts bin** and a poor **template**. Take
its hardening (layered timeouts, ordered teardown, `domcontentloaded`-first, stability-wait,
pagination-with-guardrails, orphan/stuck recovery, live partial persistence), its **evasion baseline**
(stealth + `webdriver` patch + coherent `en-IN`/`Asia/Kolkata` fingerprint + consent dismissal), and
its **HTML-cleaning + bounded-crawl** blueprints — and **build the contact-extraction layer it
entirely lacks**, which is precisely our product. Leave behind the microservice, the pool, the
sockets, the no-code workflow engine, and the Postgres/Redis/MinIO/OAuth/multi-tenant platform tier.
None of this changes our Clean Architecture; it fills in Steps 3b-ii, 4 and 5 with battle-tested
patterns.
