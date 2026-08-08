// scraping/worker.js: the loop that asks the server for work and reports back.
//
// The engine is injected, so these tests are about the *protocol* -- polling,
// batching, reporting an outcome, stopping -- and never open a tab.
import "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createScrapeWorker } from "../scraping/worker.js";

function task(overrides = {}) {
  return {
    taskId: "t1",
    jobId: "j1",
    source: "google_maps_client",
    term: "dentist in Jaipur",
    location: "Jaipur",
    maxResults: 50,
    instructions: { version: 1 },
    ...overrides,
  };
}

/**
 * A client that hands out a scripted sequence of answers to `nextScrapeTask` and
 * records everything delivered.
 */
function fakeClient(sequence) {
  const queue = [...sequence];
  return {
    delivered: [],
    completed: [],
    asks: 0,
    async nextScrapeTask() {
      this.asks += 1;
      const next = queue.shift();
      if (next instanceof Error) throw next;
      return next ?? null;
    },
    async deliverScrapeBatch(jobId, taskId, businesses) {
      this.delivered.push({ jobId, taskId, businesses });
    },
    async completeScrapeTask(jobId, taskId, outcome, message) {
      this.completed.push({ jobId, taskId, outcome, message });
    },
  };
}

/** An engine that reports a fixed set of records and outcome. */
function fakeEngine(records, outcome = "ok", message = "") {
  return {
    async runScrapeTask(_task, { onBatch }) {
      if (records.length > 0) await onBatch(records);
      return { outcome, message, count: records.length };
    },
  };
}

// Yields a *macrotask*, not just a microtask: the loop awaits this between
// polls, and an immediately-resolved promise would starve every setTimeout in
// the test -- including the one that stops the worker.
const noSleep = () => new Promise((resolve) => setTimeout(resolve, 0));

/** Wait for a condition rather than for a duration: timing-based waits make
 *  these tests fail on a slow machine for reasons that have nothing to do with
 *  the code under test. */
async function until(condition, what) {
  for (let i = 0; i < 500; i += 1) {
    if (condition()) return;
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  throw new Error(`timed out waiting for: ${what}`);
}

test("it runs one task and reports the outcome", async () => {
  const client = fakeClient([]);
  const worker = createScrapeWorker({
    client,
    engine: fakeEngine([{ name: "Acme" }]),
    sleep: noSleep,
  });

  const result = await worker.runOne(task());

  assert.equal(result.outcome, "ok");
  assert.deepEqual(client.delivered[0].businesses, [{ name: "Acme" }]);
  assert.deepEqual(client.completed[0], {
    jobId: "j1",
    taskId: "t1",
    outcome: "ok",
    message: "",
  });
});

test("findings are delivered even when the scrape ends badly", async () => {
  // The whole reason batches are posted as they are found: a run that dies at the
  // end must not cost the user everything it had already collected.
  const client = fakeClient([]);
  const worker = createScrapeWorker({
    client,
    engine: fakeEngine([{ name: "Kept" }], "blocked", "A CAPTCHA appeared."),
    sleep: noSleep,
  });

  await worker.runOne(task());

  assert.deepEqual(client.delivered[0].businesses, [{ name: "Kept" }]);
  assert.equal(client.completed[0].outcome, "blocked");
});

test("large result sets are split into batches", async () => {
  const many = Array.from({ length: 60 }, (_, i) => ({ name: `Biz ${i}` }));
  const client = fakeClient([]);
  const worker = createScrapeWorker({ client, engine: fakeEngine(many), sleep: noSleep });

  await worker.runOne(task());

  assert.ok(client.delivered.length >= 2, "60 records should not go in one request");
  const total = client.delivered.reduce((sum, call) => sum + call.businesses.length, 0);
  assert.equal(total, 60, "every record must arrive exactly once");
});

test("an engine that throws still reports an outcome", async () => {
  // A task the server never hears about again is one it must wait out a lease on,
  // leaving the job "running" for minutes after the work actually stopped.
  const client = fakeClient([]);
  const worker = createScrapeWorker({
    client,
    engine: {
      async runScrapeTask() {
        throw new Error("the tab crashed");
      },
    },
    sleep: noSleep,
  });

  await worker.runOne(task());

  assert.equal(client.completed[0].outcome, "error");
  assert.match(client.completed[0].message, /tab crashed/);
});

test("a failure to report the outcome does not throw", async () => {
  // The task is already gone (job cancelled, or the lease lapsed): the server has
  // drawn its own conclusion and there is nothing useful left to do.
  const client = fakeClient([]);
  client.completeScrapeTask = async () => {
    throw new Error("404");
  };
  const worker = createScrapeWorker({ client, engine: fakeEngine([]), sleep: noSleep });

  await worker.runOne(task());
});

test("serve keeps asking while the server has nothing ready", async () => {
  // 204 is an ordinary answer -- an expanding search is often between areas.
  const client = fakeClient([null, null, task()]);
  const worker = createScrapeWorker({ client, engine: fakeEngine([{ name: "A" }]), sleep: noSleep });

  const serving = worker.serve("j1");
  await until(() => client.completed.length === 1, "the third ask to yield a task");
  worker.stop();
  await serving;

  assert.ok(client.asks >= 3, `expected at least 3 asks, got ${client.asks}`);
});

test("serve stops for good once the job is finished", async () => {
  const gone = Object.assign(new Error("job finished"), { status: 409 });
  const client = fakeClient([gone]);
  const worker = createScrapeWorker({ client, engine: fakeEngine([]), sleep: noSleep });

  await worker.serve("j1");

  assert.equal(client.asks, 1, "a finished job must not be polled again");
  assert.equal(worker.running, false);
});

test("a transient failure is retried rather than ending the loop", async () => {
  const flaky = new Error("network down");
  const client = fakeClient([flaky, task()]);
  const worker = createScrapeWorker({ client, engine: fakeEngine([{ name: "A" }]), sleep: noSleep });

  const serving = worker.serve("j1");
  await until(() => client.completed.length === 1, "the loop to recover and do the work");
  worker.stop();
  await serving;

  assert.equal(client.completed.length, 1, "the loop recovered and did the work");
});

test("stop ends the loop and clears the running flag", async () => {
  const client = fakeClient([null, null, null]);
  const worker = createScrapeWorker({ client, engine: fakeEngine([]), sleep: noSleep });

  const serving = worker.serve("j1");
  worker.stop();
  await serving;

  assert.equal(worker.running, false);
});

test("progress is reported for the panel to show", async () => {
  const events = [];
  const client = fakeClient([]);
  const worker = createScrapeWorker({
    client,
    engine: fakeEngine([{ name: "A" }]),
    sleep: noSleep,
    onProgress: (event) => events.push(event),
  });

  await worker.runOne(task());

  assert.ok(events.some((e) => e.phase === "scraping"));
  assert.ok(events.some((e) => e.phase === "task_done" && e.outcome === "ok"));
});
