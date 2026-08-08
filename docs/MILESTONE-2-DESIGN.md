# Milestone 2 — Coverage & Targeting — Design Contract

> **Status:** APPROVED 2026-07-22. Built **one module per response**, complete
> runnable files, each gated on tests/lint. Runs **before** the final Step 7 (Tests
> + Docs). Open decisions confirmed: Da=backend `/categories`, Db=I fetch the CSV,
> Dc=15 areas / ~20 min cap, Dd=backend one-job.
>
> **Progress:** **M2.1 (F2-data) DONE (2026-07-22).** Sourced the India Post
> directory (dropdevrahul/pincodes-india), trimmed+cleaned to `pincode, area,
> district, state` (**156,909 rows / 19,300 pincodes**, 1 MB gzipped at
> `backend/app/infrastructure/db/seeds/india_pincodes.csv.gz`). Added: `Location`
> entity, `LocationRepositoryPort` (find_by_pincode / ranked search_areas /
> list_by_district / count), `LocationORM` + migration `0003_locations`,
> `SqlLocationRepository`, idempotent gzip seeder (`seed_locations.py` +
> `scripts/seed_locations.ps1`), container `location_repository`. Real DB seeded;
> live queries return clean names (e.g. "Malviya Nagar → Jaipur, Rajasthan").
> **516 tests pass (13 new), lint clean (141 files).**
>
> **M2.2 (F2-api) DONE (2026-07-22).** `GET /locations/pincode/{pincode}` (areas for
> a pincode; malformed → 422 envelope, valid-but-unknown → empty 200) and
> `GET /locations/search?q=&limit=` (ranked area autocomplete, limit ≤ 25).
> Added `schemas/locations.py` (`LocationResponse`/`LocationsResponse` + from_domain),
> `api/v1/locations.py`, `LocationRepositoryDep` in `api/deps.py`, router registered.
> **523 tests pass (7 new), lint clean (144 files).**
>
> **M2.3 (F1 categories) DONE (2026-07-22).** `GET /categories?q=&limit=` (curated
> autocomplete; blank q → first page; prefix ranks first; limit ≤ 50). Added
> `modules/scraping/categories.py` (`CategoryCatalogue` + ~175 curated categories,
> self-sorting/deduping), `schemas/categories.py`, `api/v1/categories.py`,
> `CategoryCatalogueDep`, container `category_catalogue`, router registered.
> **535 tests pass (12 new), lint clean (149 files).** Backend F1+F2 complete.
>
> **M2.4 (extension UI) DONE (2026-07-22).** Client methods `listCategories`/`searchAreas`/
> `lookupPincode` + `LocationHit` typedef; reusable `ui/autocomplete.js` (debounced, race-token,
> keyboard nav, mousedown-select); `ui/form.js` reworked — Category autocompletes from
> `/categories`, Location autocompletes areas from `/locations/search` (pick → fills pincode),
> new Pincode field autofills location via `/locations/pincode` (two-way); pincode folded into
> the search location string. Autocomplete CSS added. Verified: `node --check` all 17 JS, a
> fake-DOM autocomplete Node test (render/keyboard/mousedown/min-chars), and a full stub-DOM
> panel boot. Live typing/autofill = user's load-unpacked check (needs server restart + reload).
> **F1+F2 fully done (backend + UI).** Next: **M2.5 (F3 multi-area coverage — domain + runner)**.

---

## 1. Why — the goal

v1 (Steps 1–6) finds leads by **one category + one free-text location**, and each
Google Maps search is capped by Maps' own end-of-list (~50–60 results). Milestone 2
adds **precise targeting** and **wider coverage**:

- **F1 — Category autocomplete:** type the start of a category → pick from a
  suggestion list (correct, fast, no typos).
- **F2 — India pincode / area targeting:** search a precise locality; enter a
  pincode → its area/city fills in, or type an area → its pincode appears.
- **F3 — Multi-area coverage:** beat the ~55 single-search ceiling by searching
  many areas and **merging + de-duplicating** into one result set (150+ possible).

## 2. Locked decisions (approved 2026-07-22 — do not relitigate)

| # | Decision | Choice |
|---|---|---|
| D1 | Autocomplete content | **Curated CATEGORY list, offline** (not global businesses — no such dataset can be bundled locally; that needs a paid Google API, which breaks the scraping/free/local model) |
| D2 | Pincode data scope | **India only**, India Post directory, bundled offline |
| D3 | Coverage strategy | **Multi-area search + merge/dedup** (the real fix; single-query 100 is impossible because Maps ends its list ~55) |

## 3. Context — the Google Maps ceiling (why F3 exists)

Verified in code: the Maps provider stops on Google's **"You've reached the end of
the list"** marker (`END_SENTINEL = span.HlvSq`). For "dentist Jaipur" Maps itself
only surfaces ~54–59 and then ends the feed — so no single search can return 100.
The variability (59, then 54) is normal Maps fluctuation. The only way to more real
leads is **many narrower searches, merged** — which F2 (areas/pincodes) enables and
F3 (multi-area) executes. The existing cross-run fingerprint dedup + `job_leads`
association already make merge/dedup natural.

> Note: the "bump scroll limits" band-aid was **not** chosen — we go straight to
> the real multi-area fix.

## 4. Feature designs

### F1 — Category autocomplete

- **Data:** a curated list of common lead-gen categories (dentist, dental clinic,
  restaurant, cafe, gym, plumber, salon, real-estate agent, …) — a few hundred
  entries, hand-maintained, plain data.
- **Backend:** `GET /categories?q=<prefix>` returns matching categories (served
  from a bundled data file — single source of truth, curated server-side). Small,
  offline, no scraping.
- **Extension:** an autocomplete dropdown on the Category field (type → suggestions
  → pick). Reuses the form; the client fetches once and filters locally.
- **Layer fit:** data + query on the backend, thin UI on the extension — matches
  the existing architecture (`ui → api → core`).

### F2 — India pincode / area targeting

- **Data:** the India Post **All-India Pincode Directory** (public, free), trimmed
  to `pincode, area (office name), district, state` (~155k rows, a few MB). Loaded
  into a new indexed SQLite table `locations` via a **seed migration** (indexes on
  `pincode` and on `area` for prefix search).
- **Backend endpoints:**
  - `GET /locations/pincode/{pincode}` → the area(s)/district/state for a pincode.
  - `GET /locations/search?q=<area prefix>` → matching areas with their pincodes
    (autocomplete + the reverse lookup).
- **Extension:** the search form gains a **pincode field** and an **area field**
  with two-way autofill: enter a pincode → area/city fills; type an area → suggest
  matches and fill the pincode. The chosen locality becomes the Maps search
  location (e.g. "dentist Malviya Nagar Jaipur 302017").
- **Domain:** the leads' `city`/`address` already exist; this adds a *location
  catalogue*, a read-only reference table — it does not change the `Lead` entity.

### F3 — Multi-area coverage

- **Two modes (both from the requirement):**
  1. **Specific area/pincode** — search just that locality (uses F2).
  2. **Whole city** — expand a city into its areas/pincodes (from F2's `locations`)
     and search each, then merge.
- **Backend (recommended):** a **multi-location search job** — the domain
  `SearchQuery` (or a new `MultiSearchQuery`) carries a category + a list of
  locations; the existing `SearchRunner` iterates them **serially**, streaming each
  area's leads through the **existing fingerprint dedup + `job_leads`** into **one
  job_id**, with `leads_found` accumulating across areas. This reuses the whole v1
  pipeline — no client-side merging.
- **Extension:** choose "Whole city" vs "Specific area(s)"; the status view shows
  per-area progress (e.g. "Area 3 of 20 · 88 leads"). Results + CSV are the merged,
  deduped set (Module 6.5 UI unchanged).
- **Guardrail:** whole-city expansion can be many scrapes (Jaipur ≈ 50+ pincodes) —
  so a **configurable cap** (max areas per campaign, max total time) prevents a
  runaway multi-hour scrape.

## 5. Open decisions to confirm at approval

| # | Decision | My recommendation |
|---|---|---|
| Da | Category list: backend `GET /categories` vs bundled inside the extension | **Backend** — single curated source, matches architecture (extension stays thin). |
| Db | Pincode dataset sourcing: I fetch the India Post CSV (public, data.gov.in) during F2, or **you provide** the CSV file | I'll **attempt the fetch**; if the environment blocks it, you drop the CSV in and I load it. Confirm you're OK with that. |
| Dc | Whole-city expansion cap (safety for long scrapes) | Configurable: default **max 15 areas** and **max ~20 min** per campaign, tunable in config. Confirm the default. |
| Dd | Multi-area orchestration: backend one-job (recommended) vs extension submits many | **Backend one-job** — reuses runner + dedup + job_leads; extension stays simple. |

## 6. Proposed build order (one module per response)

Backend-first where data/domain is involved, then the extension UI on top:

| M | Feature | Deliverable |
|---|---|---|
| **M2.1** | F2-data | Source + trim the India Post dataset → `locations` table + seed migration + a `LocationRepository` (pincode lookup, area prefix search) + tests |
| **M2.2** | F2-api | `GET /locations/pincode/{pincode}` + `GET /locations/search?q=` + schemas + tests |
| **M2.3** | F1 | `GET /categories?q=` (bundled category data) + tests |
| **M2.4** | F1+F2-ext | Extension: category autocomplete + pincode/area autofill in the search form |
| **M2.5** | F3-domain+runner | Multi-location search: domain type + runner iteration + accumulate/dedup into one job (+ whole-city expansion from `locations`, with the cap) + tests |
| **M2.6** | F3-api+ext | API for a multi-area / whole-city search + extension UX (mode toggle, per-area progress) + e2e |

Then **Step 7 — Tests + Docs** as the finale (now covering v2 too).

## 7. Scope guardrails (unchanged ethos)

Still **local-first, scraping-only, no paid APIs, India-focused, single user**. Not
building: global business autocomplete, non-India postal data, a CRM, email sending.
If a feature turns out to genuinely need something the current design can't do, we
stop and design it — no client-side hacks.

## 8. Definition of done (milestone)

- All 6 modules delivered, complete + verified (backend: pytest + lint; extension:
  `node --check` + Node harness + manual load-unpacked).
- The extension can: autocomplete a category; target by pincode/area with two-way
  autofill; and run a **whole-city multi-area** search that returns a merged, deduped
  lead set noticeably larger than a single search — exported as one CSV.
- HANDOFF.md + memory updated; then Step 7 documents the final product.
```
