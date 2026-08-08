// ui/poller.js: the polling loop, driven by an injectable fake timer.
import "./_stubs.mjs";
import { makeFakeTimer, flush } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createPoller } from "../ui/poller.js";

/** A client whose getJob replays a queue of {value} | {error} steps. */
function scriptedClient(steps) {
  let i = 0;
  return {
    calls: 0,
    async getJob() {
      this.calls += 1;
      const step = steps[Math.min(i, steps.length - 1)];
      i += 1;
      if (step.error) throw step.error;
      return step.value;
    },
  };
}

function status(jobId, s, leads = 0) {
  return {
    jobId,
    status: s,
    query: { category: "c", location: "l", maxResults: 50, providers: [], expand: true },
    leadsFound: leads,
    createdAt: "2026-01-01T00:00:00Z",
    startedAt: null,
    finishedAt: null,
    durationSeconds: null,
    message: null,
    errorCode: null,
    errorMessage: null,
  };
}

test("happy path: ticks through running states then reaches terminal", async () => {
  const timer = makeFakeTimer();
  const client = scriptedClient([
    { value: status("j1", "running", 1) },
    { value: status("j1", "running", 4) },
    { value: status("j1", "completed", 9) },
  ]);
  /** @type {any[]} */
  const ticks = [];
  let terminal = null;
  let gone = 0;

  const poller = createPoller({
    client,
    jobId: "j1",
    intervalMs: 1000,
    backoffMaxMs: 8000,
    onTick: (s) => ticks.push(s),
    onTerminal: (s) => (terminal = s),
    onGone: () => (gone += 1),
    timer,
  });

  poller.start();
  await flush(); // immediate first poll -> running
  assert.equal(ticks.length, 1);
  assert.equal(timer.count(), 1);
  assert.equal(timer.lastMs(), 1000);

  await timer.fire(); // -> running
  assert.equal(ticks.length, 2);
  assert.equal(timer.count(), 1);

  await timer.fire(); // -> completed (terminal)
  assert.equal(ticks.length, 3);
  assert.ok(terminal && terminal.status === "completed");
  assert.equal(poller.isRunning(), false);
  assert.equal(timer.count(), 0, "no further timer after terminal");
  assert.equal(gone, 0);
});

test("transient error: capped exponential backoff, then recovers", async () => {
  const timer = makeFakeTimer();
  const transient = new Error("network blip"); // no 404 / JOB_NOT_FOUND
  const client = scriptedClient([
    { error: transient },
    { error: transient },
    { value: status("j2", "running", 2) },
    { value: status("j2", "completed", 5) },
  ]);
  /** @type {any[]} */
  const ticks = [];
  const errors = [];
  let terminal = null;

  const poller = createPoller({
    client,
    jobId: "j2",
    intervalMs: 1000,
    backoffMaxMs: 8000,
    onTick: (s) => ticks.push(s),
    onTerminal: (s) => (terminal = s),
    onError: (e) => errors.push(e),
    timer,
  });

  poller.start();
  await flush(); // first poll fails
  assert.equal(errors.length, 1);
  assert.equal(ticks.length, 0);
  assert.equal(timer.lastMs(), 1000, "first backoff == interval");

  await timer.fire(); // second poll fails -> backoff doubles
  assert.equal(errors.length, 2);
  assert.equal(timer.lastMs(), 2000, "backoff doubled");

  await timer.fire(); // recovers -> running, backoff resets
  assert.equal(ticks.length, 1);
  assert.equal(timer.lastMs(), 1000, "backoff reset after recovery");

  await timer.fire(); // completed
  assert.ok(terminal && terminal.status === "completed");
  assert.equal(poller.isRunning(), false);
});

test("backoff is capped at backoffMaxMs", async () => {
  const timer = makeFakeTimer();
  const client = scriptedClient([{ error: new Error("blip") }]); // always fails
  const poller = createPoller({
    client,
    jobId: "j3",
    intervalMs: 5000,
    backoffMaxMs: 8000,
    onTick: () => {},
    onTerminal: () => {},
    timer,
  });

  poller.start();
  await flush();
  assert.equal(timer.lastMs(), 5000); // interval
  await timer.fire();
  assert.equal(timer.lastMs(), 8000); // min(10000, 8000) cap
  await timer.fire();
  assert.equal(timer.lastMs(), 8000); // stays capped
});

test("404 / JOB_NOT_FOUND stops polling and reports gone", async () => {
  const timer = makeFakeTimer();
  const notFound = Object.assign(new Error("gone"), { status: 404 });
  const client = scriptedClient([{ error: notFound }]);
  let gone = 0;
  let terminal = 0;
  const errors = [];

  const poller = createPoller({
    client,
    jobId: "j4",
    intervalMs: 1000,
    backoffMaxMs: 8000,
    onTick: () => {},
    onTerminal: () => (terminal += 1),
    onGone: () => (gone += 1),
    onError: (e) => errors.push(e),
    timer,
  });

  poller.start();
  await flush();
  assert.equal(gone, 1);
  assert.equal(terminal, 0);
  assert.equal(errors.length, 0, "a 404 is not a transient error");
  assert.equal(poller.isRunning(), false);
  assert.equal(timer.count(), 0, "no retry scheduled");
});

test("stop() halts polling and clears any pending timer", async () => {
  const timer = makeFakeTimer();
  const client = scriptedClient([{ value: status("j5", "running", 1) }]);
  const ticks = [];
  const poller = createPoller({
    client,
    jobId: "j5",
    intervalMs: 1000,
    backoffMaxMs: 8000,
    onTick: (s) => ticks.push(s),
    onTerminal: () => {},
    timer,
  });

  poller.start();
  await flush();
  assert.equal(ticks.length, 1);
  assert.equal(timer.count(), 1);

  poller.stop();
  assert.equal(poller.isRunning(), false);
  assert.equal(timer.count(), 0, "pending timer cleared");

  // No more work happens even after further flushes.
  await flush();
  assert.equal(ticks.length, 1);
});
