// Run one scrape task in a real tab of the user's own browser (M7.4).
//
// This is where Milestone 7 actually pays off: the request to the map site leaves
// from the user's machine and the user's IP, so a hosted deployment no longer
// routes every tenant's traffic through one address that can be blocked once and
// take the product down for everybody.
//
// Three deliberate shapes:
//
// **The tab is visible.** Not an offscreen document. It costs the user a tab they
// can see, and it buys something no server-side scrape can have: when the site
// shows a CAPTCHA, the user solves it and the scrape carries on. Server-side, that
// same wall ends the run.
//
// **The loop lives here, not in the page.** `paginate()` runs in the side panel and
// reaches into the tab through `chrome.scripting.executeScript`. A content script
// dies with its tab; the panel outlives a navigation, so a scrape survives the page
// reloading under it.
//
// **The page hands back markup, not conclusions.** Parsing happens here, with the
// same `parser.js` the parity test pins against the server's parser. Injecting a
// parser instead would put a second, unpinned copy of that logic in a place no test
// can reach.

import { createLogger } from "../core/log.js";
import { paginate, SCROLL_FEED } from "./pagination.js";
import { detectPageState, parsePage, supportsInstructions } from "./parser.js";

const log = createLogger("scrape-engine");

/** How long to wait for the tab to finish its initial load, in milliseconds. */
const LOAD_TIMEOUT_MS = 45000;
/** Poll interval while waiting for the tab to be ready. */
const LOAD_POLL_MS = 250;

/**
 * The outcome vocabulary the server understands. Kept as strings rather than an
 * enum so what goes on the wire is visible at every call site.
 * @typedef {"ok" | "no_results" | "blocked" | "error"} ScrapeOutcome
 */

/**
 * Run one task to completion in a new tab.
 *
 * Never throws for a scrape-level problem: a blocked page, an unusable contract or
 * a crashed tab all come back as an outcome plus whatever was found first, because
 * partial findings are worth keeping and the server decides what they mean.
 *
 * @param {object} task The task from the server (see `mapScrapeTask`).
 * @param {object} deps
 * @param {(businesses: object[]) => Promise<void>} deps.onBatch Called as records
 *   are found, so a run cut short still leaves its findings behind.
 * @param {(event: object) => void} [deps.onProgress]
 * @param {() => boolean} [deps.isCancelled]
 * @param {object} [deps.tabs] chrome.tabs, injectable for tests.
 * @param {object} [deps.scripting] chrome.scripting, injectable for tests.
 * @param {(html: string) => Document} [deps.parseHtml] Turns markup into a DOM.
 *   Injectable because `DOMParser` exists only in a browser, and the decisions
 *   this function makes -- blocked vs empty vs done, and when the target is met --
 *   are worth testing without one.
 * @returns {Promise<{ outcome: ScrapeOutcome, message: string, count: number }>}
 */
export async function runScrapeTask(task, deps) {
  const {
    onBatch,
    onProgress = () => {},
    isCancelled = () => false,
    tabs = globalThis.chrome?.tabs,
    scripting = globalThis.chrome?.scripting,
    parseHtml = defaultParseHtml,
  } = deps;

  const instructions = task.instructions || {};
  if (!supportsInstructions(instructions)) {
    // Scraping with a contract shape this build does not understand would return
    // plausible nonsense, which is worse than refusing: nobody would notice.
    return {
      outcome: "error",
      message: "This extension is out of date for the server's scraping contract. Please update it.",
      count: 0,
    };
  }

  let tabId = null;
  let found = 0;
  try {
    tabId = await openTab(tabs, instructions.url);
    onProgress({ phase: "opened", url: instructions.url });
    await waitForLoad(tabs, tabId);

    const controller = createController(scripting, tabId, instructions);
    const seen = new Set();
    let lastState = "ok";

    for await (const snapshot of paginate(controller, planFor(instructions), {
      onStep: (event) => onProgress({ phase: "step", ...event }),
    })) {
      if (isCancelled()) return { outcome: "error", message: "Cancelled.", count: found };

      // Read the page's own verdict rather than inferring one from an empty
      // result: "the site stopped us" and "there is nothing here" must not become
      // the same message to the user. When cards are present the snapshot is just
      // the feed subtree, so no page-level signature can match and this is "ok" --
      // which is correct, since a page showing results is not a wall.
      lastState = detectPageState(parseHtml(snapshot.html), instructions);
      if (lastState !== "ok") break;

      const fresh = newRecords(snapshot.html, instructions, seen, parseHtml);
      if (fresh.length > 0) {
        found += fresh.length;
        await onBatch(fresh);
        onProgress({ phase: "found", count: found });
      }
      if (found >= task.maxResults) {
        onProgress({ phase: "target_met", count: found });
        break;
      }
    }

    if (lastState === "captcha" || lastState === "blocked") {
      return {
        outcome: "blocked",
        message:
          lastState === "captcha"
            ? "The map site asked for a CAPTCHA. Solve it in the open tab and search again."
            : "The map site refused the search from this browser.",
        count: found,
      };
    }
    if (found === 0) {
      return { outcome: "no_results", message: "The search matched nothing.", count: 0 };
    }
    return { outcome: "ok", message: "", count: found };
  } catch (error) {
    log.warn("scrape failed", error);
    return { outcome: "error", message: String(error?.message || error), count: found };
  } finally {
    await closeTab(tabs, tabId);
  }
}

/** The navigation plan, built from the server's structural selectors. */
function planFor(instructions) {
  return {
    strategy: SCROLL_FEED,
    itemSelector: instructions.card,
    scrollSelector: instructions.feed,
    waitForSelector: instructions.feed,
    endSentinelSelector: instructions.end_sentinel || null,
    consentSelectors: instructions.consent_buttons || [],
  };
}

/**
 * Parse one snapshot and return only the records not seen in this task before.
 *
 * Deduplicated here as well as on the server because an infinite feed re-renders
 * the same cards on every scroll: without this, one page of results would be
 * delivered dozens of times and burn the task's record ceiling on duplicates.
 */
function newRecords(html, instructions, seen, parseHtml) {
  const root = parseHtml(html);
  let records;
  try {
    records = parsePage(root, instructions);
  } catch (error) {
    // A stale card selector: report nothing rather than failing the run, since
    // the server's PARSE_ERROR telemetry is what points at selectors.py.
    log.warn("parse failed for a snapshot", error);
    return [];
  }
  const fresh = [];
  for (const record of records) {
    const key = record.source_ref || `${record.name}|${record.address || ""}`;
    if (seen.has(key)) continue;
    seen.add(key);
    fresh.push(record);
  }
  return fresh;
}

// --- The page controller ----------------------------------------------------
// Each method is one `executeScript` round trip. The functions below run *in the
// page*, so they may not close over anything from this module -- every value they
// need is passed through `args`.

function createController(scripting, tabId, instructions) {
  const run = async (func, args) => {
    const [result] = await scripting.executeScript({ target: { tabId }, func, args });
    return result?.result;
  };

  return {
    async dismissConsent(selectors) {
      if (!selectors || selectors.length === 0) return;
      await run(pageDismissConsent, [selectors]);
    },
    async waitReady(selector) {
      if (!selector) return;
      await run(pageWaitReady, [selector, 15000]);
    },
    async stabilize(itemSelector) {
      await run(pageStabilize, [itemSelector, 700, 150, 8000]);
    },
    async observe(itemSelector) {
      return await run(pageObserve, [itemSelector, instructions.feed]);
    },
    async isPresent(selector) {
      return await run(pageIsPresent, [selector]);
    },
    async scroll(selector) {
      return await run(pageScroll, [selector]);
    },
    async click(selector) {
      return await run(pageClick, [selector]);
    },
  };
}

/* eslint-env browser */

/** Click the first consent control that is actually present. */
function pageDismissConsent(selectors) {
  for (const selector of selectors) {
    const button = document.querySelector(selector);
    if (button) {
      button.click();
      return true;
    }
  }
  return false;
}

/** Wait until a selector matches, or give up. Never throws: readiness is a hint. */
async function pageWaitReady(selector, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (document.querySelector(selector)) return true;
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  return false;
}

/**
 * Wait for the item count to stop changing.
 *
 * A deterministic signal rather than a fixed sleep, so a slow network waits longer
 * and a fast one does not pay for it -- the same trade the server-side engine makes.
 */
async function pageStabilize(itemSelector, windowMs, pollMs, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let previous = -1;
  let steadySince = Date.now();
  while (Date.now() < deadline) {
    const count = document.querySelectorAll(itemSelector).length;
    if (count !== previous) {
      previous = count;
      steadySince = Date.now();
    } else if (Date.now() - steadySince >= windowMs) {
      return count;
    }
    await new Promise((resolve) => setTimeout(resolve, pollMs));
  }
  return document.querySelectorAll(itemSelector).length;
}

/**
 * Read the page: item count, a content signature, and the markup to parse.
 *
 * Returns the *feed's* markup when the feed exists, not the whole document. A Maps
 * page is megabytes of scripts and styling; sending all of it back sixty times per
 * scrape would dominate the run. The whole document is returned only when there
 * are no items, because that is when the page-level signatures (a CAPTCHA wall, an
 * empty-search notice) are what the caller needs to read.
 */
function pageObserve(itemSelector, feedSelector) {
  const items = Array.from(document.querySelectorAll(itemSelector));
  const feed = feedSelector ? document.querySelector(feedSelector) : null;
  const sample = items
    .slice(0, 5)
    .map((node) => (node.textContent || "").slice(0, 80))
    .join("|");
  return {
    html: items.length > 0 && feed ? feed.outerHTML : document.documentElement.outerHTML,
    url: location.href,
    count: items.length,
    signature: `${location.href}#${items.length}#${sample}`,
  };
}

function pageIsPresent(selector) {
  return document.querySelector(selector) !== null;
}

/** Scroll the container to its bottom; false when the container is gone. */
function pageScroll(selector) {
  const container = document.querySelector(selector);
  if (!container) return false;
  container.scrollTo(0, container.scrollHeight);
  return true;
}

/** Click a control if it is there and enabled. */
function pageClick(selector) {
  const control = document.querySelector(selector);
  if (!control || control.disabled) return false;
  control.click();
  return true;
}

// --- Tab lifecycle ----------------------------------------------------------

async function openTab(tabs, url) {
  // `active: false` opens it in the background: the user watches the side panel,
  // not a tab scrolling by itself. They can still switch to it to solve a CAPTCHA,
  // which is the whole reason it is a real tab.
  const tab = await tabs.create({ url, active: false });
  return tab.id;
}

async function waitForLoad(tabs, tabId) {
  const deadline = Date.now() + LOAD_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const tab = await tabs.get(tabId);
    if (tab.status === "complete") return;
    await new Promise((resolve) => setTimeout(resolve, LOAD_POLL_MS));
  }
  throw new Error("The map page did not finish loading.");
}

async function closeTab(tabs, tabId) {
  if (tabId === null || tabId === undefined) return;
  try {
    await tabs.remove(tabId);
  } catch (error) {
    // The user may have closed it themselves; that is not a failure.
    log.warn("could not close the scrape tab", error);
  }
}

/** The real DOM parser. Replaced in tests, which have no browser to offer one. */
function defaultParseHtml(html) {
  return new DOMParser().parseFromString(html, "text/html");
}
