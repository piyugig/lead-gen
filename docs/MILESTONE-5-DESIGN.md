# Milestone 5 — Target-Driven Auto-Expanding Coverage (DESIGN — awaiting approval)

> **Status:** proposed, not approved. No code is written until this contract is
> signed off. Then it is built **one module per response** (design → M5.1 … M5.5),
> each shipping complete files + tests + a run/verify note, passing
> `scripts\lint.ps1` + `scripts\test.ps1` before the next.

## 1. The problem (root cause, verified in code)

A search asking for **1000** leads returns only **~100**. Three compounding causes:

1. **Google Maps caps a single query at ~100–120 results.** No amount of scrolling
   beats it — it is Google's product limit, not our bug. `GoogleMapsScraper` +
   `browser.paginate` already stop correctly at that end sentinel. So `max_results`
   above ~120 **cannot** be satisfied by one query.
2. **The only way past the ceiling is to fan out into many sub-searches (areas) and
   merge + deduplicate.** Today that path (`SearchRunner._produce_multi_area`) runs
   **only** when `whole_city=True` (the extension's City field). A plain search runs
   `_produce_single_area` → one query → ~100 hard cap.
3. **Even the whole-city path would not reliably reach 1000**, because it is:
   - hard-capped at `jobs.max_areas = 15`;
   - **not target-count driven** — it scrapes a fixed area set and stops, never
     "keep going until we have N";
   - weak in the USA: GeoNames labels most Manhattan ZIPs district = `New York`, so
     `list_by_district("New York")` yields few distinct localities;
   - **coordinate-blind**: the `locations` catalogue stores only
     `pincode/area/district/state` — no lat/lon — so areas cannot be ordered
     "nearest first" nor spill into neighbouring districts/cities.

## 2. What we are building

> Give the tool a target **N**. It searches the given location, and when that is
> exhausted it **automatically** expands to the **nearest** areas — crossing
> district/city boundaries as needed — and keeps running until it has **N**
> deduplicated leads **or** coverage is genuinely exhausted, under a hard safety
> stop so a job can never run forever.

**Decisions locked (approved 2026-07-25):**
- **Auto-expand is the default** for every search. An explicit "only this exact
  location" escape hatch stays for narrow searches.
- **City-first, then outward.** The sweep exhausts the origin's **own city/district**
  first (all its localities, nearest-first) trying to reach the target *within the
  city*; only if it is still short does it spill into **nearby cities/districts**
  (nearest-first). This is the user's explicit intent.
- **"Nearby" = true geographic nearest-first**, using real lat/lon coordinates
  added to the location catalogue (migration + reseed from a geo dataset). This is
  what makes New York / Manhattan work.
- **Hard safety stop ≈ 30 minutes** wall-clock per search (or target reached, or
  coverage exhausted — whichever comes first).

**Honest expectation:** exact N is only reachable if that many businesses of the
category actually exist near the origin. "IT companies, New York" → thousands, so
1000 is easily met. A niche category in a small town may total, say, 400 — the tool
then returns 400 and says so (COMPLETED, coverage exhausted). That is correct
product behaviour, not a failure.

## 3. Architecture (fits the locked hexagonal contract)

Nothing about the layer rules changes. The work lands in the same places the
whole-city feature already lives:

- **Domain** — `SearchQuery` gains `expand: bool` (see §5). Pure, no new imports.
- **Ports** — `LocationRepositoryPort` gains two read methods:
  `origin_of(location)` and `nearest_areas(...)`.
- **Infrastructure** — `locations` table gains `latitude`/`longitude`
  (migration 0007); `SqlLocationRepository` implements the two new methods; the
  seeder + seed files carry coordinates.
- **Application (runner)** — `_produce_multi_area` becomes a **target-driven,
  coordinate-anchored expanding sweep**.
- **API + Extension** — default the flag on; surface a narrow-search toggle and
  city-aware progress wording.

## 4. Data layer — coordinates for the catalogue (foundation)

### 4.1 Schema
Migration **0007**: add to `locations`
```
latitude   REAL NULL
longitude  REAL NULL
```
plus a composite index `ix_locations_lat_lon (latitude, longitude)` for the
bounding-box prefilter. `LocationORM`, the `Location` entity, and the
`_to_location` mapper are extended to carry the two optional floats. Existing rows
migrate with NULL coordinates (harmless — they simply never rank in a nearest
query until reseeded).

### 4.2 Seed data (reseed)
The two bundled seeds are regenerated from **GeoNames postal dumps** (free,
CC-BY) — `IN.txt` and `US.txt` — which include `latitude`/`longitude` per postal
entry. A new build script `scripts\build_location_seeds.ps1` (or a Python module
under `infrastructure/db/`) downloads the dumps, maps GeoNames columns →
`pincode,area,district,state,latitude,longitude`, and writes the gzipped CSVs.
`_read_seed` parses the two new columns (blank → NULL). Reseed the durable DB with
`--force`. Row counts stay ≈ today's (IN ~150k, US ~41k).

> If a clean GeoNames India mapping proves noisy, fallback plan: keep the current
> India seed for names and left-join a pincode→lat/lon dataset. Decided during
> M5.1 against the real data; does not change this contract.

### 4.3 New repository methods (+ port)
```python
async def origin_of(self, location: str, *, country: str | None) -> GeoPoint | None
async def nearest_areas(
    self, origin: GeoPoint, *, limit: int, country: str | None,
    exclude: set[str],                 # area keys already searched
    same_district: str | None,         # Phase 1: constrain to this district (city-first)
    max_radius_km: float | None,       # Phase 2 bound; None = unbounded (within-city)
) -> Sequence[Location]
```
`GeoPoint` carries `latitude`, `longitude`, and the resolved `district`/`state`
(so the runner knows the origin's own city for the Phase-1 filter).
- `origin_of` resolves the submitted location to a coordinate: pincode → exact
  row; else district/area centroid. Reuses `_resolve_district`'s pincode/name
  ladder, then reads that row's lat/lon.
- `nearest_areas` bounding-box prefilters on the indexed lat/lon within
  `max_radius_km` (unbounded when `None`), optionally constrained to
  `same_district`, then orders by Haversine distance (SQLite has no geo extension;
  the box query is cheap and the sort is in Python over a bounded candidate set).
  One representative row per area, distinct, nearest first, `exclude`d areas
  dropped. With `same_district=None` it crosses district/city lines naturally
  because ranking is pure distance.

## 5. Application layer — the expanding sweep (the heart)

`SearchRunner._produce` dispatches on `query.expand`:
- `expand=False` → `_produce_single_area` (unchanged).
- `expand=True` (default) → **`_produce_expanding`**, replacing
  `_produce_multi_area`:

```
origin = location_repository.origin_of(query.location, country)   # point + (district,state)
seen: set[Fingerprint] = {}          # unique-found is the target metric
searched_keys: set[str] = {}
started = monotonic()

# 0) the exact requested location first
scrape query.location  -> dedup into seen
mark its area key searched

# PHASE 1 — exhaust the origin's OWN city/district (nearest-first WITHIN it),
#           trying to reach the whole target from inside the city.
# PHASE 2 — only if still short, spill into nearby cities/districts (nearest-first).
for phase in (WITHIN_CITY, BEYOND_CITY):
    while len(seen) < query.max_results:
        if cancelled: return CANCELLED
        if monotonic()-started >= target_search_time_budget_s: -> PARTIAL (cut short)
        if len(searched_keys) >= max_expansion_areas:          -> PARTIAL (safety cap)
        batch = nearest_areas(
            origin, exclude=searched_keys, limit=k,
            same_district=origin.district if phase is WITHIN_CITY else None,   # <-- city-first gate
            max_radius_km=(None if phase is WITHIN_CITY else max_expansion_radius_km),
        )
        if not batch: break          # this phase exhausted -> go to next phase / finish
        for area in batch:
            scrape "Area, District" -> dedup into seen
            mark searched; re-check target/time/cancel between areas
    if len(seen) >= query.max_results: break

# stop reasons -> terminal state:
#   target reached                       -> COMPLETED
#   both phases exhausted below target   -> COMPLETED (searched everything available)
#   time / area-cap hit before target    -> PARTIAL  (with "found X of N target" message)
```

`nearest_areas` takes an optional `same_district` filter: Phase 1 constrains the
pull to the origin's own district (city-first, no radius limit within it); Phase 2
drops that constraint and bounds by `max_expansion_radius_km` to reach neighbours.

Key points:
- **Target metric = `len(seen)`** (unique businesses found), not the enriched
  count. Enrichment runs downstream via the existing bounded worker pool and must
  not gate expansion.
- **Dedup across areas** already exists (`_scrape_query_into(..., seen=...)`) —
  reused unchanged, so a business found in two adjacent areas counts once.
- An area that errors / hits an anti-bot wall is **skipped**, not fatal (today's
  resilience kept).
- Resilience of `origin_of` failing → fall back to single-area on the raw location
  (never hang the job RUNNING).
- Optional tidy-up: the final area may pass `limit=remaining` to the scraper so we
  don't over-fetch the last locality. Minor; behaviour-safe.

### 5.1 Config (`JobsSection` + `config/default.yaml`)
- `max_area_time_budget_s`: **1200 → 1800** (≈30 min safety stop). Rename-in-place
  is fine; it keeps meaning "the sweep's wall-clock budget."
- **New** `max_expansion_areas` (safety ceiling, e.g. **300**) — absolute cap so a
  job always terminates even with a huge target and dense catalogue.
- **New** `nearest_batch_size` (e.g. **10**) and `max_expansion_radius_km`
  (e.g. **60**) — how far/wide the nearest-area pull reaches.
- `max_areas` (15) is **retired** (or repurposed as `max_expansion_areas`); the
  fixed 15-area cap is the thing we are removing.

## 6. Domain + API — default the expansion on

- `SearchQuery`: replace `whole_city: bool = False` with **`expand: bool = True`**
  (auto-expand by default; `False` = only this exact location). `term` unchanged.
- Migration **0008**: add `search_jobs.expand` (bool, server_default true);
  the now-unused `whole_city` column is retained (SQLite drop is awkward) and
  documented deprecated. Mapper reads/writes `expand`.
- API: `SearchRequest.expand: bool = True`; `_to_query` passes it; `SearchResponse`
  echoes it. Domain→AppError translation unchanged.

## 7. Extension — UX

- The M4-follow-up **City (whole_city) field is removed**; a single **Location**
  field (pincode / area / city — the existing autocomplete) plus a small
  **"Search only this exact location"** checkbox (default **off** = expand).
- `api/client.js`: `submitSearch` sends `expand` (only when narrowed, or always —
  decided in M5.4); `mapQuery` reads it back.
- `ui/status.js`: progress shows "Expanding across N areas — found X of {target}"
  and a coverage-exhausted vs cut-short PARTIAL summary.
- Extension node tests updated (wire mapping + status wording).

## 8. Module breakdown (one per response, gated)

| # | Module | Delivers |
|---|--------|----------|
| **M5.1** | Location coordinates | migration 0007; ORM/entity/mapper lat-lon; seed build script + reseeded `.csv.gz`; `origin_of` + `nearest_areas` (+ port); reseed durable DB; tests |
| **M5.2** | Expanding runner | `_produce_expanding`, target/time/area/cancel stops, COMPLETED-vs-PARTIAL, new config knobs; unit tests with fake repo+scraper |
| **M5.3** | Domain + API default | `SearchQuery.expand`, migration 0008, request/response + `_to_query`, config; tests |
| **M5.4** | Extension UX | location field + narrow toggle, `expand` wire mapping, status wording; node tests |
| **M5.5** | Docs + live verify | README/USER-GUIDE; live "IT, New York, N=1000" run proving it climbs well past 100; record real numbers |

## 9. Risks / notes
- **GeoNames India name mapping** may be noisier than the current India Post seed
  (admin2 = district isn't always clean). Verified against real data in M5.1;
  fallback in §4.2. This is the main data risk.
- **Enrichment tail:** the ~30-min budget governs *scraping*. 1000 leads then
  enrich (website fetches) via the existing pool after the sweep; large targets may
  want a higher `lead_enrichment_concurrency`. Flagged as a tuning knob, not a
  blocker.
- **Politeness/cost:** more sub-queries = more Google load per search. The area cap
  + time budget + existing stealth/backoff bound it; relevant for the subscription
  tier's per-search limits (a product concern, not this milestone's code).
- **Out of scope:** per-user quotas, billing, the web page + Google auth (the
  launch layer) — separate milestones. This milestone makes the *engine* deliver
  the requested volume.

## 10. Verification (definition of done)
- Backend + extension suites green, lint clean, durable DB reseeded (head 0007+).
- A live run for a dense category (IT / restaurants) in New York with `N=1000`
  returns **materially more than ~100** by fanning out, and the job log shows the
  nearest-area expansion and a real stop reason (target met / exhausted / 30-min
  budget). Numbers recorded in the handoff + memory.
