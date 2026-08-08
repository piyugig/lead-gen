# JustDial Feasibility Spike — Findings & Decision

**Date:** 2026-07-23  **Type:** throwaway spike (no committed provider code)
**Question:** Can we build a JustDial `ScraperPort` with our existing browser
engine (Playwright + stealth), the way we did for Google Maps?

## Verdict: **NO-GO** (with the current, free, self-hosted approach)

JustDial is protected by **Akamai Bot Manager**, a top-tier commercial anti-bot
WAF. Our headless scrape cannot reach the listing data, and a plain HTTP client is
served an empty shell. Defeating this reliably would require residential proxies +
full sensor-data emulation (a real, non-headless anti-detect browser) or a paid
unblocking API — a brittle, ongoing arms race that does not fit this project's
local-first, no-paid-infra posture. Respecting the block is also the correct call:
JustDial has deliberately gated automated access.

## What was tested

Target: `https://www.justdial.com/Jaipur/Dentists` (one polite request per probe).

| Probe | Result |
|---|---|
| **A — plain httpx, real browser User-Agent** | HTTP `200`, but body is literally `"<HTML>\n</HTML>"` (14 bytes). No data, no `__NEXT_DATA__`. Response `Server: AkamaiGHost` and sets Akamai Bot Manager sensor cookies (`bm_ss`, `bm_s`, `bm_so`). → the real content is gated behind the JS + Akamai challenge. |
| **B — our `PlaywrightBrowser` (stealth on)** | `net::ERR_HTTP2_PROTOCOL_ERROR` — the server reset the HTTP/2 connection for the automated client (TLS/HTTP2 fingerprint block). |
| **C — headless Chromium, `--disable-http2` + realistic UA** | `page.goto` **times out** (30–45 s), then the **renderer target crashes** (`Network service crashed`, `GPU process exited`) under the challenge. No usable HTML. |

## Interpretation

- **Protection:** Akamai Bot Manager (confirmed by `AkamaiGHost` + `bm_*` cookies).
- **Plain HTTP:** returns an empty shell to non-JS/bot clients; nothing to parse.
- **Headless browser:** blocked at the transport (h2 reset) or stalled/crashed by
  the sensor challenge. Our stealth layer (webdriver patch, UA, timezone) is not
  enough against Akamai's device/behaviour fingerprinting.
- **Phone text-vs-image / list-vs-detail:** could not be determined — we never
  reached a listing page. Moot given the block.
- **No `__NEXT_DATA__` leak** to exploit.

## Recommendation

1. **Do not build a JustDial provider now.** The cost/brittleness is not justified
   for a local tool, and OSM already adds a free, legal second source.
2. **If JustDial data becomes essential later**, wrap a *paid* path behind the same
   `ScraperPort` (the architecture makes this a drop-in): a commercial unblocker /
   scraping API — e.g. ScraperAPI, Bright Data, ZenRows, or an Apify JustDial actor
   — which abstracts the Akamai problem behind a normal HTTP call. This is the only
   reliable route and it keeps the anti-bot arms race out of our codebase.
3. **For more coverage right now**, prefer:
   - **OpenStreetMap** — done, free, legal (Milestone 3, A1–A3).
   - **Google Places API** — official, paid, reliable (same data class as Maps).
   - **IndiaMART** (B2B) — a *separate* spike is worth it if B2B leads are wanted;
     it is a different stack and may be less aggressively protected. Not tested here.
4. **Next:** proceed to **Step 7 — Tests + Docs** to consolidate Milestones 2 + 3,
   unless the user wants an IndiaMART spike or a paid-unblocker JustDial path first.

## Note on approach

`SourceType.JUST_DIAL` remains declared in the enum (harmless, and ready if a paid
path is ever wired). No provider package was created. The spike scripts were
throwaway (session scratchpad), not added to the repo.
