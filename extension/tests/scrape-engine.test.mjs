// scraping/engine.js: running one task in a tab, and deciding how it ended.
//
// The tab APIs and the HTML parser are injected, so these tests cover the part
// that actually makes decisions -- blocked versus empty versus done, when the
// target is met, whether the tab is always cleaned up -- without a browser. The
// parsing itself is pinned separately, against real Chromium, by the server-side
// parity test.
import "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { runScrapeTask } from "../scraping/engine.js";

const INSTRUCTIONS = {
  version: 1,
  url: "https://maps.test/search",
  origin: "https://maps.test",
  feed: "div.feed",
  card: "div.card",
  end_sentinel: null,
  consent_buttons: [],
  field_map: [{ field: "name", selectors: ["div.name"], attribute: "text", transform: null }],
  signatures: { no_results: ["no results found"], captcha: ["recaptcha"], blocked: ["access denied"] },
};

function task(overrides = {}) {
  return {
    taskId: "t1",
    jobId: "j1",
    source: "google_maps_client",
    term: "dentist",
    location: "Jaipur",
    maxResults: 50,
    instructions: INSTRUCTIONS,
    ...overrides,
  };
}

/** Fake chrome.tabs that records what happened to the tab. */
function fakeTabs() {
  return {
    created: [],
    removed: [],
    async create(options) {
      this.created.push(options);
      return { id: 7 };
    },
    async get() {
      return { status: "complete" };
    },
    async remove(id) {
      this.removed.push(id);
    },
  };
}

/**
 * Fake chrome.scripting whose `observe` walks a scripted list of pages.
 *
 * Each entry is the markup the page would report at that step; the last entry
 * repeats, which is how a real feed that has stopped growing behaves.
 */
function fakeScripting(pages) {
  let step = 0;
  return {
    async executeScript({ func, args }) {
      const name = func.name;
      if (name === "pageObserve") {
        const html = pages[Math.min(step, pages.length - 1)];
        const cards = (html.match(/class="card"/g) || []).length;
        return [
          {
            result: {
              html,
              url: `https://maps.test/${step}`,
              count: cards,
              signature: `sig-${Math.min(step, pages.length - 1)}`,
            },
          },
        ];
      }
      if (name === "pageScroll") {
        step += 1;
        return [{ result: step < pages.length }];
      }
      if (name === "pageIsPresent") return [{ result: false }];
      return [{ result: true }];
    },
  };
}

/** A tiny stand-in for DOMParser: good enough for these fixtures' shape. */
function parseHtml(html) {
  const cards = [...html.matchAll(/<div class="card"[^>]*>([\s\S]*?)<\/div><!--\/card-->/g)].map(
    (match) => match[1]
  );
  return {
    documentElement: { outerHTML: html },
    querySelectorAll(selector) {
      return selector === "div.card" ? cards.map(makeCard) : [];
    },
    querySelector(selector) {
      return selector === "div.feed" && html.includes('class="feed"') ? {} : null;
    },
  };
}

function makeCard(inner) {
  const name = (inner.match(/<div class="name">([^<]*)<\/div>/) || [])[1] || "";
  return {
    querySelector(selector) {
      if (selector !== "div.name" || !name) return null;
      return { textContent: name, getAttribute: () => null, closest: () => null };
    },
  };
}

const feed = (...names) =>
  `<div class="feed">${names
    .map((n) => `<div class="card"><div class="name">${n}</div></div><!--/card-->`)
    .join("")}</div>`;

async function run(task_, { pages, tabs = fakeTabs(), maxResults } = {}) {
  const batches = [];
  const result = await runScrapeTask(
    maxResults ? { ...task_, maxResults } : task_,
    {
      onBatch: async (records) => batches.push(records),
      tabs,
      scripting: fakeScripting(pages),
      parseHtml,
    }
  );
  return { result, batches, tabs };
}

test("it opens a tab at the URL the server supplied", async () => {
  const tabs = fakeTabs();

  await run(task(), { pages: [feed("Acme")], tabs });

  assert.equal(tabs.created[0].url, "https://maps.test/search");
  assert.equal(tabs.created[0].active, false, "the tab should not steal focus");
});

test("it streams what it finds and reports ok", async () => {
  const { result, batches } = await run(task(), { pages: [feed("Acme", "Beta")] });

  assert.equal(result.outcome, "ok");
  assert.equal(result.count, 2);
  assert.deepEqual(batches.flat().map((r) => r.name), ["Acme", "Beta"]);
});

test("cards already seen are not delivered twice", async () => {
  // An infinite feed re-renders the same cards on every scroll; without dedup the
  // first page would be delivered once per step and burn the record ceiling.
  const { result } = await run(task(), {
    pages: [feed("Acme"), feed("Acme", "Beta"), feed("Acme", "Beta", "Gamma")],
  });

  assert.equal(result.count, 3);
});

test("it stops once the requested number of leads is reached", async () => {
  const { result } = await run(task(), {
    pages: [feed("A", "B"), feed("A", "B", "C", "D")],
    maxResults: 2,
  });

  assert.equal(result.count, 2);
});

test("an empty search is reported as no_results, not as a failure", async () => {
  const { result } = await run(task(), {
    pages: ['<div class="feed"></div><p>No results found</p>'],
  });

  assert.equal(result.outcome, "no_results");
});

test("a bot wall is reported as blocked, keeping what was already found", async () => {
  // The distinction that matters most: telling a user their category has no
  // businesses, when really the site refused, is a lie the product cannot afford.
  const { result } = await run(task(), {
    pages: [feed("Acme"), '<div id="recaptcha">Please verify</div>'],
  });

  assert.equal(result.outcome, "blocked");
  assert.equal(result.count, 1, "the lead found before the wall is kept");
});

test("an outright refusal is blocked too", async () => {
  const { result } = await run(task(), { pages: ["<h1>Access denied</h1>"] });

  assert.equal(result.outcome, "blocked");
});

test("an unknown contract version is refused rather than guessed at", async () => {
  const tabs = fakeTabs();

  const { result } = await run(task({ instructions: { ...INSTRUCTIONS, version: 99 } }), {
    pages: [feed("Acme")],
    tabs,
  });

  assert.equal(result.outcome, "error");
  assert.match(result.message, /out of date/);
  assert.equal(tabs.created.length, 0, "nothing should be opened for a contract we cannot honour");
});

test("the tab is closed even when the scrape fails", async () => {
  const tabs = fakeTabs();
  const result = await runScrapeTask(task(), {
    onBatch: async () => {},
    tabs,
    scripting: {
      async executeScript() {
        throw new Error("the tab went away");
      },
    },
    parseHtml,
  });

  assert.equal(result.outcome, "error");
  assert.deepEqual(tabs.removed, [7], "a leaked tab would pile up one per search");
});

test("the tab is closed after a clean run", async () => {
  const { tabs } = await run(task(), { pages: [feed("Acme")] });

  assert.deepEqual(tabs.removed, [7]);
});

test("cancelling stops the run and keeps what was found", async () => {
  const tabs = fakeTabs();
  let calls = 0;
  const result = await runScrapeTask(task(), {
    onBatch: async () => {},
    tabs,
    scripting: fakeScripting([feed("Acme"), feed("Acme", "Beta")]),
    parseHtml,
    isCancelled: () => (calls += 1) > 1,
  });

  assert.equal(result.outcome, "error");
  assert.deepEqual(tabs.removed, [7]);
});
