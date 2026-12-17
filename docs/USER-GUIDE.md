# User Guide

How to run Lead Generator and use it to collect business leads. This is the
task-oriented companion to [`ARCHITECTURE.md`](ARCHITECTURE.md) (the design
record) and the root [`README.md`](../README.md) (the overview).

Lead Generator has two parts that run together:

1. **The backend** — a FastAPI service you start from PowerShell.
2. **The extension** — a Chrome side panel you load once and drive from.

By default both run on your own machine and nothing leaves it. The backend can
also be put on a server so several people share one, which is what
[`../DEPLOYMENT.md`](../DEPLOYMENT.md) covers — see §6 for pointing the extension
at a backend that is not on this computer.

---

## 1. Setup and first run

Do these once. All commands run from the project root (`D:\Lead Generator`) in
PowerShell.

### 1.1 Install the backend

```powershell
.\scripts\setup.ps1
```

This locates Python 3.13, creates `.venv`, installs the backend in editable mode
with its dev tools, and creates `.env` from `.env.example`. It is safe to re-run;
use `-Force` to rebuild the virtual environment from scratch.

If Python 3.13 is missing, `setup.ps1` tells you and stops. Install it with
`winget install Python.Python.3.13`, then re-run.

### 1.2 Seed the pincode / area catalogue

```powershell
.\scripts\seed_locations.ps1
```

This loads the bundled India + USA locality catalogues (with coordinates) into
the database so the extension can autocomplete cities/areas, look up pincodes, and
so auto-expansion can rank nearby areas by distance. It is idempotent — it skips
if the table is already populated. Use `-Force` to wipe and reload.

Without this step the app still runs, but city/area autocomplete and
auto-expansion have nothing to draw on.

### 1.3 Start the backend

```powershell
.\scripts\run.ps1
```

The backend starts on `http://127.0.0.1:8000` (host, port, and auto-reload all
come from `config/default.yaml`). Leave this window open — the extension talks to
it. Stop it with `Ctrl+C`.

Quick checks in a browser:

- API docs: http://127.0.0.1:8000/docs
- Health: http://127.0.0.1:8000/api/v1/health

### 1.4 Load the extension in Chrome

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (toggle, top right).
3. Click **Load unpacked**.
4. Select the `extension/` folder in this project.
5. Click the Lead Generator icon in the toolbar to open the **side panel**.

The panel header shows a coloured connection dot. When it is **green** ("Backend
healthy"), you are ready to search.

---

## 2. Doing a search

In the side panel:

1. **Category** — start typing (e.g. `dentist`). Suggestions come from the
   backend's curated catalogue. You can type a category that is not in the list;
   the suggestions are a convenience, not a restriction.
2. **Location** — type a city (e.g. `New York`) or an area (e.g. `Malviya Nagar`).
   Suggestions show whole cities and specific areas together: picking a **city**
   sets the location to that city; picking an **area** sets `Area, District` and
   fills the pincode for you. This location is the **origin** the search expands
   outward from.
3. **Pincode** (optional) — type a 5-digit US ZIP or 6-digit India pincode. As
   soon as the last digit is entered, the Location field is autofilled from that
   pincode's area. If you leave Location empty and give only a valid pincode, the
   search runs on the pincode alone.
4. **Max results** (optional) — a whole number. This is the **target** the search
   grows toward (see [section 3](#3-getting-lots-of-leads-auto-expansion)). Leave
   it blank for the server default; there is no hard ceiling.
5. **Provider** — choose `google_maps` or `open_street_map` (see
   [section 4](#4-providers-compared)). The dropdown only lists providers the
   backend has registered.
6. **Search only this exact location** (checkbox, optional) — leave it **off**
   (the default) and the search expands across nearby areas until it reaches Max
   results; tick it to scrape only the one location you gave.
7. Click **Search**.

The panel switches to a live status card. The form remembers your last query, so
reopening the panel pre-fills it.

---

## 3. Getting lots of leads (auto-expansion)

Google Maps ends a single query's list at roughly **100–120 places**, no matter
how high you set Max results. That is a limit of the source, not the tool. If you
search "dentist" in a big city and get ~100 results from one query, this is why.

The way past it is **auto-expansion**, which is **on by default**. You do not tick
anything — you just set **Max results** to the number you want.

**What it does:** the backend takes your Location as an origin, then keeps scraping
the **nearest localities** and **merging and deduplicating** their leads into one
job until it reaches your target. Coverage is **city-first**: it exhausts the
origin's own city before spilling into neighbouring towns/cities. A business found
in two adjacent areas is counted once.

**When it stops** — whichever comes first (`config/default.yaml`, section `jobs`):

- it reaches **Max results** → **COMPLETED**;
- it runs out of nearby areas to search → **COMPLETED** (there simply were no more
  businesses to find);
- it hits the wall-clock safety stop `max_area_time_budget_s` (default **1800s /
  30 min**) or the area ceiling `max_expansion_areas` (default **300**) → **PARTIAL**,
  with a note like "Found N of M requested leads before the time budget was reached".

An area that errors or is blocked is skipped and the search goes on; if some
areas were skipped before the target was met, the job ends **PARTIAL**.

The exception is a search that found **no lead at all**. It ends **FAILED**, with
the same error code a single-spot search would give, when no provider got through
in any area and at least one of them failed or was blocked (a CAPTCHA, a refused
API key), or when every provider was blocked. A browser search that never started
because the side panel was closed, on its own, still ends **PARTIAL**.

**To search only one spot** (a single neighbourhood, no expansion), tick
**Search only this exact location**. Then Max results just caps that one query
(Google Maps still tops out near ~100).

> **Tip.** For high-volume categories in a metro (e.g. IT companies in New York),
> set Country appropriately, give the city as the Location, set Max results high
> (say 1000), and leave the checkbox off. The status card shows an "Expanding
> search" tag and the count climbs well past a single query as it fans across the
> metro.

---

## 4. Providers compared

You pick one provider per search.

| | **Google Maps** (`google_maps`) | **OpenStreetMap** (`open_street_map`) |
|---|---|---|
| How it works | Headless Chromium scrapes the Maps results feed | HTTP + JSON: Nominatim geocodes the location, Overpass returns POIs in that area |
| Coverage | High for consumer businesses | Varies by area; strong where OSM is well-mapped |
| Email in the source | Rarely on Maps itself | Never in OSM data |
| How email is found | The enricher visits each lead's website and extracts contact emails | Same — and OSM often lists a `website`, which the enricher then mines |
| Anti-bot | Yes; one query lists ~100 places (auto-expansion covers more) | None |
| Legality | Contrary to Google's Terms of Service | Free, openly licensed, no anti-bot terms |
| Speed | Slower (a real browser) | Faster (plain HTTP) |

A good rule of thumb: use **OpenStreetMap** first — it is free, fast, and
uncontested — and fall back to **Google Maps** when you need more volume. Either
way, auto-expansion fans the search across nearby areas, and leads with a website
get email enrichment.

### "Google Maps (in your browser)"

Some installations offer `google_maps_client` instead of `google_maps`. It finds
exactly the same businesses; the difference is **who does the fetching**.

With plain `google_maps`, the server fetches. On a shared server that means every
customer's searches come from one address, which Google eventually blocks — and
when it does, it stops working for everybody at once.

With `google_maps_client`, **your own browser** fetches. What you will notice:

- A tab opens on the map site, scrolls itself, and closes when the search moves
  on. It opens in the background; you do not have to watch it.
- **If Google shows a CAPTCHA, you can solve it.** Switch to that tab, complete
  the check, and the search carries on. A server-side scrape cannot do this — the
  search just stops there with whatever it had.
- **Keep the side panel open.** The panel is what drives the search, so closing it
  pauses the work. The search then finishes as `PARTIAL` and keeps every lead
  found up to that point; run it again to continue.
- The first time you use it, you are asked to confirm you understand one thing:
  the searching happens while you are signed in to your own Google account, so
  very large or very frequent searches can get **your account** rate-limited, the
  same way browsing that fast by hand would. If you would rather not, use
  OpenStreetMap — it is fetched by the server and never touches your browser or
  your accounts.

**Why JustDial isn't offered.** A feasibility spike found JustDial behind Akamai
Bot Manager: plain HTTP gets an empty HTML shell, and a stealth browser hits
protocol errors. No provider could be built reliably, so it is not offered. Full
findings: [`JUSTDIAL-SPIKE.md`](JUSTDIAL-SPIKE.md).

---

## 5. Progress, results, and export

### Watching progress

After you submit, the status card shows the job's state (`pending` → `running` →
a terminal state), a live leads-found count, elapsed time, and any message from
the backend. An expanding job shows an "Expanding search" tag. The panel polls
the backend every couple of seconds; you can close and reopen it and it
re-attaches to the running job.

Terminal states:

- **completed** — the search finished normally.
- **partial** — kept everything found, but stopped early (a block, an error, or
  the expansion time/area budget). Partial results are still real results.
- **failed** — the search could not run; the card shows an error code and message.
- **cancelled** — you cancelled it.

### Cancelling

While a job is pending or running, click **Cancel**. Cancellation is
cooperative: the job stops between leads (not mid-enrichment) and finalises as
**cancelled** shortly after, keeping whatever it had already found.

### Viewing results

When the job reaches a terminal state, the results load below the status card —
one card per lead with its name, phone, address, website, and any emails found,
plus a lead-status chip. If a search found nothing, you get an empty-state note.

### Exporting to Excel

Click **Export Excel** to download the leads as an `.xlsx` workbook (named
`search-<job_id>.xlsx`). Phone numbers, pincodes, and source references are
written as **text cells**, so Excel will not turn `+911412345678` into scientific
notation. The button is disabled when there are zero results.

---

## 6. Using the extension from another computer

By default the extension talks to `http://127.0.0.1:8000` — the backend on the
same machine. To run the backend on one machine and the extension on another
(a second PC, a colleague, a customer), the backend needs to be reachable over
the internet with **https**, and the extension needs to be told where it is.

### Why not just use the local network address

Two reasons the extension refuses a plain `http://192.168.…` address:

- Anyone else on that network would only reach it while on that network — which
  is nobody, once a real user is involved.
- Every request carries your sign-in token. Over plain `http` that token is
  readable by anything between the two machines.

So the answer is the same for testing and for production: give the backend an
**https address**.

### The quick way: a tunnel (free, no server, no router changes)

A tunnel runs a small program next to your backend that dials *out* to a public
service and hands you an https address. It works behind a home connection with no
public IP, and — importantly — it does **not** require exposing any port: the
tunnel reaches your backend on `127.0.0.1`, exactly where it already listens.

1. Put a signing secret in `.env` (in the project root): `LG_AUTH__MOCK_SECRET=`
   followed by 32+ random characters (see DEPLOYMENT.md section 2). This holds with
   or without Docker: compose refuses to start without one, and once auth is on
   (step 2) the backend itself refuses to start with the secret committed in
   `config/default.yaml`, including under `scripts\run.ps1`.
2. **Turn authentication on.** The moment the backend is reachable from the
   internet, an open one means anyone who finds the address can read every lead in
   it. Set `LG_AUTH__ENABLED=true` and start the backend (`scripts\run.ps1`, or
   `docker compose up -d`). This is a requirement, not advice.
3. Run a tunnel pointed at `http://127.0.0.1:8000`. It prints an https address.
4. On the other computer: install the extension, open the side panel, open
   **Settings**, paste that https address, and press Save.
5. Chrome asks whether the extension may access that address. Allow it — the
   extension is asking for that one address and nothing else.
6. Sign in with a token minted by `scripts\mint_dev_token.py --email you@example.com`.
   It signs with the secret from `.env`. If the backend runs elsewhere (a
   container, another machine), pass that backend's secret with
   `--secret <the LG_AUTH__MOCK_SECRET value>`, or the token will be rejected.

The address a free tunnel gives you usually changes each time you restart it; put
the new one into Settings again. A permanent address is what a real deployment is
for.

### The real way: a server with a domain

For anything beyond testing, run the backend where it can keep an address:

- `docker compose up -d --build` on a server (see [`../DEPLOYMENT.md`](../DEPLOYMENT.md)),
- a domain pointed at it, with TLS in front,
- `LG_AUTH__ENABLED=true`,
- users enter that one https address once and never think about it again.

### If Chrome refuses the address

- **"A backend on another machine must use https"** — the address must start with
  `https://`. Plain `http://` is only accepted for `localhost` and `127.0.0.1`.
- **"Chrome did not grant access"** — the permission prompt was dismissed or
  denied. Press Save again and allow it; nothing is saved until access is granted,
  so the previous backend is still in effect.

---

## 7. Troubleshooting

### The health dot is red / "Backend unreachable"

The extension can't reach the backend. Check:

- The backend is running (`.\scripts\run.ps1`) and its window shows no error.
- It is on the expected URL. The default is `http://127.0.0.1:8000`.

The dot has three states: **green** (healthy), **amber** (degraded — e.g. the
export directory is broken but scraping still works), **red** (unhealthy or
unreachable). Search is disabled while the backend is not serving.

### Pointing at a different backend URL

If you run the backend on another port, open the panel's **settings** section and
edit the backend URL. Saving re-checks health immediately.

`http://` is accepted for `127.0.0.1` and `localhost` only. A backend on any other
machine must be `https://`, because every request carries your sign-in token — see
§6 for how to give it an https address.

### I changed backend code and nothing updated

The dev server serves the code it started with. After changing backend code:

1. Restart the backend (`Ctrl+C`, then `.\scripts\run.ps1` again).
2. Reload the extension at `chrome://extensions` (the reload icon on its card) so
   it picks up any extension changes and reconnects.

This restart-and-reload is also the step to run after enabling a new provider or
changing config.

### Autocomplete / auto-expansion finds nothing

The city/area catalogue may not be seeded. Run
`.\scripts\seed_locations.ps1` (from the project root), then try again.

### A single-location search stops at ~100 results

That is Google Maps' single-query list limit, not a cap in the tool. Leave
**Search only this exact location** unticked so the search auto-expands across
nearby areas until it reaches Max results (see
[section 3](#3-getting-lots-of-leads-auto-expansion)).
