# Step 4 — Website Enrichment: Design

**Date:** 2026-07-20 · **Status:** proposed (awaiting approval) · **Depends on:**
Steps 1–3 (foundation, domain+DB, scraper engine — all complete).

> Honours the locked constraints: no architecture redesign; layered hexagonal
> (domain imports stdlib only; ports & adapters; modular monolith); additive only;
> reuse existing pieces (`Lead`, `EmailAddress`, `Website`, `EnrichmentError`,
> `LeadStatus`, `RetryPolicy`, `selectolax`). Nothing here is hardcoded — every
> knob is `EnrichmentSection` config.

---

## 1. Objective & scope

Given a scraped `Lead` that carries a `website`, visit that website and extract
the business's public contact **emails**, then return the lead enriched. This is
the "contact enrichment" MAXUN-REVIEW flagged as must-adopt.

**In scope:** fetch a site over HTTP, discover emails on the homepage plus a small
bounded set of contact/about pages, validate/dedupe/filter them, and attach them
to the lead (`Lead.enriched_with`), or mark the lead `ENRICHMENT_FAILED` if the
site is unreachable.

**Out of scope (future):** JS-rendered sites (we use httpx, not the browser),
crawling beyond contact/about, phone/social enrichment, and MX/deliverability
checks. Also **out of scope here: concurrency and orchestration** — Step 4 enriches
**one lead at a time** through a clean port; the Step-5 job runner owns fan-out,
rate-limiting across leads, and calling the enricher between scrape and persist.

**The unit of work:** `EnricherPort.enrich(lead) -> Lead`. One lead in, one
(possibly enriched) lead out. Never raises for a site-level failure.

---

## 2. Locked decisions (approved 2026-07-20)

| # | Decision | Choice | Why |
|---|---|---|---|
| D1 | Fetch mechanism | **httpx** (static HTML) behind a narrow port | Fast, parallel, cheap; most SMB sites expose emails in static HTML / `mailto:`. Reserves the heavy Playwright browser for scraping. |
| D2 | Crawl scope per site | **Homepage + bounded contact/about pages** | Emails often live only on a contact page; a small bounded follow captures them without a full crawl. |
| D3 | Email sources | **`mailto:` + visible text + light de-obfuscation**, then junk filtering | Highest yield; the junk denylist keeps precision. |
| D4 | Politeness | **Respect robots.txt** + per-request timeout + page cap + coherent UA | Polite when visiting third-party business sites. |

---

## 3. Data flow

```
Lead (status=NEW, website=Website|None)
   │
   ├─ website is None ─────────────────────────▶ return lead unchanged (still NEW)
   │
   ▼
WebsiteEnricher.enrich(lead)                     (EnricherPort impl, modules/scraping/enrichment)
   │
   ├─ robots: fetch/parse robots.txt (D4)         (HttpClientPort + urllib.robotparser)
   │
   ├─ fetch homepage  ──── transport failure ───▶ lead.enrichment_failed()  (ENRICHMENT_FAILED)
   │        │  (HttpClientPort.get, retry transient)
   │        ▼
   ├─ extract_emails(homepage html)               (mailto + text + de-obfuscate)
   │
   ├─ find_contact_links(homepage html)           (same-domain contact/about, bounded by config)
   │        ▼
   ├─ for each allowed link (≤ max_pages): fetch + extract   (best-effort; sub-page errors skipped)
   │
   ├─ clean_emails(all candidates)                (validate→EmailAddress, junk filter, dedupe, cap)
   │        ▼
   └─ lead.enriched_with(emails)                  (ENRICHED — even with zero emails)
```

**Status semantics (already encoded in `LeadStatus`):**
- **NEW → ENRICHED**: the site was reachable; 0+ emails found. Empty is success.
- **NEW → ENRICHMENT_FAILED**: the site (homepage) was unreachable / errored.
- **No website**: nothing to do → lead returned unchanged (NEW). Step 5 may treat
  "no website" distinctly from "tried and failed".

---

## 4. Domain additions (the only new ports)

Both mirror the existing `BrowserPort`/`ScraperPort` convention: abstract, in
`app/domain/ports/`, importing domain + stdlib only, exceptions named in docstrings
(not imported — `EnrichmentError` lives in `app.core`, as with `BrowserError`).

**`app/domain/ports/enricher.py` — `EnricherPort`:**
```python
class EnricherPort(ABC):
    @abstractmethod
    async def enrich(self, lead: Lead) -> Lead:
        """Return `lead` enriched with emails from its website.

        Never raises for a site-level failure: an unreachable site yields
        `lead.enrichment_failed()`, a reachable one `lead.enriched_with(...)`
        (possibly empty). A lead with no website is returned unchanged.
        """
```

**`app/domain/ports/http_client.py` — `HttpClientPort` + `HttpResponse`:**
```python
@dataclass(frozen=True, slots=True)
class HttpResponse:
    url: str            # final URL after redirects
    status_code: int
    content_type: str   # lowercased media type, e.g. "text/html"
    text: str           # decoded body ("" for non-text)

    @property
    def is_html(self) -> bool: ...        # 2xx and text/html
    @property
    def ok(self) -> bool: ...             # 2xx

class HttpClientPort(ABC):
    @abstractmethod
    async def get(self, url: str) -> HttpResponse:
        """GET `url`, following redirects. Raises WebsiteUnreachableError on a
        transport failure (DNS/connect/timeout/TLS); an HTTP status (incl. 4xx/5xx)
        returns a response, it does not raise."""
    @abstractmethod
    async def aclose(self) -> None: ...
```

`HttpResponse` is stdlib-only, so it is a legitimate domain DTO (like
`PageSnapshot` in `domain/navigation.py`).

Everything else is **reused**: `Lead.enriched_with` / `enrichment_failed` /
`primary_email`, `EmailAddress`, `Website`, `EnrichmentError` /
`WebsiteUnreachableError`, `LeadStatus`, `SqlLeadRepository.upsert` (rewrites both
`lead_emails` and the `leads.email` mirror — no new repo method).

---

## 5. Components & responsibilities

**`infrastructure/http/httpx_client.py` — `HttpxClient(HttpClientPort)`**
- Owns one `httpx.AsyncClient` for the process; `get()` follows redirects, applies
  the config timeout + a coherent `User-Agent`, returns `HttpResponse`.
- Translates `httpx.TransportError`/`TimeoutException` → `WebsiteUnreachableError`
  (retryable); any completed HTTP exchange returns a response.
- `aclose()` for the shutdown hook. Testable via `httpx.MockTransport` (no network).
- **MUST NOT** contain email/HTML logic or crawl policy — it only fetches.

**`modules/scraping/enrichment/email_extractor.py`** *(pure, selectolax)*
- `extract_emails(html: str) -> list[str]`: collect `mailto:` hrefs + regex-scan
  visible text + light de-obfuscation (`name [at] domain [dot] com`, `(at)`, etc.).
  Returns **raw candidate strings** in discovery order. No validation/dedupe here.
- **MUST NOT** do HTTP, validation, or filtering.

**`modules/scraping/enrichment/email_filter.py`** *(pure)*
- `clean_emails(candidates, *, denylist) -> tuple[EmailAddress, ...]`: validate each
  via `EmailAddress` (drop invalids), drop junk (denylisted domains/substrings,
  image-ish `@2x.png`, placeholder addresses), dedupe preserving order, cap count.
- **MUST NOT** do HTTP or parsing.

**`modules/scraping/enrichment/link_finder.py`** *(pure, selectolax)*
- `find_contact_links(html, *, base_url, keywords, limit) -> list[str]`: absolute,
  **same-registrable-domain** links whose href/anchor text matches contact/about
  keywords, de-duped, capped at `limit`.
- **MUST NOT** do HTTP; it only reads a page it was given.

**`modules/scraping/enrichment/robots.py`** *(policy; stdlib `robotparser`)*
- `RobotsGate`: given the `HttpClientPort`, fetch a site's `robots.txt` once, parse
  with `urllib.robotparser`, expose `allows(url) -> bool` for the configured UA.
  A missing/unparseable robots.txt = allow (fail-open, standard). Toggle by config.

**`modules/scraping/enrichment/website_enricher.py` — `WebsiteEnricher(EnricherPort)`**
- The orchestrator (reference `EnricherPort`). Injects `HttpClientPort`, an
  `EnrichmentSection`, and a `RetryPolicy`. Runs the §3 flow. Owns error meaning:
  homepage transport failure → `enrichment_failed`; reachable → `enriched_with`.
  Catches `EnrichmentError` so `enrich()` never raises for a site failure.
- **MUST NOT** contain httpx, parsing mechanics, or fingerprint/DB logic.

---

## 6. Config — `EnrichmentSection` (new) + YAML

New `enrichment:` block in `config/default.yaml` (+ `Settings.enrichment`). Fields
(all validated; `extra="forbid"`):

| Field | Type | Default | Purpose |
|---|---|---|---|
| `enabled` | bool | `true` | Master switch; off = enrich() is a no-op (lead unchanged). |
| `request_timeout_ms` | int > 0 | `10000` | Per-request timeout. |
| `user_agent` | str | a coherent desktop UA | Sent on every fetch + used for robots matching. |
| `respect_robots` | bool | `true` | D4. |
| `max_contact_pages` | int ≥ 0 | `3` | Contact/about pages fetched beyond the homepage. |
| `contact_link_keywords` | list[str] | `["contact","about","reach","impressum"]` | D2 link matching (data-driven). |
| `max_emails_per_lead` | int > 0 | `10` | Cap per lead. |
| `email_denylist` | list[str] | `["example.com","sentry","wixpress.com","@2x","@3x","@sentry"]` | D3 junk filter (data-driven). |
| `retry_max_attempts` / `retry_base_delay_s` / `retry_max_delay_s` / `retry_multiplier` / `retry_jitter` | — | `3 / 0.5 / 10.0 / 2.0 / 0.2` | Transient-HTTP `RetryPolicy` (mirrors `ScrapingSection`). |

---

## 7. Error handling & politeness

- **Transient HTTP** (timeout, connect reset): retried by `retry_async` +
  `RetryPolicy` on the **homepage** fetch only (idempotent GET). Sub-page fetches
  are best-effort (no retry storm).
- **Unreachable homepage** (retries exhausted / DNS / TLS): `WebsiteUnreachableError`
  → caught → `lead.enrichment_failed()`. Non-fatal to any future job (Step 5).
- **Reachable, non-2xx or non-HTML homepage**: treated as reachable-but-empty →
  `ENRICHED` with the emails found (usually zero). *(Open question O1 below.)*
- **Politeness**: robots.txt honoured (D4), one bounded fetch budget per lead
  (`1 + max_contact_pages`), per-request timeout, coherent UA. No cross-lead
  concurrency here (Step 5).

---

## 8. Testing plan

Mostly fast and network-free; one real-httpx integration test.

- **Unit — `email_extractor`**: HTML fixtures → mailto, plain-text, and obfuscated
  addresses extracted; scripts/styles ignored.
- **Unit — `email_filter`**: validation, junk denylist, image-ish/placeholder
  rejection, dedupe, cap.
- **Unit — `link_finder`**: same-domain contact/about links found; off-domain,
  fragments, and non-matching links excluded; capped.
- **Unit — `robots`**: allow/deny per UA against a fixture robots.txt; missing =
  allow; toggle off = always allow.
- **Unit — `WebsiteEnricher`** (fake `HttpClientPort`): homepage-only, homepage +
  contact page, no website → unchanged, unreachable → `ENRICHMENT_FAILED`,
  reachable+zero emails → `ENRICHED`, dedupe across pages, page cap respected,
  robots-blocked page skipped, `enabled=false` no-op.
- **Unit — `HttpxClient`** via `httpx.MockTransport`: header/timeout applied,
  redirect final URL, transport error → `WebsiteUnreachableError`, 4xx returned.
- **Integration — real httpx against a local `http.server`**: serves a homepage +
  contact page on `127.0.0.1`; the container-wired enricher enriches a real `Lead`
  end to end and returns `ENRICHED` with the expected emails. (Skip guard if a
  local socket can't bind.)

---

## 9. Module breakdown (one logical module per response)

Same discipline as Step 3b-ii: each module ships impl + tests + docs and must pass
`lint.ps1` + `test.ps1` before the next. Proposed order:

1. **HTTP client** — `domain/ports/http_client.py` (`HttpClientPort` + `HttpResponse`),
   `infrastructure/http/httpx_client.py`, promote **httpx** to runtime deps, add the
   `EnrichmentSection` skeleton fields it needs (timeout, UA) + YAML. Tests via
   `MockTransport`.
2. **Email extraction** — `email_extractor.py` + `email_filter.py` (+ full
   `EnrichmentSection` denylist/cap fields + YAML). Pure, fixture-tested.
3. **Link discovery + robots** — `link_finder.py` + `robots.py`. Pure/stdlib.
4. **Enricher** — `domain/ports/enricher.py` + `website_enricher.py`
   (`WebsiteEnricher`), the orchestration. Unit-tested with a fake `HttpClientPort`.
5. **Wiring + integration** — container `http_client` + `enricher` properties +
   `("http", client.aclose)` shutdown hook; real-httpx local-server integration
   test; update `docs/HANDOFF.md`.

---

## 10. Directory tree

`(NEW)` added · `(EXTEND)` existing file gains additions.

```
backend/app/
  domain/ports/
    http_client.py     (NEW)   HttpClientPort + HttpResponse DTO
    enricher.py        (NEW)   EnricherPort
    __init__.py        (EXTEND) export the two new ports
  infrastructure/http/
    __init__.py        (EXTEND) export HttpxClient (was a stub)
    httpx_client.py    (NEW)   HttpxClient(HttpClientPort)
  modules/scraping/enrichment/
    __init__.py        (EXTEND) export WebsiteEnricher (was a stub)
    email_extractor.py (NEW)   mailto + text + de-obfuscation -> raw candidates
    email_filter.py    (NEW)   validate + junk filter + dedupe + cap -> EmailAddress
    link_finder.py     (NEW)   same-domain contact/about links
    robots.py          (NEW)   robots.txt gate (urllib.robotparser)
    website_enricher.py(NEW)   WebsiteEnricher(EnricherPort) orchestration
  core/
    config.py          (EXTEND) EnrichmentSection + Settings.enrichment
    container.py       (EXTEND) http_client + enricher properties + shutdown hook
backend/
  pyproject.toml       (EXTEND) move httpx to runtime dependencies
config/
  default.yaml         (EXTEND) enrichment: block
backend/tests/         (NEW)   unit tests per component + one integration test
  tests/fixtures/enrichment/   (NEW) HTML + robots.txt fixtures
```

---

## 11. Open questions (defaults chosen; flag to change)

- **O1 — non-2xx / non-HTML homepage:** default = treat as *reachable-but-empty*
  (`ENRICHED`, 0 emails). Alternative: treat a 4xx/5xx homepage as
  `ENRICHMENT_FAILED`. Default keeps "failed" meaning "couldn't connect".
- **O2 — separate enrichment User-Agent** vs reusing `scraping.user_agent`:
  default = a dedicated `enrichment.user_agent` (enrichment is a plainer,
  honest crawler than the stealth scrape).
```
