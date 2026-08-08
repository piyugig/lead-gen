// sidepanel.js: the composition root actually boots (Milestone 7, M7.5).
//
// Every other test here covers one module in isolation. This one covers the wiring
// between them, and it exists because that wiring had no test at all while M7.4
// changed it substantially -- adding a region, a consent gate and a worker.
//
// The load-bearing assertion is the boring one: **the panel boots.** `el(id)`
// throws for any element the markup does not have, so importing this module with a
// document built from the *real* `sidepanel.html` proves the two have not drifted
// apart. That is the failure this file is here to catch, because in a browser it
// shows up as a blank side panel with an error only the console has seen.
//
// One boot per process: `sidepanel.js` calls `main()` at import, and ESM caches
// modules. So this file drives the successful-boot path; the login and renew-lock
// screens have their own view tests.
import "./_stubs.mjs";
import { StubElement, installFetch } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const markup = readFileSync(join(here, "..", "sidepanel.html"), "utf8");

/**
 * Build a document whose elements are exactly the ids the real markup declares.
 *
 * Not a hand-written list: taking them from the file is what makes this a drift
 * detector rather than a restatement of the same assumptions the code makes.
 */
function documentFromMarkup() {
  const ids = [...markup.matchAll(/\sid="([^"]+)"/g)].map((match) => match[1]);
  const registry = new Map();
  for (const id of ids) {
    const node = new StubElement("div");
    node.id = id;
    registry.set(id, node);
  }
  return {
    ids,
    registry,
    document: {
      body: new StubElement("body"),
      createElement: (tag) => new StubElement(tag),
      getElementById: (id) => registry.get(id) ?? null,
    },
  };
}

const { ids, registry, document: stubDocument } = documentFromMarkup();
globalThis.document = stubDocument;

/** Answer the two calls a boot makes: the health probe and the provider list. */
const calls = installFetch(async (url) => {
  if (url.includes("/health")) {
    return {
      ok: true,
      status: 200,
      async json() {
        return { status: "healthy", components: [] };
      },
    };
  }
  if (url.includes("/providers")) {
    return {
      ok: true,
      status: 200,
      async json() {
        return { providers: ["google_maps_client", "open_street_map"] };
      },
    };
  }
  return {
    ok: true,
    status: 200,
    async json() {
      return {};
    },
  };
});

// Importing runs `main()`. Awaited at module scope so every test below observes a
// panel that has finished booting rather than racing it.
await import("../sidepanel.js");
await new Promise((resolve) => setTimeout(resolve, 20));

test("the markup declares every element the panel looks up", () => {
  // Implied by the import above succeeding -- `el()` throws on a missing id -- but
  // asserted explicitly so the failure message names the problem instead of being
  // an import-time stack trace.
  const lookedUp = [...readFileSync(join(here, "..", "sidepanel.js"), "utf8").matchAll(
    /\bel\("([^"]+)"\)/g
  )].map((match) => match[1]);

  const missing = lookedUp.filter((id) => !registry.has(id));

  assert.deepEqual(missing, [], `sidepanel.js looks up ids the markup does not declare`);
  assert.ok(lookedUp.length >= 15, "the panel should be resolving its whole layout");
});

test("it probes the backend and loads the provider list", () => {
  const urls = calls.map((call) => String(call.url));

  assert.ok(urls.some((url) => url.includes("/health")), "no health probe was made");
  assert.ok(urls.some((url) => url.includes("/providers")), "the provider list was never fetched");
});

test("a healthy, authorised boot shows the app rather than the login screen", () => {
  assert.equal(registry.get("login-region").hidden, true);
  assert.equal(registry.get("locked-region").hidden, true);
  assert.equal(registry.get("search-region").hidden, false);
});

test("the client-scraping disclosure starts hidden", () => {
  // It appears only when a search that would scrape in this browser is submitted
  // without prior consent. Showing it on every boot would train people to dismiss
  // it, which is the opposite of informed consent.
  assert.equal(registry.get("disclosure-region").hidden, true);
});

test("the markup and the panel agree on the disclosure region", () => {
  // M7.4 added this region; a rename on either side would silently disable the
  // consent gate rather than fail loudly, so it is pinned here.
  assert.ok(ids.includes("disclosure-region"), "sidepanel.html lost #disclosure-region");
});

test("the results region is visible in the app, not left hidden by a screen that hid it", () => {
  // A real bug, found only by running the extension on a second machine: the
  // login screen hides the results region on the way in, and nothing put it back.
  // A user who had to sign in — which is everyone, once auth is on — saw a
  // finished search with no leads and no Export button, and no error to explain it.
  //
  // The regions the login/lock/disclosure screens hide are asserted together,
  // because the fix is that `applyState` owns them rather than each screen
  // remembering to undo itself.
  assert.equal(registry.get("results-region").hidden, false, "results region left hidden");
  assert.equal(registry.get("search-region").hidden, false);
});
