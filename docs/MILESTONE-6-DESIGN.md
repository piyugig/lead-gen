# Milestone 6 — Productionization & Subscription Distribution (DESIGN — awaiting approval)

> **Status:** proposed. Architecture decisions are locked (below); build proceeds
> phase by phase, one module per response, each shipping complete files + tests + a
> run/verify note, gated on `scripts\lint.ps1` + `scripts\test.ps1` (+ extension
> `node --test`) before the next.

## 1. Goal

Turn the local-first tool into a **deployable, subscription-gated product** distributed
through **NQD.ai**: a user logs in with their email and buys a subscription on NQD,
installs the Chrome extension, and it works only while their subscription is active —
when it lapses (e.g. after one month) the extension stops working until they renew.

## 2. Locked decisions (approved 2026-07-25)

- **Backend = Dockerized, self-hosted.** One FastAPI container on the owner's own
  server. It is now **centralized and multi-tenant** (many users share it), not
  local-per-user.
- **Auth = NQD OAuth.** NQD provides OAuth login today (identity only). Whether a
  user's **subscription** is active/expired is **not yet exposed** by NQD, so it is
  abstracted behind an **`EntitlementPort`** and built against a **mock first**; the
  real NQD adapter is wired in when NQD exposes it (contract in §7).
- **Enforcement = server-side.** Because the backend is the owner's, every request
  requires an authenticated NQD user **with an active subscription**; expiry is
  rejected at the API. This makes the "stops after the subscription ends" rule
  effectively un-bypassable (the client cannot fake server state).
- **Provider policy = OSM-first.** From one server IP, Google Maps gets blocked fast,
  so **OpenStreetMap is the default/primary** provider; **Google Maps is opt-in**,
  behind a **per-user rate limit** and **optional proxy pool**.
- **Distribution = Chrome Web Store (unlisted).** NQD hands the buyer an unlisted
  store link; one-click "Add to Chrome". The login + subscription gate lives **inside**
  the extension (a locked UI until authenticated + subscribed).

## 3. Two risks this milestone must manage (and how)

1. **Anti-bot from a single IP.** Centralizing scraping concentrates all Google traffic
   on one IP → rapid CAPTCHA/bans, amplified by M5's multi-area expansion. **Mitigation:**
   OSM as default; Google opt-in only, with per-user + global concurrency caps, polite
   pacing, and configurable HTTP/residential proxy support (P4). Set the expectation
   that Google volume is capped on a shared server.
2. **Client-side software cannot self-enforce.** A downloaded extension can be tampered
   with — so enforcement must be **server-side** (it is, per §2). The extension's lock
   screen is UX, not security; the API is the gate.

> **Legal note (owner's call):** selling access to a server that scrapes Google Maps
> raises ToS/legal exposure versus the old local-first model. OSM-first materially
> reduces this; Google stays opt-in.

## 4. Architecture (fits the locked hexagonal contract)

- **Domain / Ports (new):** `AuthPort` (validate a token → an authenticated `Principal`
  = user id + email), `EntitlementPort` (for a `Principal` → `{active, plan, expires_at}`).
  Both pure interfaces; adapters in infrastructure.
- **Infrastructure (new adapters):** `NqdOAuthValidator` (verify NQD token — JWKS/JWT or
  introspection), and for entitlement a `MockEntitlement` (config-driven) now + a
  `NqdEntitlement` (token-claim / API / webhook-mirror) later, chosen by config.
- **API layer:** an auth dependency resolves the `Principal` (401 if absent/invalid) and
  an entitlement dependency enforces an active subscription (**402** `SUBSCRIPTION_INACTIVE`
  / `SUBSCRIPTION_EXPIRED` if not). Applied to every search/results/export/providers route;
  `/health` stays open.
- **Multi-tenancy:** jobs (and their leads view) carry an **owner** (NQD user id);
  `/search` (list), `/results`, `/export` are scoped to the requester. Migration adds the
  column. Job fairness moves from one global serial worker to **per-user fairness with a
  bounded global concurrency** (P4).
- **Extension:** a `core/auth.js` (OAuth PKCE via `chrome.identity.launchWebAuthFlow`,
  token storage/refresh, logout) + gate states in the shell: **logged-out → login**,
  **logged-in but not subscribed/expired → renew-lock**, **subscribed → the app**.
  The backend base URL becomes the owner's hosted URL (configurable, defaulting to it).
- **Data store:** SQLite persists on a Docker **volume** (WAL). Fine for a modest paid
  base; the repository ports already allow a later Postgres swap without domain changes.

## 5. Phase plan (each phase = a few gated modules)

| Phase | Delivers | Definition of done |
|---|---|---|
| **P1 — Dockerize + prod config + `DEPLOYMENT.md`** | Dockerfile (Playwright/Chromium base, non-root, entrypoint = migrate then uvicorn), `docker-compose.yml` (SQLite volume, env file, healthcheck, restart), `.dockerignore`, production config (bind `0.0.0.0`, CORS for `chrome-extension://…`), root `DEPLOYMENT.md`. | Container builds; boots to `/health` 200; a real OSM search runs **inside** the container; docs let a fresh server come up. |
| **P2 — NQD OAuth (authn)** | `AuthPort` + `NqdOAuthValidator` + auth dependency (401 when unauthenticated); config for NQD issuer/JWKS/client. Extension: login screen + PKCE flow + Bearer on every call + refresh/logout. | Unauthenticated request → 401; a real NQD login yields a token the backend accepts; extension shows login → app. |
| **P3 — Subscription enforcement (authz)** | `EntitlementPort` + `MockEntitlement` (config-driven active/expiry) + entitlement dependency (**402** on inactive/expired) on all app routes. Extension: 402 → **renew-lock** screen; disable search. | Mock "active" → works; mock "expired" → 402 → extension locks; cannot be bypassed from the client. **The core subscription requirement.** |
| **P4 — Multi-tenant isolation + anti-bot hardening + rate limits** | Owner column + migration; per-user scoping of list/results/export; per-user + global job concurrency/fairness; OSM default; Google opt-in + per-user rate limit + optional proxy config. | Two users' jobs/results isolated; one user cannot starve another; Google path rate-limited + proxy-capable. |
| **P5 — Web Store package + publish + final docs + E2E** | Prod manifest (hosted `host_permissions`, OAuth redirect, version), store zip + `scripts` to build it, unlisted-publish + store-listing steps, finalized end-to-end `DEPLOYMENT.md`. | Live E2E on the Dockerized backend: login → subscription check → search → results → export; store package validates. |

**Order & dependencies:** P1 → P2 → P3 (authz needs authn) → P4 → P5. The `EntitlementPort`
mock (P3) unblocks everything without waiting on NQD; wiring the real NQD adapter is a small
swap once §7 is available.

## 6. Enforcement mechanics (the "one month then stops" rule)

1. Extension attaches the NQD access token to every backend call.
2. The auth dependency validates it → `Principal` (401 otherwise).
3. The entitlement dependency asks `EntitlementPort` for the principal's subscription;
   if `active` is false or `expires_at` is in the past → **402** with a stable code.
4. The extension maps 402 → the renew-lock screen (deep-link to NQD to pay).
5. On renewal, NQD's entitlement flips to active; the next request succeeds — no reinstall.

Because (2)–(3) run on the owner's server, a tampered extension still cannot obtain data:
the API refuses. Optional hardening (P3): short-cache the entitlement per principal to avoid
hitting NQD every request, with a max staleness so a lapse takes effect quickly.

## 7. What we need from NQD (contract to finalize with their team)

Any **one** of these lets `NqdEntitlement` replace the mock (in preference order):

- **(a) Token claims** — the NQD OAuth ID/access token carries `plan` and
  `subscription_expires_at` (and/or `subscription_active`). Cleanest: verified offline
  with NQD's JWKS, no extra call.
- **(b) Entitlement API** — `GET /me/entitlements` (Bearer the user's NQD token) →
  `{ active: bool, plan: string, expires_at: ISO-8601 }`.
- **(c) Webhooks** — NQD POSTs `subscription.created/renewed/expired` to our backend
  (signed), which mirrors state per NQD user id; we read the mirror.

Also needed for OAuth (P2): NQD's **authorization + token endpoints**, **JWKS/introspection**,
and a **client registration** (client id, allowed redirect = the extension's
`https://<id>.chromiumapp.org/` callback for `launchWebAuthFlow`).

## 8. Out of scope (later milestones)

Postgres migration; usage analytics/billing tiers beyond active/expired; admin dashboard;
auto-update channels beyond the Web Store; horizontal scaling / worker cluster.

## 9. Verification (per phase + final)

Backend `pytest` + `ruff`/`mypy` and extension `node --test` stay green at every module.
Final milestone proof: a clean server runs `docker compose up`, an NQD-authenticated
subscribed user completes a real search → results → export from the unlisted-store
extension, and an expired user is cleanly locked out.
