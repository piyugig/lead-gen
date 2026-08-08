// scraping/pagination.js: the multi-page loop that runs in the user's browser.
//
// The engine owns no DOM, so a fake controller exercises every stop condition
// without a browser -- which is the same property that made the Python original
// unit-testable, carried across deliberately.
import { test } from "node:test";
import assert from "node:assert/strict";

import { paginate, SCROLL_FEED, CLICK_NEXT, CLICK_LOAD_MORE } from "../scraping/pagination.js";

const PLAN = {
  strategy: SCROLL_FEED,
  itemSelector: "div.card",
  scrollSelector: "div.feed",
  waitForSelector: "div.feed",
  endSentinelSelector: null,
  consentSelectors: ["button.accept"],
};

/**
 * A controller whose pages are supplied up front.
 *
 * @param {string[]} signatures One per step; a repeat models "nothing new loaded".
 */
function fakeController(signatures, overrides = {}) {
  let index = 0;
  const calls = { consent: 0, ready: 0, stabilize: 0, scroll: 0, click: 0 };
  return {
    calls,
    get index() {
      return index;
    },
    async dismissConsent() {
      calls.consent += 1;
    },
    async waitReady() {
      calls.ready += 1;
    },
    async stabilize() {
      calls.stabilize += 1;
    },
    async observe() {
      const signature = signatures[Math.min(index, signatures.length - 1)];
      return { html: `<html>${signature}</html>`, url: `https://x.test/${index}`, count: index + 1, signature };
    },
    async isPresent() {
      return false;
    },
    async scroll() {
      calls.scroll += 1;
      index += 1;
      return index < signatures.length;
    },
    async click() {
      calls.click += 1;
      index += 1;
      return index < signatures.length;
    },
    ...overrides,
  };
}

async function collect(iterator) {
  const out = [];
  for await (const snapshot of iterator) out.push(snapshot);
  return out;
}

test("it yields one snapshot per step and numbers them from zero", async () => {
  const controller = fakeController(["a", "b", "c"]);

  const snapshots = await collect(paginate(controller, PLAN));

  assert.deepEqual(
    snapshots.map((s) => s.step),
    [0, 1, 2]
  );
  assert.match(snapshots[0].html, /a/);
});

test("it always yields at least one snapshot, even for an empty page", async () => {
  // An empty result set is a real outcome the client must be able to report as
  // "no results" -- it cannot do that with nothing to look at.
  const controller = fakeController(["only"]);

  const snapshots = await collect(paginate(controller, PLAN));

  assert.equal(snapshots.length, 1);
});

test("it dismisses consent and waits for readiness before the first read", async () => {
  const controller = fakeController(["a"]);

  await collect(paginate(controller, PLAN));

  assert.equal(controller.calls.consent, 1);
  assert.equal(controller.calls.ready, 1);
});

test("it stops after the configured run of unchanged pages", async () => {
  // The signature never changes: the feed has stopped growing.
  const controller = fakeController(["same", "same", "same", "same", "same", "same"]);

  const snapshots = await collect(
    paginate(controller, PLAN, { limits: { maxNoProgressSteps: 2 } })
  );

  assert.equal(snapshots.length, 3, "one changed step plus the no-progress allowance");
});

test("it stops when a previously seen page comes back (a cycle)", async () => {
  // Classic next-button wrap-around: page 3 is page 1 again.
  const controller = fakeController(["a", "b", "a", "b", "a"]);

  const snapshots = await collect(
    paginate(controller, { ...PLAN, strategy: CLICK_NEXT, nextSelector: "a.next" })
  );

  assert.equal(snapshots.length, 3);
});

test("it stops as soon as the end sentinel appears", async () => {
  const controller = fakeController(["a", "b", "c"], { async isPresent() { return true; } });

  const snapshots = await collect(paginate(controller, { ...PLAN, endSentinelSelector: "span.end" }));

  assert.equal(snapshots.length, 1);
});

test("it stops at the step cap", async () => {
  const controller = fakeController(["a", "b", "c", "d", "e", "f"]);

  const snapshots = await collect(paginate(controller, PLAN, { limits: { maxSteps: 3 } }));

  assert.equal(snapshots.length, 3);
});

test("it stops at the time cap", async () => {
  let clock = 0;
  const controller = fakeController(["a", "b", "c", "d"]);

  const snapshots = await collect(
    paginate(controller, PLAN, { limits: { maxTimeS: 10 }, now: () => (clock += 6) })
  );

  // now() is read once for the start and once per step: 0 -> 6 (elapsed 6, under),
  // then 12 (elapsed 6 more, over).
  assert.ok(snapshots.length <= 3, `expected an early stop, got ${snapshots.length}`);
});

test("it stops when the page cannot advance any further", async () => {
  const controller = fakeController(["a", "b"]);

  const snapshots = await collect(paginate(controller, PLAN));

  assert.equal(snapshots.length, 2);
});

test("load-more falls back to scrolling once the button is gone", async () => {
  // JustDial and IndiaMART behave this way: the button disappears but the feed
  // keeps growing on scroll.
  let scrolls = 0;
  const controller = fakeController(["a", "b"], {
    async click() {
      return false;
    },
    async scroll() {
      scrolls += 1;
      return false;
    },
  });

  await collect(
    paginate(controller, { ...PLAN, strategy: CLICK_LOAD_MORE, loadMoreSelector: "button.more" })
  );

  assert.equal(scrolls, 1);
});

test("it reports progress without knowing there is a UI", async () => {
  const events = [];
  const controller = fakeController(["a", "b"]);

  await collect(paginate(controller, PLAN, { onStep: (event) => events.push(event) }));

  assert.ok(events.some((event) => event.items === 1));
  assert.ok(events.some((event) => typeof event.stopped === "string"));
});

test("a strategy with no driving selector fails loudly", async () => {
  // Silently scraping one page when the plan is malformed would look like a
  // tiny result set rather than a bug.
  const controller = fakeController(["a"]);

  await assert.rejects(
    () => collect(paginate(controller, { ...PLAN, scrollSelector: null })),
    /missing required selector/
  );
});

test("an unusable limit fails loudly rather than looping forever", async () => {
  const controller = fakeController(["a"]);

  await assert.rejects(
    () => collect(paginate(controller, PLAN, { limits: { maxSteps: 0 } })),
    /maxSteps/
  );
});
