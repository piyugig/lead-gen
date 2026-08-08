# Milestone 3 — Additional Lead Providers (OpenStreetMap + JustDial)

**Status:** DESIGN (proposed 2026-07-23) — awaiting approval before code.
**Depends on:** the provider-agnostic scraping engine (Step 3b-ii), `HttpClientPort`
(Step 4), the job runner + multi-area coverage (Step 5 / M2.5). Nothing in the
runner, dedup, `ScraperRegistry`, multi-area expansion, or the extension needs to
change to gain a new source — they are all provider-agnostic. A new provider is an
adapter that implements `ScraperPort` and gets registered.

---

## 1. Goal

Give a search more than one place to draw leads from. `SearchQuery.providers` is
already a tuple and the runner already loops providers per job, so once an adapter
is registered it (a) appears in the extension's Provider dropdown automatically
(populated from `GET /providers`) and (b) works with whole-city + dedup unchanged.

Two adapters, deliberately different in shape:

| Provider | Transport | Risk | Emails? | Coverage (India) |
|---|---|---|---|---|
| **OpenStreetMap (Overpass)** | Free JSON HTTP API (no browser) | None (legal, no anti-bot) | No (but often has `website` → our enricher then finds the email) | Moderate; partial |
| **JustDial** | Browser scrape (like Google Maps) | High (anti-bot; phone often rendered as an **image**) | Sometimes | Very high |

---

## 2. Locked decisions (approved 2026-07-23)

- **OSM location resolution → Nominatim geocode.** The submitted location string
  (and pincode, when present) is geocoded to coordinates + a bounding box via
  Nominatim; the Overpass POI query runs inside that box. More reliable for
  arbitrary Indian locality strings than matching OSM administrative-area names.
- **JustDial → feasibility spike first.** A throwaway live check gates the full
  build: does it block/CAPTCHA immediately, is the phone text or an image, which
  fields live on the list vs detail page. We invest in the 5+-module provider only
  if the spike says it is realistically scrapeable.
- Both adapters are `ScraperPort` implementations registered in `ScraperRegistry`;
  the runner, multi-area expansion, fingerprint dedup, and export are untouched.

---

## 3. Provider A — OpenStreetMap (Overpass)  *(build first — low-risk, fully deliverable now)*

### 3.1 Package
`backend/app/modules/scraping/providers/openstreetmap/` — `categories.py`,
`geocode.py`, `overpass.py`, `parser.py`, `provider.py`. Uses `HttpClientPort`;
**no** browser, stealth, or pagination.

### 3.2 `scrape(query)` flow
1. **Geocode** via Nominatim `/search?q=<location>&format=jsonv2&limit=1` (a
   descriptive `User-Agent` and ≤1 req/s per Nominatim's usage policy; both
   config-driven). When the location carries a 6-digit pincode, include it to
   sharpen. → `lat/lon` + `boundingbox`. No hit → `NoResultsError`.
2. **Category → OSM tags** via a curated map (`categories.py`): e.g.
   `dentist→amenity=dentist`, `cafe→amenity=cafe`, `restaurant→amenity=restaurant`,
   `hospital→amenity=hospital`, `pharmacy→amenity=pharmacy`,
   `gym→leisure=fitness_centre`, `hotel→tourism=hotel`, `school→amenity=school`,
   `bank→amenity=bank`, `supermarket→shop=supermarket`, … Unmapped category → a
   `name~"<category>",i` Overpass filter as a weak fallback, logged so gaps surface.
3. **Overpass query**: `[out:json][timeout:T]; ( node[tag](bbox); way[tag](bbox);
   relation[tag](bbox); ); out center tags <=maxN;` POST to a configurable Overpass
   endpoint. Timeouts/limits config-driven; Overpass errors → retryable `AppError`.
4. **Parse JSON → `RawBusiness`**: `name`=`tags.name` (unnamed elements skipped),
   `raw_phone`=`tags.phone|contact:phone`, `raw_website`=`tags.website|contact:website`,
   address from `addr:*` (`housenumber/street/suburb/city/postcode`), `city`,
   `postal_code`, `latitude/longitude`, `source_ref`=`"node/123"` (the OSM id, a
   strong dedup key), `source=OPEN_STREET_MAP`.
5. **Dedup + cap**: dedup by OSM id, cap at `query.max_results`, stream. (The
   collector's HTML-snapshot pipeline is browser-specific, so OSM does its own
   light dedup — a handful of lines — rather than forcing an ill-fitting reuse.)

### 3.3 New pieces
- `SourceType.OPEN_STREET_MAP = "open_street_map"` (domain enum). *(Check for any
  `assert_never`/exhaustive match on `SourceType` and update it.)*
- Config `providers.openstreetmap`: `nominatim_url`, `overpass_url`, `user_agent`,
  `request_timeout_s`, `max_elements`. Mirrored in `config/default.yaml`.
- Container: build `OpenStreetMapScraper` (inject `http_client`, config,
  `fingerprint`) and register it in `scraper_registry`.

### 3.4 Modules (one per response, each: what/why, complete files, tests, verify, stop)
- **A1** — `SourceType.OPEN_STREET_MAP` + `categories.py` (category→tag map, pure)
  + config section + `default.yaml`. Small, pure, unit-tested.
- **A2** — `geocode.py` (Nominatim client over `HttpClientPort`) + `overpass.py`
  (query builder) + `parser.py` (JSON→`RawBusiness`). Fixture-driven, httpx-mocked.
- **A3** — `OpenStreetMapScraper(ScraperPort)` (geocode→query→parse→dedup→stream)
  + container wiring + registry registration + an integration test with a mocked
  HTTP client. Boot logs `scrapers=['google_maps','open_street_map']`.

### 3.5 Synergy / caveats
- OSM carries no email, but frequently carries `website` → the existing
  `WebsiteEnricher` then scrapes the email from that site. Good composition.
- Coverage < Google; best as a **free, legal, supplementary** source. Works with
  whole-city and multi-provider jobs out of the box.

---

## 4. Provider B — JustDial  *(spike-gated)*

### 4.1 Spike (the next JustDial action — throwaway, not committed provider code)
A small experiment driving the existing browser engine (stealth on) against a live
JustDial results page, to answer:
1. Does it load, or block/CAPTCHA/redirect immediately?
2. Is the **name/phone in text**, or rendered as an **image / CSS sprite /
   obfuscated font**? (JustDial is known for image/sprite phone numbers.)
3. Which fields live on the results list vs the detail page?

**Output:** a short findings note + **go / no-go**, and — if go — the real selector
map to build the provider against. Recorded in `docs/JUSTDIAL-SPIKE.md`.

### 4.2 Provisional build (only if the spike is green) — mirrors Google Maps
- `providers/justdial/{selectors,parser,provider}.py` + HTML fixtures, reusing the
  shared engine (stealth/consent/pagination/waiting) + collector — all already
  provider-agnostic.
- **Phone strategy** decided post-spike: if phone is image/obfuscated, v1 ships
  name/address/website (→ enricher finds email) and marks phone unavailable, rather
  than OCR (out of scope for v1).
- `SourceType.JUST_DIAL` already exists. Modules ≈ selectors+parser → provider →
  wiring+integration (fewer than Google Maps; the engine already exists).

---

## 5. Sequence & gates

1. **OSM A1 → A2 → A3** (working new source, zero risk).
2. **JustDial spike** → `docs/JUSTDIAL-SPIKE.md` + go/no-go.
3. **JustDial build** (only if green) → its modules.
4. Then **Step 7 (Tests + Docs)** to wrap Milestones 2 + 3.

Every module gate: `scripts\lint.ps1` (ruff + format + mypy strict) + `scripts\test.ps1`
green, fixture-driven tests, provider registered and named in the boot log. No TODOs,
no placeholders, full type hints, config-driven.

---

## 6. Out of scope (this milestone)
- Multi-provider **selection in the extension UI** (the form picks one provider at a
  time today; the backend already accepts several). A "search all sources" toggle is
  a later, small UI addition.
- OCR/decoding of image-based phone numbers.
- Paid providers (Google Places API, IndiaMART, SerpApi/Apify) — noted as options,
  not built here.
