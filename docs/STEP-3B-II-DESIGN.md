# Step 3b-ii — Google Maps Provider: Implementation Design

**Date:** 2026-07-16 · **Status:** design only, no code · **Scope:** the first `ScraperPort`
implementation (Google Maps), the shared scraping engine it rides on, and the seams that let
IndiaMART / JustDial / Yellow Pages / directories plug in with minimal new code.

> Honours the constraints: no architecture redesign, work within Clean/hexagonal layers, no
> unnecessary abstractions. Everything below is **additive** and follows existing patterns
> (`ScraperPort`, `BrowserPort`, `ScraperRegistry`, `RetryPolicy`, `ScrapingSection`).

---

## 0. Guiding split (the one decision everything follows)

Three layers, each with a single reason to change:

- **Engine (`infrastructure/browser`, Playwright-only):** *how to drive a browser* — navigation,
  stealth, consent, resource-blocking, scrolling/clicking, loading/stability detection, timeouts,
  block/CAPTCHA detection. Knows nothing about Google Maps, leads, or selectors' *meaning*.
- **Shared scraping application (`modules/scraping`, no Playwright):** *how to turn snapshots into
  deduplicated records* — the result collector, the generic HTML→dict extractor, value
  normalization. Provider-agnostic; reused by every provider.
- **Provider (`modules/scraping/providers/<name>`, no Playwright):** *what is specific to one
  source* — the URL template, the selectors (data), the parse quirks, which pagination strategy,
  and provider-specific error translation.

The contract between engine and provider is two domain value objects — **`NavigationPlan`** (data
describing how to navigate) flowing *in*, and a stream of **`PageSnapshot`** (rendered HTML) flowing
*out*. Selectors' *meaning* lives only in the provider's parser; the engine treats the few
structural selectors it needs (feed, next-button, consent) as opaque strings.

```
SearchQuery ─▶ GoogleMapsProvider.scrape()
                 │ builds URL + NavigationPlan (from selectors.py)
                 ▼
              BrowserPort.paginate(url, plan) ──▶ AsyncIterator[PageSnapshot]   (engine)
                 │                                    (stealth, consent, block, scroll, stability,
                 │                                     captcha-detect, timeouts)
                 ▼
              ResultCollector(parse_fn).collect(snapshots, limit) ─▶ AsyncIterator[RawBusiness]
                 │  (parse each snapshot via provider parser → dedupe by fingerprint → cap)
                 ▼
              yield RawBusiness …   (streamed; partial results survive a mid-scroll CAPTCHA)
```

---

## 1. `GoogleMapsProvider` (`providers/google_maps/provider.py`)

**Responsibility:** orchestrate a Google Maps search into a stream of `RawBusiness`. Owns the
search-URL template, the `NavigationPlan` it hands the engine, the decision of *which* pagination
strategy applies, and translation of engine/DOM signals into our `ScraperError` taxonomy. It is the
only place that "knows it is Google Maps".

**Inputs:** a `SearchQuery` (category, location, `max_results`, providers). Collaborators injected at
construction: a `BrowserPort`, the provider `Selectors` (its own data module), a `RetryPolicy`, and
the relevant `ScrapingSection` config values (default_country_code is *not* used here — that's the
lead-builder's concern later).

**Outputs:** `AsyncIterator[RawBusiness]` — streamed, newest-parsed-first per snapshot, deduplicated
by the collector, capped at `max_results`.

**Public interface (implements `ScraperPort`):**
- `source -> SourceType` → `SourceType.GOOGLE_MAPS`.
- `scrape(query: SearchQuery) -> AsyncIterator[RawBusiness]` (async generator).

**Internal flow (this answers goal-4's sub-points):**
1. **URL build:** render the search URL from `Selectors.SEARCH_URL_TEMPLATE` using
   `query.term` (URL-encoded). No hardcoded host in the flow — the template is data.
2. **Plan build:** construct a `NavigationPlan` from the provider's selectors — wait-for selector
   (the results feed), pagination strategy (`SCROLL_FEED` for Maps), feed/end-sentinel/consent
   selectors, resource-block toggle. All values come from `selectors.py` + config; the provider adds
   no logic here, only assembly.
3. **Initial load with retry (retry point #1):** the *first* navigation is wrapped in
   `retry_async(..., policy)` — a flaky first load is transient and idempotent, so it is safe to
   retry. Retry stops here; once streaming begins we never re-run pagination.
4. **Stream:** `browser.paginate(url, plan)` yields snapshots; a `ResultCollector` bound to
   `self._parse_snapshot` consumes them, dedupes, caps, and yields `RawBusiness`. The provider
   `yield`s each upward as it arrives.
5. **Detail (optional, config-toggled `fetch_details`, default off for 3b-ii):** for a card missing
   phone/website that exposes a place URL, the provider *may* `browser.fetch(place_url)` (retry
   point #2, idempotent) and merge detail fields. **Primary path is list extraction; phone/email
   gaps are the job of Step 4 enrichment.** Kept optional and bounded to avoid N+1 heavy loads.
6. **Error translation (goal-11):** wrap the stream so engine errors become provider-context
   `ScraperError`s:
   - `CaptchaDetectedError` / `BlockedByTargetError` from the engine → re-raised as-is (already the
     right codes) with `details={"provider":"google_maps","term":query.term}`. Because leads were
     already yielded, the Step-5 runner finalizes the job `PARTIAL`.
   - Zero results after a clean run (feed present, no cards, no "no results" wall) → `NoResultsError`.
   - `OperationTimeoutError` / `BrowserError` after retries exhausted → propagate (retryable) so the
     runner can mark `FAILED` or retry at the job level.
   - A parse failure on an individual card is **not** fatal (logged, card skipped); only a
     structural parse failure (feed/selectors gone) raises `ParseError` — the signal that
     `selectors.py` needs updating.

**Depends on:** `BrowserPort`, `SearchQuery`/`RawBusiness`/`SourceType` (domain), `NavigationPlan`
(domain), `ResultCollector` (modules/scraping), its own `selectors`/`parser`, `RetryPolicy`
(common), `core.exceptions`, `get_logger`.

**MUST NOT contain:** any Playwright import; HTML-parsing mechanics (delegated to the shared
extractor + its own `parser`); dedup/limit logic (the collector's job); the fingerprint strategy
(dedup module); `Lead` construction (that's `lead_builder`, downstream). The provider assembles and
translates — it does not parse or drive the browser directly.

---

## 2. `selectors.py` (`providers/google_maps/selectors.py`)

**Responsibility:** be the single, declarative, *data-only* source of truth for every Google-Maps
DOM detail. This is the file a maintainer edits when Google changes its markup — and editing it
touches **nothing else** (no engine, no parser logic, no tests beyond fixtures).

**Selector strategy — a field-map with a priority ladder.** Each target field is a `FieldSpec`
(defined in the shared `extraction/field_map.py`) carrying an **ordered list of candidate
selectors** plus how to read the value:

- `field`: our `RawBusiness` attribute name (e.g. `name`, `raw_phone`, `raw_website`, `category`,
  `address`, `rating`, `reviews_count`, `source_ref`).
- `selectors`: **ordered list, primary first, fallbacks after** — tried in order until one yields a
  value ("selector priority" = list order).
- `attribute`: what to read — `text`, or an attribute name (`href`, `aria-label`, `data-*`).
- `transform` (optional key, not a lambda in data): a named normalization to apply
  (e.g. `"digits"`, `"absolute_url"`, `"rating_number"`), resolved by `normalize.py`. Keeping it a
  *name*, not a function, keeps this module pure data and serialisable.

Plus a small set of **structural selectors** the engine needs (passed via `NavigationPlan`, opaque to
it): `RESULTS_FEED` (the scroll container / list root), `RESULT_CARD` (the repeating item selector
the extractor iterates), `END_SENTINEL` ("you've reached the end of the list"), `CONSENT_BUTTONS`
(ordered list of Google consent/cookie accept-or-reject selectors), and the `SEARCH_URL_TEMPLATE`.

**Primary vs fallback:** primary = the current stable selector (prefer stable hooks: `role`,
`aria-label`, `data-*`, `jsaction` fragments over volatile hashed class names). Fallbacks =
progressively looser alternates (a parent structure, an `aria-label` regex, a text-adjacent
selector). The extractor also applies **`nth-child` degradation** and **class-similarity sibling
recovery** generically (from `html_extractor.py`), so `selectors.py` doesn't encode those — it just
lists candidates.

**How selector updates work without touching the engine:** the engine only ever receives the handful
of structural selectors inside a `NavigationPlan` (feed, card, end-sentinel, consent) and treats them
as opaque strings — it never interprets a field selector. The **parser** consumes the field-map
generically. Therefore a Google markup change is a **data edit in one file**; the engine, the
extractor, the collector, and the parser logic are unchanged. A parser or fixture test flags which
field regressed (via `PARSE_ERROR` / low-yield alarms), pointing the maintainer straight here.

**Inputs / Outputs:** none — it is a module of constants/data structures.
**Public interface:** a `Selectors` grouping (field-map + structural selectors + URL template),
imported by `provider.py` and `parser.py`.
**Depends on:** only `FieldSpec`/`FieldMap` types from `extraction/field_map.py`.
**MUST NOT contain:** any parsing/normalization *logic*, any Playwright, any control flow, any
`RawBusiness` construction. Pure data.

---

## 3. `parser.py` (`providers/google_maps/parser.py`)

**Responsibility:** turn one rendered snapshot's HTML into a list of `RawBusiness`, using the shared
generic extractor + the provider's field-map, and applying the handful of **Maps-specific quirks**
that a generic extractor can't know.

**Parsing strategy (two tiers):**
- **Tier 1 — generic:** call `html_extractor.extract_records(html, card_selector, field_map)` →
  `list[dict[str, str | None]]` (one dict per result card, each field resolved through its selector
  priority ladder + normalization). All the robustness (fallback ladder, `nth-child` degradation,
  sibling recovery, `href`-climb, relative-URL absolutization, whitespace collapse) lives in the
  shared extractor/normalizer, not here.
- **Tier 2 — provider quirks:** map each dict → `RawBusiness`, applying Maps specifics: derive
  `source_ref` (the stable place id) from the card's place URL; split the combined
  "category · address" line Maps sometimes uses; coerce `rating`/`reviews_count` from the "4.5
  (128)" pattern; set `source = GOOGLE_MAPS`; pass unknown extras into `RawBusiness.extra`.

**Normalization:** delegated to `normalize.py` for value-level cleaning (trim, collapse whitespace,
absolutize URLs, extract digits, strip tracking params). Parser-level normalization is only the
*structural* reshaping above (splitting composite fields, id extraction). **Phone/website are left as
raw strings** (`raw_phone`, `raw_website`) — turning them into value objects is `lead_builder`'s job
downstream, and doing it here would duplicate that and lose the raw audit value.

**Missing-field handling:** every field is optional at this layer. A card missing a selector match
yields `None` for that field; the card is still emitted (a name+address lead with no phone is still a
lead — enrichment fills gaps). The parser does **not** validate business rules.

**Validation:** minimal and structural only — a card with no usable name is dropped (logged at
debug) because it cannot become a `Lead`. If the *card selector itself* matches nothing on a snapshot
that clearly loaded (feed present, not a captcha), the parser signals `ParseError` to the provider —
the "selectors are stale" alarm. Field-level validity (E.164 phone, valid email) is deliberately
deferred to the value objects / `lead_builder`.

**Inputs:** `html: str`, plus its `Selectors`. **Outputs:** `list[RawBusiness]` (+ may raise
`ParseError` on structural failure).
**Public interface:** `parse_snapshot(html: str) -> list[RawBusiness]` (bound with the provider's
selectors; this is the callable handed to `ResultCollector`).
**Depends on:** `html_extractor`, `normalize`, `Selectors`, `RawBusiness`/`SourceType` (domain).
**MUST NOT contain:** Playwright; dedup/limit (collector); fingerprinting (dedup module); `Lead`
construction; value-object validation; any network/browser I/O. Pure `str -> list[RawBusiness]`, so
it is unit-tested against saved fixture HTML with **no browser**.

---

## 4. `provider.py` browser flow — precise mechanics

(The flow lives in `GoogleMapsProvider.scrape`; the *mechanics* it triggers live in the engine.
This section maps each goal-4 sub-point to its owner.)

| Concern | Owner | Behaviour |
|---|---|---|
| **Browser flow** | provider orchestrates, engine executes | build URL+plan → `paginate` → collect → stream |
| **Scrolling** | **engine** (`pagination.py`) | scroll `RESULTS_FEED` to bottom in steps; provider only names the selector + strategy in the plan |
| **Pagination** | **engine** | strategy = `SCROLL_FEED`; engine also supports `CLICK_NEXT`/`CLICK_LOAD_MORE` for future providers — chosen by the plan |
| **Loading detection** | **engine** | after each scroll: wait for feed item-count to grow or stabilise; detect `END_SENTINEL`; detect height-stable |
| **Stability waiting** | **engine** (`waiting`) | poll card count until `>= 1` and **unchanged for a stability window**, before snapshotting |
| **Consent handling** | **engine**, provider supplies selectors | on first navigation: inject consent-dismiss + press Escape + click `CONSENT_BUTTONS` in order; if a consent wall persists and blocks the feed → `BlockedByTargetError` |
| **Retry points** | provider | #1 initial navigation (idempotent) via `retry_async`; #2 optional detail fetch. **No** retry mid-pagination (already-yielded items make it non-idempotent) |
| **Error translation** | provider | engine raises typed `AppError`s; provider re-raises with provider context / maps empty→`NoResultsError` (see §1.6) |
| **CAPTCHA / block** | **engine** detects, provider contextualises | engine raises `CaptchaDetectedError`/`BlockedByTargetError` after yielding prior snapshots → `PARTIAL` |

---

## 5. Shared browser engine — responsibilities & boundary

**Lives in `infrastructure/browser/`. Extends the existing `PlaywrightBrowser`; new mechanics split
into focused helper modules so `playwright_browser.py` stays readable.**

**Belongs INSIDE the engine (provider-agnostic, Playwright-only):**
- Context/page creation with **stealth** applied (§9), **resource blocking** (§8), locale/timezone/UA.
- Navigation with `domcontentloaded`-first + capped `networkidle` fallback; **layered timeouts**
  (`asyncio.wait_for` around overall navigation, extraction wait, and each teardown step).
- **Consent/overlay dismissal** mechanics (§4) — executes selectors from the plan, owns the "how".
- **Scrolling / clicking** drivers and **stability/loading detection** (§6, §7).
- **Content-signature progress detection** (url + card-count + first-N text hash) to decide *stop
  scrolling* — computed page-side, needs **no** domain knowledge.
- **Block/CAPTCHA detection** (generic signatures + plan-supplied ones) → raise typed errors.
- Yielding `PageSnapshot`s; page lifecycle & ordered timed teardown; health snapshot (already built).

**Must REMAIN provider-specific (never in the engine):**
- The search URL and its template.
- The *meaning* of any selector; the field-map; parsing; normalization of business fields.
- Which pagination strategy applies; how many results; provider error semantics ("this page = no
  results").
- Anything importing `RawBusiness`/`Lead` semantics beyond the opaque snapshot.

**New/extended public interface on `BrowserPort` (domain):**
- `fetch(url, *, wait_for_selector=None, scroll_selector=None, max_scrolls=0) -> str` — **existing**,
  kept for single/detail pages and simple providers.
- `paginate(url, plan: NavigationPlan) -> AsyncIterator[PageSnapshot]` — **new**. One live page,
  driven per the plan, yielding a snapshot after each pagination step; raises the typed
  block/timeout errors. This is the only new method on the port.

**Depends on:** `playwright`, `NavigationPlan`/`PageSnapshot` (domain), `core.exceptions`,
`core.config` (`ScrapingSection`), `get_logger`, `playwright-stealth` (new dep).
**MUST NOT contain:** any provider selector meaning, URL building, parsing, dedup, or `RawBusiness`
construction. The engine's output is *rendered HTML*, nothing more.

---

## 6. Shared pagination strategy (`infrastructure/browser/pagination.py`)

**Responsibility:** implement, once, the three strategies every provider will need, driven by
`NavigationPlan.strategy`:
- `SCROLL_FEED` — scroll a container to the bottom in steps (Google Maps).
- `CLICK_NEXT` — numbered/next-button paging (Yellow Pages, directories).
- `CLICK_LOAD_MORE` — a "load more" button, with **hybrid fallback to scroll** if the button vanishes
  but content keeps growing (JustDial/IndiaMART).

**Stop conditions (guardrails, adopted from the review):** stop when the **content signature is
unchanged `N` times**, OR `END_SENTINEL` appears, OR `max_steps`/`max_time` caps hit, OR the consumer
closes the generator (limit reached). The click strategies use a **content-signature +
visited-signature set** to detect cycling and a **prune-permanently-failing-selectors** button finder.

**Inputs:** a live Playwright page (internal), the `NavigationPlan`. **Outputs:** yields
`PageSnapshot` after each step. **Public interface:** internal to the engine, invoked by
`paginate`. **Depends on:** the waiting helper, `NavigationPlan`, `PageSnapshot`, config caps.
**MUST NOT:** parse content, dedupe records, or know what a "lead" is — item-level dedup/limit is the
`ResultCollector`'s job; this module only decides *keep going or stop* from DOM-level signals.

---

## 7. Shared waiting strategy (`infrastructure/browser/waiting.py`)

**Responsibility:** the reliability primitives for "the content I need is really there":
- **Wait-for-known-target-selector fast path** (wait for the plan's `wait_for_selector`, short
  budget) before reading.
- **Stability-debounce poll:** poll the card-count until it is `>= min_count` and **unchanged for a
  stability window** — beats a fixed sleep for streamed lists.
- **Capped `networkidle` race** (swallow timeout) for pages with perpetual sockets/ads.
- **Empty-result retry:** re-read twice with a short delay if a snapshot parses to zero cards on a
  page that otherwise looks loaded (guards a too-early read).
- Optional **in-flight XHR/fetch counter** (nice-to-have; behind a flag) for SPA-heavy pages.

**Inputs:** page + selector + numeric budgets (from config). **Outputs:** resolves when ready, or
raises `OperationTimeoutError`. **Public interface:** internal engine helpers used by `paginate`/
`fetch`. **Depends on:** config timeouts, `core.exceptions`. **MUST NOT:** parse or interpret content.

---

## 8. Shared resource-blocking strategy (`infrastructure/browser/resource_blocking.py`)

**Responsibility:** a `page.route()` handler that aborts non-essential request types
(`image`, `font`, `media`, optionally `stylesheet`) for a 2–5× speed-up and lighter load on targets
(politeness). **Config-toggled** (`ScrapingSection.block_resources`, default on) and **plan-
overridable** per provider (a layout-selector-dependent provider can keep CSS).
**Inputs:** page + toggle. **Outputs:** installs the route filter. **Public interface:** one
`install(page, *, block_css: bool)` used at context/page setup. **Depends on:** config. **MUST NOT:**
decide *which provider* — it only knows request types; the provider/plan supplies the toggle.
(We do better than Maxun here, which ships with blocking disabled.)

---

## 9. Shared stealth strategy (`infrastructure/browser/stealth.py`)

**Responsibility:** a coherent, config-toggled anti-detection baseline applied once at context
creation:
- `playwright-stealth` (new dep) JS patches.
- Manual `navigator.webdriver` removal via `add_init_script` (belt-and-suspenders).
- Explicit `locale` (`en-IN`) + `timezone_id` (`Asia/Kolkata`) + a **single current, coherent**
  `user_agent` matching the fingerprint (no rotation — a UA/fingerprint mismatch is itself a signal).
- A **curated** launch-args subset (`--disable-blink-features=AutomationControlled`,
  `--disable-dev-shm-usage`, `--mute-audio`, `--force-color-profile=srgb`). Explicitly **excludes**
  `--no-sandbox` / `--disable-web-security` / `--ignore-certificate-errors` (local security posture).

**Inputs:** context factory + `ScrapingSection`. **Outputs:** a stealthed context. **Public
interface:** `apply(context/browser, config)` at engine setup. **Depends on:** `playwright-stealth`,
config. **MUST NOT:** be provider-aware; stealth is uniform. Toggle: `ScrapingSection.stealth_enabled`.

---

## 10. Shared retry / backoff policy

**Reuse the existing `common/retry.py` (`RetryPolicy` + `retry_async`) — no new mechanism.** The
`RetryPolicy` is built from config (`ScrapingSection`: base delay, max delay, attempts, jitter) and
passed to providers by the container.

**Retry points (where it wraps, and where it deliberately does not):**
- **Wraps:** the *initial* page navigation (`fetch`/first `paginate` load) and *detail* fetches —
  both idempotent; transient `OperationTimeoutError`/`BrowserError` are retryable and worth retrying.
- **Does NOT wrap:** an in-progress `paginate` stream. Once results are streaming, a failure is not
  idempotent (re-running would double-scrape and re-yield); instead it becomes a `PARTIAL`/`FAILED`
  outcome. This is the boundary between *request-level* retry (here) and *job-level* retry (Step 5,
  A12).
- **Never retried:** `CaptchaDetectedError`, `BlockedByTargetError`, `ParseError`, `NoResultsError`
  (all `retryable=False`) — retrying hurts.

**MUST NOT:** invent a second retry system, or retry non-idempotent pagination.

---

## 11. Error taxonomy

All already exist in `core/exceptions.py`; this fixes *who raises what*:

| Error | Raised by | Meaning | retryable | Job outcome (Step 5) |
|---|---|---|---|---|
| `OperationTimeoutError` | engine | nav/selector wait exceeded budget | yes | retry → else FAILED |
| `BrowserError` | engine | launch/navigation/context failure | yes | retry → else FAILED |
| `CaptchaDetectedError` | engine (detect), provider (context) | bot/consent interstitial | no | **PARTIAL** (keep yielded) |
| `BlockedByTargetError` | engine/provider | 403 / IP wall / consent wall persists | no | **PARTIAL** or FAILED |
| `RateLimitError` | engine/provider | throttled (429 / soft-block signature) | yes | back off → retry at job level |
| `ParseError` | provider parser | feed present but card selectors stale | no | FAILED + **alarm → edit selectors.py** |
| `NoResultsError` | provider | clean run, genuinely zero matches | no | COMPLETED-empty (distinct from failure) |
| `ProviderNotFoundError` | `ScraperRegistry` | unknown provider requested | no | 404 to caller |

**Rule:** the engine raises *mechanism* errors; the provider raises *meaning* errors
(`NoResultsError`, `ParseError`) and adds `details={"provider","term"}` context. The distinction
"no results" vs "scraper broke" is first-class (our `NoResultsError` docstring already mandates it).

---

## 12. Progress reporting

**For 3b-ii, the streaming contract *is* the progress mechanism — no new abstraction.** The provider
`yield`s each `RawBusiness` as it is found; the (Step 5) job runner counts yields and updates the
`progress {current, target}` field on the job row (A13). Within 3b-ii we add only:
- structured **log progress** (debug per scroll step: cards seen, new, deduped; info on completion:
  total yielded, elapsed).
- the collector exposes a cheap running count for the runner to read.

We deliberately **do not** add a progress-callback interface or websockets now — the poll model +
live persistence (Step 5) covers the UX. Adding a callback would be an unnecessary abstraction today.

---

## 13. Logging strategy

Reuse `core/logging_config` (structured JSON + correlation id). Conventions:
- **Provider:** `info` at scrape start (`provider`, `term`, `max_results`) and end (`count`,
  `elapsed_ms`, `stopped_reason`); `warning` on captcha/block; `debug` per pagination step.
- **Engine:** `info` on browser launch (already), consent dismissed, navigation; `debug` per scroll
  (`step`, `cards`, `signature_changed`); `warning` on capped `networkidle`, block/captcha detect.
- **Parser:** `debug` per skipped card (with the reason); `warning`/`ParseError` on structural miss —
  the metric to alert on (a spike ⇒ `selectors.py` stale).
- **Never log:** full HTML bodies (size + possible PII), user agents as secrets, proxy credentials.
- Every log line carries `extra={provider, term}` for filtering; correlation id flows automatically.

---

## 14. Testing strategy

Layered, mostly **fast and browser-free**; one real-Chromium smoke test (like the existing browser
smoke test):

- **Unit — extraction (no browser):**
  - `test_field_map` — FieldSpec/FieldMap construction & priority ordering.
  - `test_html_extractor` — generic extractor against small HTML fixtures: selector priority,
    fallback ladder, `nth-child` degradation, class-similarity sibling recovery, attribute reads.
  - `test_normalize` — each named transform (digits, absolute_url, whitespace, rating parse).
- **Unit — provider parser (no browser):** `test_google_maps_parser` — feed real **fixture HTML**
  (saved Google Maps results markup) → assert exact `RawBusiness` fields; missing-field tolerance;
  `source_ref` extraction; `ParseError` when the card selector matches nothing on a loaded page.
- **Unit — collector (no browser):** `test_collector` — fake snapshot iterator + fake parser → assert
  dedup by fingerprint, `max_results` cap, early-stop closes the generator, and that a
  `CaptchaDetectedError` mid-stream still surfaces items yielded before it (PARTIAL semantics).
- **Unit — provider flow (fake `BrowserPort`):** `test_google_maps_provider` — a fake browser
  yielding fixture snapshots → assert the `RawBusiness` stream; captcha→propagate-after-partial;
  empty→`NoResultsError`; URL/plan built correctly; retry point #1 invoked on transient error.
- **Unit — plan:** `test_navigation_plan` — value-object validation (strategy/selectors present).
- **Integration — engine (real Chromium, local fixture):** `test_browser_pagination` — a local
  `file://` HTML "feed" that lazy-appends cards on scroll → assert `paginate` yields growing
  snapshots, stops on stability/end-sentinel, dismisses a fake consent overlay, and honours resource
  blocking. Reuses the existing `chromium_available` skip-guard pattern.
- **Fixtures:** `tests/fixtures/google_maps/` — `results_feed.html`, `place_detail.html`,
  `consent_wall.html`, `no_results.html`, `captcha.html`. These are the contract for parser tests and
  the thing you refresh when Google changes markup.

**Principle:** live Google Maps selectors cannot be verified offline; we test the **parser against
fixtures** and the **engine against a synthetic feed**, and treat live-DOM validation as an
operational task. Low-yield/`ParseError` alarms point maintenance at `selectors.py` + fixtures.

---

## 15. How future providers plug in (minimal duplication)

Adding **IndiaMART / JustDial / Yellow Pages / a directory** requires only:
1. `providers/<name>/selectors.py` — the field-map + structural selectors + URL template (**data**).
2. `providers/<name>/parser.py` — usually a *thin* dict→`RawBusiness` mapper; often mostly reuses the
   generic extractor with only provider quirks (e.g. JustDial's "show number" reveal handled via a
   plan action; IndiaMART tables via the table-aware extractor path).
3. `providers/<name>/provider.py` — a `ScraperPort` that builds the URL + `NavigationPlan` (choosing
   `CLICK_NEXT`/`CLICK_LOAD_MORE`/`SCROLL_FEED`) and translates errors. Often < 100 lines.
4. One registration line in the container (`ScraperRegistry`).

**Everything else is reused unchanged:** the engine (navigation, stealth, consent, blocking,
pagination, waiting, timeouts), the `ResultCollector` (dedup/limit/guardrails), `html_extractor` +
`field_map` + `normalize`, `retry_async`, the fingerprint dedup, `lead_builder`, and the error
taxonomy. The three pagination strategies already cover the common directory/list patterns, so a new
provider almost never writes browser code. This is the "think beyond Google Maps" guarantee — new
sources are **data + a thin adapter**, not a new engine.

**A provider that needs a genuinely new mechanic** (e.g. a click-to-reveal phone) adds a small,
named **plan action** to the engine's vocabulary (shared, reusable), not a bespoke browser flow — so
even the exception enriches the shared engine rather than duplicating it.

---

## 16. Directory tree for Step 3b-ii (and why each file exists)

`(NEW)` = added this step · `(EXTEND)` = existing file gains additions · no other files change.

```
backend/app/
  domain/
    navigation.py                 (NEW)  NavigationPlan, PaginationStrategy(enum), PageSnapshot —
                                         the pure-data contract between provider and engine, passed
                                         through BrowserPort. Domain because a port's DTOs live in
                                         domain (stdlib-only; no Playwright).
    ports/
      browser.py                  (EXTEND) add `paginate(url, plan) -> AsyncIterator[PageSnapshot]`
                                         alongside existing `fetch`. The single new port method.
      __init__.py                 (EXTEND) re-export the new types if surfaced.

  infrastructure/browser/
    playwright_browser.py         (EXTEND) implement `paginate`; wire in stealth/consent/blocking at
                                         context setup. Stays the BrowserPort adapter.
    stealth.py                    (NEW)  §9 — coherent anti-detection applied at context creation.
    consent.py                    (NEW)  §4 — consent/overlay dismissal mechanics (executes plan
                                         selectors; owns the "how", not the "which").
    resource_blocking.py          (NEW)  §8 — page.route() abort of image/font/media (config-toggled).
    pagination.py                 (NEW)  §6 — SCROLL_FEED / CLICK_NEXT / CLICK_LOAD_MORE drivers +
                                         signature/stop guardrails; yields PageSnapshots.
    waiting.py                    (NEW)  §7 — stability-debounce, target-selector wait, capped
                                         networkidle, empty-result retry.

  modules/scraping/
    collector.py                  (NEW)  ResultCollector: snapshots -> provider.parse -> dedupe by
                                         fingerprint -> cap at max_results -> stream RawBusiness.
                                         Provider-agnostic; the reuse core for every provider.
    extraction/
      __init__.py                 (NEW)
      field_map.py                (NEW)  FieldSpec/FieldMap value types (selector priority + attr +
                                         named transform). Shared vocabulary for all providers.
      html_extractor.py           (NEW)  generic HTML(str)+card_selector+field_map -> list[dict];
                                         owns fallback ladder / nth-child degradation / sibling
                                         recovery. selectolax-based (new dep). Pure, browser-free.
      normalize.py                (NEW)  value-level transforms (digits, absolute_url, whitespace,
                                         rating parse, tracking-strip). Named + pure.
    providers/
      __init__.py                 (EXTEND, if needed)
      google_maps/
        __init__.py               (NEW)
        selectors.py              (NEW)  §2 — the DATA: field-map + structural/consent selectors +
                                         URL template. The one file edited on Google markup changes.
        parser.py                 (NEW)  §3 — parse_snapshot(html) -> list[RawBusiness]; generic
                                         extractor + Maps quirks. Pure; fixture-tested.
        provider.py               (NEW)  §1 — GoogleMapsProvider(ScraperPort): URL+plan, drive
                                         paginate+collector, stream, translate errors.

  core/
    config.py                     (EXTEND) ScrapingSection: block_resources, block_css,
                                         stealth_enabled, stability_window_ms, stability_poll_ms,
                                         max_no_progress_steps, max_pagination_time_s, fetch_details.
    container.py                  (EXTEND) construct GoogleMapsProvider, register it in a
                                         ScraperRegistry, expose the registry (for the Step-5 runner).

backend/tests/
  unit/
    test_field_map.py             (NEW)
    test_html_extractor.py        (NEW)
    test_normalize.py             (NEW)
    test_collector.py             (NEW)
    test_navigation_plan.py       (NEW)
    test_google_maps_parser.py    (NEW)  the bulk — fixture HTML -> RawBusiness assertions.
    test_google_maps_provider.py  (NEW)  fake BrowserPort; flow/partial/error-translation.
  integration/
    test_browser_pagination.py    (NEW)  real Chromium, synthetic local feed; scroll/stop/consent/block.
  fixtures/
    google_maps/
      results_feed.html           (NEW)  saved representative markup — parser-test contract.
      place_detail.html           (NEW)
      consent_wall.html           (NEW)
      no_results.html             (NEW)
      captcha.html                (NEW)

config/
  default.yaml                    (EXTEND) new scraping keys (mirrors ScrapingSection additions).
```

**New dependencies (both lightweight, local-first, justified by the review):**
- `selectolax` — fast lxml-based HTML parsing for the pure extractor (alt: `beautifulsoup4`).
- `playwright-stealth` — the stealth baseline (§9); config-toggleable, accept maintenance risk.

**Nothing existing is redesigned:** `ScraperPort`, `BrowserPort` (one added method), `RawBusiness`,
`ScraperRegistry`, `RetryPolicy`, `fingerprint_for`, `lead_builder`, health checks, and the container
pattern are all reused as-is. The engine gains capabilities; the domain gains two DTOs and one port
method; the provider is data + thin adapters — exactly the minimal-duplication shape we want.
