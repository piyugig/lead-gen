# Deployment Guide — Lead Generator backend

How to run the backend as a self-hosted Docker service. This is the API the Chrome
extension talks to. One container serves many users (multi-tenant).

> **Status (Phase 1 of Milestone 6).** This phase makes the backend deployable. It
> does **not yet** include login or subscription checks — those arrive in the next
> phases (NQD OAuth, then subscription enforcement). **Until then, do not expose the
> port to the public internet.** Keep it bound to `127.0.0.1` (the default in
> `docker-compose.yml`) and/or behind a firewall or VPN while you build out auth.

---

## 1. Prerequisites

- A Linux server (your Docker host) with **Docker Engine 24+** and the **Docker
  Compose plugin** (`docker compose version`).
- ~2 GB free disk (the image bundles Chromium for the opt-in Google Maps provider).
- Outbound internet from the server (OpenStreetMap / Nominatim / Overpass, and the
  websites the enricher visits).

## 2. Quick start

From the project root (the directory with this file and the `Dockerfile`).

Before the first start, create a `.env` file next to `docker-compose.yml` with a
token-signing secret (compose refuses to start without one). `.env` is git-ignored;
never commit it.

```bash
echo "LG_AUTH__MOCK_SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" >> .env
```

On Windows (PowerShell):

```powershell
Add-Content -Encoding ascii .env "LG_AUTH__MOCK_SECRET=$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
```

Or open `.env` in an editor and add `LG_AUTH__MOCK_SECRET=` followed by 32+ random
characters.

Outside Docker (k8s, a bare `uvicorn`), the app itself refuses to start when auth
is on in `mock` mode and the secret is still the one committed in
`config/default.yaml`.

Then build and start:

```bash
docker compose up -d --build
```

That single command:

1. builds the image (installs the backend + Chromium),
2. on first start, **migrates the database and seeds** the India + USA locality
   catalogues with coordinates (~200k rows; idempotent — skipped on later starts),
3. starts the API on port **8000**.

First build takes a few minutes (Chromium download); first start takes ~30–60 s to
seed. Check progress with `docker compose logs -f backend`.

## 3. Verify

```bash
curl -s http://127.0.0.1:8000/api/v1/health        # -> {"status":"healthy",...}
curl -s http://127.0.0.1:8000/api/v1/providers     # -> {"providers":["open_street_map","google_maps"]}
```

A quick end-to-end check (OpenStreetMap, browser-free):

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/search \
  -H 'Content-Type: application/json' \
  -d '{"category":"restaurant","location":"Brooklyn","country_code":"1","providers":["open_street_map"],"max_results":50}'
# -> {"job_id":"...","status":"pending"}   then poll GET /api/v1/search/{job_id}
```

## 4. Configuration

Config layers, lowest to highest precedence: `config/default.yaml` →
`config/production.yaml` → **environment variables**. Override with env vars named
`LG_<SECTION>__<KEY>` (double underscore). The important ones (set in
`docker-compose.yml`):

| Variable | Default here | Purpose |
|---|---|---|
| `LG_APP__ENVIRONMENT` | `production` | JSON logs, docs disabled |
| `LG_SERVER__HOST` | `0.0.0.0` | Bind inside the container |
| `LG_SERVER__PORT` | `8000` | API port |
| `LG_ALLOW_PUBLIC_BIND` | `1` | Acknowledges the app's guard against a `0.0.0.0` bind without auth. Safe **only** because host exposure is controlled by the Compose `127.0.0.1:8000` mapping + your firewall — not by this flag. Keep the service private until auth lands. |
| `LG_SCRAPING__LAUNCH_ARGS` | (list, incl. `--no-sandbox`) | Chromium flags for running in a container |

CORS already accepts any `chrome-extension://…` origin (see
`config/default.yaml` → `server.cors_origin_regex`), so the extension needs no
extra config here.

Secrets (NQD OAuth client, entitlement keys — later phases) will be added as env
vars; put them in a Compose env file, never in the image.

### 4.1 Outbound proxy (recommended for a hosted deployment)

A hosted container sends every request from one server IP — the exact signal
Google's anti-bot systems key on, which is why a shared instance gets blocked far
sooner than a laptop does. Route scraping traffic through a proxy (or a rotating
proxy endpoint) to spread that load:

| Variable | Default | Purpose |
|---|---|---|
| `LG_PROXY__ENABLED` | `false` | Master switch. On **requires** a server, or startup fails loudly — going direct while you believe you are proxied is the worst outcome. |
| `LG_PROXY__SERVER` | *(empty)* | Endpoint **without credentials**, e.g. `http://gateway.provider.example:8000`. `http`/`https` only — Chromium cannot authenticate a SOCKS proxy, so `socks5://` is rejected at config load rather than mid-scrape. |
| `LG_PROXY__USERNAME` | *(empty)* | Proxy user. Kept separate from the URL because that is the form Playwright takes; percent-encoded automatically for the HTTP clients. |
| `LG_PROXY__PASSWORD` | *(empty)* | Proxy password. Put it in a Compose env file — never in the image or a committed YAML. It is never written to a log. |
| `LG_PROXY__USE_FOR_BROWSER` | `true` | Proxy the Google Maps browser traffic (the ban risk). |
| `LG_PROXY__USE_FOR_ENRICHMENT` | `true` | Proxy the website fetches that harvest emails/socials. |
| `LG_PROXY__USE_FOR_OPENSTREETMAP` | `false` | Off deliberately: Nominatim and Overpass are free community endpoints whose usage policy wants a stable, identifiable caller, and shared proxy addresses are frequently already blocked there. |

Verify it took effect: `GET /api/v1/health` reports `browser.proxy: "on"`, and the
startup log line `Container started.` carries a `proxy` field naming the endpoint
and the scopes (never the password).

### 4.2 Job scheduling & fairness (multi-tenant)

Searches do not run on request threads: they are queued and dispatched by the
in-process runner. Jobs are held in **one FIFO queue per owner**, served
**round-robin**, so one tenant's backlog can never push another's job behind it —
which matters because a single expanding search may legitimately run for the full
`max_area_time_budget_s` (30 minutes) below.

| Variable | Default | Purpose |
|---|---|---|
| `LG_JOBS__MAX_CONCURRENT_JOBS` | `3` | Jobs executing at once across **all** tenants. The global ceiling; it always wins over the per-owner cap. Raise it for more tenants, but note each running job adds SQLite write pressure and memory. |
| `LG_JOBS__MAX_CONCURRENT_JOBS_PER_OWNER` | `1` | How many of those slots **one** tenant may hold. At `1` a single tenant cannot fill the pool, and a single-user install behaves exactly as it did before fair scheduling. |
| `LG_JOBS__BROWSER_SCRAPE_CONCURRENCY` | `1` | Browser-driven scrapes (Google Maps) running at once, across all jobs. **Keep at 1 unless a proxy pool is configured** (§4.1): parallel Chromium sweeps from one IP are the fastest route to a block, and each costs real memory. |
| `LG_JOBS__BROWSERLESS_SCRAPE_CONCURRENCY` | `3` | The same for HTTP-only providers (OpenStreetMap via Nominatim/Overpass). Wider because the constraint there is the free endpoint's politeness policy, not this server's resources. |
| `LG_JOBS__GLOBAL_ENRICHMENT_CONCURRENCY` | `10` | Website fetches (email/socials harvesting) in flight across **all** jobs. Stops parallel jobs from multiplying `lead_enrichment_concurrency` into something that behaves like a crawler. |
| `LG_JOBS__LEAD_ENRICHMENT_CONCURRENCY` | `5` | Website fetches in flight **within** one job. The global cap above is the real limit when several jobs run. |
| `LG_JOBS__MAX_AREA_TIME_BUDGET_S` | `1800.0` | Hard wall-clock stop for one auto-expanding search (~30 min). On reaching it the job stops opening new areas and finishes `PARTIAL` — it never runs forever. (A sweep that found no lead at all can end `FAILED` instead; see the note below this table.) |
| `LG_JOBS__MAX_EXPANSION_AREAS` | `300` | Second backstop: localities one expanding search may sweep. Reaching it also finishes `PARTIAL` (with the same no-lead exception). |
| `LG_JOBS__MAX_EXPANSION_RADIUS_KM` | `60.0` | How far expansion reaches into neighbouring districts once the origin's own city is exhausted. 60 km spans a metro and its satellite towns. |

An area that errors or is walled is skipped and the sweep goes on, so a limit or
a skipped area normally ends the job `PARTIAL`. The exception is a sweep that
found **no lead at all**: it ends `FAILED`, with the same error code a
single-area search would give, when no provider got through in any area (no
leads and no clean "nothing here") and at least one of them failed or hit a
CAPTCHA/block, or when every provider was walled out by a CAPTCHA or a block. A
client scrape that nobody ran (side panel closed), on its own, still ends
`PARTIAL`.

Two of these interact with storage, and the default reflects it:

| Variable | Default | Purpose |
|---|---|---|
| `LG_DATABASE__BUSY_TIMEOUT_MS` | `15000` | How long a writer waits on a locked database before erroring. SQLite admits **one writer at a time**, and parallel jobs each run enrichment workers that upsert leads plus a progress ticker. A lead whose upsert errors is logged and dropped, so this budget is what keeps parallel jobs lossless — do not lower it while `max_concurrent_jobs > 1`. |
| `LG_DATABASE__ENABLE_WAL` | `true` | Write-Ahead Logging, which lets `/results` and status polls read while jobs write. Leave it on. |

Verify what is live: the startup log line `Search runner started.` carries the
five concurrency knobs (`max_concurrent_jobs`, `max_concurrent_jobs_per_owner`,
`browser_scrapes`, `browserless_scrapes`, `enrichment_budget`), so the values
actually in force can be read from the log rather than inferred from which config
layer won. The expansion bounds are not logged there; they are echoed per job in
its `PARTIAL` message when one of them is what stopped the sweep.

### 4.3 Where Google scraping runs (the single-IP decision)

This is the most consequential setting in a hosted deployment. Everything else
tunes how the service behaves; this decides whether it keeps working as it grows.

A container sends every tenant's Google traffic from **one** address. That is
exactly what anti-bot systems key on, and the failure is not gradual: when it
trips, every user's searches stop at once. §4.1's proxy is one answer; this is the
other, and it costs nothing.

| Variable | Default | Purpose |
|---|---|---|
| `LG_CLIENT_SCRAPE__GOOGLE_EXECUTION` | `server` | `server`: this backend scrapes Google itself, from its own IP. `client`: each user's extension scrapes in their own browser and posts the results back. **Mutually exclusive** — in `client` mode the server-side Google provider is not registered, so it cannot be selected by accident. |
| `LG_CLIENT_SCRAPE__CLAIM_TIMEOUT_S` | `60.0` | How long a published task waits for a browser to take it. Exceeding it means nobody is listening — usually the side panel is closed. If that was the only provider, the job finishes `PARTIAL` saying so; if another provider failed or was blocked and nothing got through, the job finishes `FAILED` with that provider's error code, and the message still names the closed panel. |
| `LG_CLIENT_SCRAPE__IDLE_TIMEOUT_S` | `120.0` | How long a claimed task may go silent before it is presumed dead. Must exceed the slowest single page a client will scrape, or a working scrape is declared dead mid-run. |
| `LG_CLIENT_SCRAPE__MAX_BATCH_SIZE` | `100` | Records one delivery may carry. |
| `LG_CLIENT_SCRAPE__MAX_RECORDS_MULTIPLIER` | `3.0` | Ceiling on a task's total records, as a multiple of the search's own `max_results`. Above 1 because deduplication happens after delivery. |
| `LG_CLIENT_SCRAPE__MAX_TEXT_LENGTH` | `500` | Longest accepted string in any delivered field. |
| `LG_CLIENT_SCRAPE__BATCH_PER_MINUTE` / `..._BURST` | `120.0` / `40` | Per-user delivery rate. Separate from the submission limit because one real scrape posts many batches. |

**What changes for the user in `client` mode.** A search opens a background tab on
the map site, scrolls it, and closes it. The extension asks for consent once,
first, stating that the scrape runs in their own signed-in session and that rate
limiting therefore lands on their Google account. Closing the side panel pauses
the scrape — the task's lease then lapses and the job finishes `PARTIAL`, keeping
every lead delivered so far.

**Client deliveries are untrusted input.** Anyone holding a valid token can
imitate the extension, so the ingest endpoints reject unknown fields, cap every
string and collection, refuse a delivery past the record ceiling, and never let a
caller name its own `source`. The limits above are those defences' dials — lower
them freely, and do not raise them without a reason.

**Single-process state.** Open tasks live in memory, like the rate limiter's
buckets. A second backend instance would not see them, so running more than one
replica needs shared state (Redis) in both places first.

**Deploy with a `Recreate` strategy, never a rolling update.** At startup the
service closes every job still marked `PENDING`/`RUNNING`, because its job queue
lives in memory and a restart orphans them. If the new pod starts while the old
one is still running (a rolling update with `maxSurge`), it closes jobs that are
in fact still running. The start, progress, final and recovery writes are all
conditional on the job's stored status, so neither pod can reopen or overwrite a
job the other closed, but the user still sees it end `FAILED` or `PARTIAL`
early. On Kubernetes, set `spec.strategy.type: Recreate` with `replicas: 1`.

#### Verifying it took effect

Three checks, in increasing strength. The first two can be done from the server
alone; the third is the one that actually proves the point, and it needs two real
browsers.

**1. The right provider is registered.** `GET /api/v1/providers` lists
`google_maps_client` and **not** `google_maps`.

**2. The server itself fetches nothing.** Run a search and watch
`GET /api/v1/health`: the `browser` component must stay `state: idle` throughout.
The server's Chromium launches lazily on its first scrape, so an idle browser
after a completed search means the server never fetched anything — the work
happened somewhere else. Confirm at the process level too: no browser process
should appear as a child of the backend.

**3. The requests carry each user's own address.** This is the claim the whole
mode exists for, and it can only be shown with two machines on two connections:

1. Sign in on machine A and machine B as different users.
2. Have each run a search with the client provider, panel open.
3. On each machine, look at what the map site saw. The simplest honest check is to
   visit an address-reporting page in the *same* browser and confirm it reports
   that machine's public IP, then confirm the scrape tab is in that same browser
   profile — the request necessarily shares its address.
4. Confirm from the server that both jobs completed with leads while check 2 above
   held: the leads exist, and the server never opened a browser to get them.

If a user reports rate limiting, it will be their own account and their own
address — by design, and disclosed to them before their first search.

### 4.4 Google Places API provider (fast, browser-free Google data)

`google_places` gets Google's business data from the official Places API (New)
rather than a rendered Maps page. It needs no Chromium, takes about a second per
area and is never shown a CAPTCHA. It is off until you turn it on and set a key.

1. In Google Cloud, create a project, turn billing on and enable **Places API (New)**.
2. Create an API key and restrict it to *Places API (New)* (and to your server IP).
3. Set **both** `ENABLED` and `API_KEY` below in the backend's environment (for
   Docker, in `.env`; both compose files pass all four variables through), never
   in a committed file. The key alone does not turn the provider on. Under Docker
   the compose files always set these four, with the defaults shown, so a
   `google_places` entry in `config/*.yaml` has no effect there: change them in
   `.env`.

| Variable | Default | Meaning |
|---|---|---|
| `LG_GOOGLE_PLACES__ENABLED` | `false` | Registers the `google_places` provider. Startup fails if this is on and the key is empty. |
| `LG_GOOGLE_PLACES__API_KEY` | empty | The API key. |
| `LG_GOOGLE_PLACES__MAX_REQUESTS_PER_DAY` | `31` | Cap on API requests per UTC day across all jobs (0 = no cap). Counted in memory, so a restart resets it. |
| `LG_GOOGLE_PLACES__MAX_PAGES` | `3` | Pages per query, 20 places each. Google stops at 60 places. |

**Cost.** Each request asks for phone and website, so Google bills it at the
*Text Search Enterprise* SKU, which includes 1,000 free requests a month. One area
costs 1–3 requests. The default daily cap of 31 keeps a month inside the free tier
(31 × 31 = 961), as long as the backend is not restarted: the count is in memory,
so each restart grants that day a fresh 31. A request that never reached Google,
or that Google answered with 429 or a 5xx, is not counted.
An expanding search over many areas spends the cap quickly; raise it once you have
checked the current price on Google's pricing page. When the cap or a key problem
stops the provider, an expanding search keeps going with its other providers and
the job ends `PARTIAL` with the reason (or `COMPLETED`, still naming the blocked
provider, if the others reach the requested count). If it stops every provider
before a single lead is found, as a revoked key does on a Places-only search, the
job ends `FAILED` with error code `BLOCKED_BY_TARGET`.

Verify: `GET /api/v1/providers` lists `google_places`. Then search with
`"providers":["google_places"]`.

## 5. Data & persistence

State lives in the named volume `leadgen-data` mounted at `/app/data`:

- `leads.db` — the SQLite database (WAL mode),
- `logs/`, `exports/`.

It survives `docker compose down` and rebuilds. To wipe and reseed, remove the
volume: `docker compose down -v` (this deletes all leads and jobs).

## 6. Public access & TLS (recommended)

There is no TLS in the container. For remote access put a reverse proxy
(Caddy, nginx, Traefik) in front to terminate HTTPS, and point it at
`127.0.0.1:8000`. Example (Caddy):

```
api.your-domain.com {
    reverse_proxy 127.0.0.1:8000
}
```

Then the extension is configured to call `https://api.your-domain.com`.
**Do this only once authentication is in place** (later phases).

## 7. Updating

```bash
git pull                       # or copy the new source
docker compose up -d --build   # rebuild + restart; the volume (data) is kept
```

A checkout from before `LG_AUTH__MOCK_SECRET` became mandatory will not start
until `.env` has one; add it as in section 2.

Database migrations run automatically on start.

## 8. Troubleshooting

- **`docker compose logs -f backend`** is the first stop.
- **Seeding slow on first boot** — normal (~200k rows); it is skipped thereafter.
- **Google Maps searches fail / get blocked** — expected from a single server IP;
  use `open_street_map` (the default). Per-user rate limiting and optional proxy
  support for Google arrive in a later phase.
- **Health shows `unhealthy`** — inspect logs; a failed migration or a missing
  writable volume are the usual causes.
