# Scraping Framework — Production Validation Plan

**Date:** 2026-07-17 · **Status:** plan (awaiting approval) · **Gate:** must pass
before Step 3b-ii **Module 6 (wiring)** begins.

**Objective:** validate the completed scraping framework (Modules 1–5) — and the
Google Maps provider in particular — against real-world behaviour, *before* it is
wired into the container and the Step-5 job runner. Nothing here changes the
architecture; it only *exercises* the existing public interfaces.

**How it runs:** a self-contained utility, `backend/tools/validate_scraper.py`
(wrapper: `scripts/validate.ps1`), executes the checks locally and prints a
scored report with a go/no-go gate. Two tiers:

- **Offline** (default): deterministic, no network. Drives the real parser,
  collector, provider (via a fake `BrowserPort`), and real Chromium against local
  `file://` pages. Proves correctness, error handling, lifecycle, stealth,
  resource-blocking, memory and throughput.
- **Live** (`--live`, opt-in): drives real Google Maps once, for the checks that
  can only be judged against the live DOM (selector stability, real-world yield,
  wall-clock performance, in-the-wild stealth). Live validation is the operator's
  responsibility and must only be run for authorized testing, gently (one query).

```powershell
.\scripts\validate.ps1                 # all offline checks
.\scripts\validate.ps1 -Live           # offline + one real Google Maps query
.\scripts\validate.ps1 -Only stealth,blocking,lifecycle
.\scripts\validate.ps1 -Live -Query "dentist in Jaipur" -MaxResults 40
```

The utility exits non-zero if any correctness check FAILs, so it can gate CI or a
pre-Module-6 checklist.

---

## 1. Live validation checklist  *(live)*

Run one real search and confirm end-to-end reality:

- [ ] The search URL loads and the results feed (`div[role="feed"]`) appears.
- [ ] A consent wall, if shown, is dismissed automatically (leads still flow).
- [ ] ≥ 1 `RawBusiness` is streamed for a dense query (e.g. "dentist in Jaipur").
- [ ] Sample leads have a plausible `name`, `source_ref`, `category`, `address`.
- [ ] The run ends in a clean stop (end sentinel / no-progress), not a hang.
- [ ] No raw Playwright exception escapes — only domain errors, if any.

**Method:** `--live` runs the real `GoogleMapsScraper` and prints the first few
leads plus counts. **Pass:** leads streamed, clean finish, operator eyeballs the
sample. **Encountering a CAPTCHA is a valid outcome** (see §5), reported as WARN.

## 2. Performance benchmarks  *(offline + live)*

- **Parser throughput (offline):** `parse_snapshot` over a synthetic 200-card
  feed, repeated; report **cards/sec** and **ms/snapshot**.
- **Collector throughput (offline):** stream N synthetic snapshots through
  `ResultCollector`; report **businesses/sec**.
- **Live latency (live):** wall-clock for one real search; **leads/sec** and
  **time-to-first-lead**.

**Thresholds (informational — WARN, not FAIL, since hardware varies):** parser
≥ 2,000 cards/sec; ms/snapshot (200 cards) ≤ 100 ms. Live time-to-first-lead
≤ 15 s on a normal connection.

## 3. Selector stability checks  *(offline + live)*

- **Offline:** every shipped fixture parses to the *expected* field set; a
  drop in the per-field population rate vs the fixture baseline flags drift.
- **Live:** parse live snapshots and compute the **field population rate**
  (`name`, `source_ref`, `category`, `address`, `rating`, `reviews_count`,
  `raw_website`). A low `name`/`source_ref` rate means the primary hooks rotated —
  edit `selectors.py`.

**Pass:** offline fixtures parse exactly; live `name` ≥ 95%, `source_ref` ≥ 90%.
Lower → WARN with the exact field, pointing at `selectors.py`.

## 4. Failure scenarios  *(offline)*

Drive a fake `BrowserPort` that raises engine errors and malformed pages:

- Transient `OperationTimeoutError` / `BrowserError` → surfaced as the same
  retryable domain error (after retries exhausted), **with `{provider, term}`**.
- A loaded feed with no matching cards → `ParseError` (the "stale selectors"
  alarm), with provider context.
- No raw/undeclared exception ever escapes the provider.

**Pass:** every injected failure emerges as the correct domain error type, always
carrying provider context.

## 5. CAPTCHA scenarios  *(offline + live)*

- **Offline:** the `captcha.html` fixture is classified by `detect_block` as
  `"captcha"`; the provider raises `CaptchaDetectedError`. A block page →
  `BlockedByTargetError`.
- **Mid-stream:** `[results, captcha]` yields the results **then** raises
  `CaptchaDetectedError` — partial results preserved (see §11).
- **Live:** if a CAPTCHA is hit, the provider raises `CaptchaDetectedError` and
  the utility reports it as an expected, non-fatal outcome (WARN).

**Pass:** CAPTCHA/block always become the typed error; prior leads are never lost.

## 6. Empty-result scenarios  *(offline)*

- The `no_results.html` fixture → the provider raises **`NoResultsError`**, not a
  `ParseError` and not a silent empty stream.
- An early/partial snapshot with no feed yet → the parser returns `[]` (not an
  error), so a slow first paint is not mistaken for "no results".

**Pass:** empty search is a distinct, first-class outcome with provider context.

## 7. Duplicate detection verification  *(offline)*

- The `duplicates.html` fixture (same business twice by place id, plus a distinct
  one) → the collector yields **2** unique `RawBusiness`.
- Cross-snapshot dedup: the same business across two snapshots collapses to one.

**Pass:** dedup by fingerprint collapses duplicates within and across snapshots.

## 8. Memory usage  *(offline)*

`tracemalloc` peak while parsing a large synthetic feed (500 cards) and streaming
it through the collector.

**Threshold (WARN):** peak ≤ 64 MB for 500 cards. A leak would show as growth
across repeated runs; the utility reports peak and per-run deltas.

## 9. Browser lifecycle verification  *(offline, Chromium)*

- Lazy launch: a fresh `PlaywrightBrowser` reports `idle` — Chromium is **not**
  started until the first fetch.
- After a fetch → `running`; a second fetch reuses the **same** browser.
- `stop()` returns to `idle`; a fresh context is opened and closed per fetch (no
  context leak).

**Pass:** idle → running → idle, one shared browser, one context per fetch.

## 10. Retry verification  *(offline)*

- A transient failure **before any lead is yielded** is retried (idempotent
  initial navigation); the browser is called again.
- Retries are bounded by the policy; exhaustion re-raises the last error.
- A failure **after** a lead has been yielded is **not** retried (re-running
  would double-scrape) — it propagates.

**Pass:** retry only while idempotent, bounded, and observable (a structured
retry warning with `reason`/`attempt`).

## 11. Partial-result verification  *(offline)*

A CAPTCHA/timeout **mid-stream** leaves every lead yielded before it intact:
`[results, captcha]` → the results are collected, then the error is raised. This
is what lets the Step-5 runner finalize the job `PARTIAL`.

**Pass:** no lead found before an interruption is ever discarded.

## 12. Logging verification  *(offline)*

Capture the provider and pagination loggers during representative runs and assert
the **structured** fields are present:

- Provider: scrape start/finish, and a retry warning with `reason`, `attempt`,
  `max_attempts`.
- Pagination: a `Pagination step.` line per step (`strategy`, `step`,
  `signature_changed`, `elapsed_ms`) and a `Pagination stopped.` line with
  `reason`.

**Pass:** every action is observable as a structured record with its fields.

## 13. Resource-blocking effectiveness  *(offline, Chromium)*

A local page requests a (valid) image; with blocking on (default categories
include `image`), the request is aborted and the element's `onerror` fires — the
image never loads. (The category/keyword predicate itself is unit-tested.)

**Pass:** a blocked category's request is demonstrably aborted end-to-end.

## 14. Stealth effectiveness  *(offline, Chromium; + live signal)*

- **Offline:** a local page reads `navigator.webdriver`; with stealth on it is
  `undefined` (the init-script patch applied before page scripts).
- **Live signal:** whether the first real navigation is served content vs an
  immediate bot wall (weak, informational).

**Pass (offline):** `navigator.webdriver === undefined`. Live is informational.

## 15. Success metrics required before Module 6

Module 6 (wiring) may begin only when **all** hold:

| # | Metric | Requirement |
|---|---|---|
| M1 | Offline correctness | **All** checks in §3(offline),§4,§5(offline),§6,§7,§10,§11,§12 **PASS** |
| M2 | Browser-backed offline | §9,§13,§14 **PASS** (or **SKIP** only if Chromium is absent, with a noted follow-up) |
| M3 | Performance | §2 offline within thresholds, or a WARN the operator has reviewed |
| M4 | Memory | §8 within threshold, no growth across repeated runs |
| M5 | Live sign-off | The operator has run `--live` **once** against a dense query and confirmed §1 and §3(live): leads stream, fields populate, clean finish |
| M6 | No regressions | `scripts/test.ps1` (396+ tests) and `scripts/lint.ps1` remain green |

The utility computes M1–M4 automatically and prints a **GATE: READY / NOT READY**
verdict; M5 and M6 are operator confirmations recorded in the sign-off below.

### Sign-off — recorded 2026-07-19

**Regression suite (M6) — all green:**

| Gate | Command | Result |
|---|---|---|
| Lint | `ruff check .` | All checks passed |
| Format | `ruff format . --check` | 109 files already formatted |
| Types | `mypy` (strict) | no issues in 109 source files |
| Tests | `pytest` | **396 passed** |

**Offline gate (M1–M4) — `.\scripts\validate.ps1`:** 13 PASS / 0 FAIL / 0 WARN /
1 SKIP → **offline correctness READY**. Parser ~11.7k cards/s @ 17 ms/snapshot;
collector ~8.6k leads/s; 500-card parse peak 0.6 MB (budget 64 MB).

**Live validation (M5) — `.\scripts\validate.ps1 -Live -MaxResults 20`** across
four business categories, 2026-07-19 (numbers below are the post-fix re-run):

| Query | Leads | Dups removed | Parser fails | Selector fails | Consent | CAPTCHA | Time (s) | Peak mem (MB) | Result |
|---|---:|---:|---:|---:|---|---|---:|---:|---|
| dentist in Jaipur | 20 | 0 | 0 | 0 | none | none | 9.3 | 11.3 | PASS |
| cafe in Mumbai | 20 | 7 | 0 | 0 | none | none | 8.9 | 9.7 | PASS |
| plumber in Delhi | 20 | 0 | 0 | 0 | none | none | 6.4 | 8.6 | PASS |
| gym in Bangalore | 20 | 7 | 0 | 0 | none | none | 7.6 | 11.6 | PASS |

All four: `name` 100%, `source_ref` 100%, 0 unidentifiable, 0 retries, clean stop.
Cross-snapshot dedup confirmed live (cafe/gym each collapsed 7 duplicates).

**✅ Defect found by live validation — FIXED 2026-07-19:**
The initial live run exposed a teardown bug: on the early-cap path (the collector
reaches `max_results` and closes the snapshot source — the normal path for
essentially every job), the `paginate` async generator in
`app/infrastructure/browser/playwright_browser.py` was not promptly finalized. Its
`finally: await context.close()` (line 138) ran later under GC, **after**
`browser.stop()`, raising a raw `TargetClosedError` as an unretrieved task
exception (one per capped scrape). Impact: (1) violated §1 — a raw Playwright
exception escaped at teardown; (2) leaked the browser context until GC on every
capped scrape. Results were never affected (all leads streamed cleanly).
Root cause: `GoogleMapsScraper._guarded_snapshots` wrapped `browser.paginate` with
a bare `async for`; closed early, it never `aclose`d the inner generator.
Fix (`provider.py`): iterate the snapshot source inside a `try/finally` that
`aclose`s it when it is an `AsyncGenerator` — the same prompt-teardown idiom as
`ResultCollector._aclose`. (`contextlib.aclosing` was not used: the domain port
`BrowserPort.paginate` returns the abstract `AsyncIterator`, which does not
statically expose `aclose`, and widening that locked port contract is out of scope
for a validation fix.) Guarded by a new regression test,
`test_capping_early_finalizes_the_snapshot_source`, which fails without the fix.
Re-validated: zero `TargetClosedError` in a full 4-category live re-run.

### Gate checklist

- [x] Offline gate READY (utility output above)
- [x] Live run performed 2026-07-19 — 4 categories, 20 leads each, fields OK
- [x] Teardown defect fixed + re-validated (no raw exceptions; regression test added)
- [x] `test.ps1` (**397**) and `lint.ps1` green
- [ ] Approved to start Module 6 — `<name/date>`
