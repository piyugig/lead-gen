// ui/state.js: the view-state store and isTerminalStatus.
import "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createViewStateStore, ViewState, isTerminalStatus } from "../ui/state.js";

test("isTerminalStatus recognises the four terminal job statuses", () => {
  for (const s of ["completed", "partial", "failed", "cancelled"]) {
    assert.equal(isTerminalStatus(s), true, s);
  }
  for (const s of ["pending", "running", "", "unknown"]) {
    assert.equal(isTerminalStatus(s), false, s);
  }
});

test("store starts IDLE and reports set state + context", () => {
  const store = createViewStateStore();
  assert.equal(store.get(), ViewState.IDLE);
  assert.deepEqual(store.context(), {});

  store.set(ViewState.TRACKING, { jobId: "j1" });
  assert.equal(store.get(), ViewState.TRACKING);
  assert.deepEqual(store.context(), { jobId: "j1" });
});

test("a custom initial state is honoured", () => {
  const store = createViewStateStore(ViewState.SUBMITTING);
  assert.equal(store.get(), ViewState.SUBMITTING);
});

test("subscribers are notified on each transition with state + context", () => {
  const store = createViewStateStore();
  /** @type {any[]} */
  const seen = [];
  store.subscribe((state, context) => seen.push({ state, context }));

  store.set(ViewState.SUBMITTING);
  store.set(ViewState.TRACKING, { jobId: "j9" });

  assert.equal(seen.length, 2);
  assert.deepEqual(seen[0], { state: ViewState.SUBMITTING, context: {} });
  assert.deepEqual(seen[1], { state: ViewState.TRACKING, context: { jobId: "j9" } });
});

test("unsubscribe stops further notifications", () => {
  const store = createViewStateStore();
  let count = 0;
  const off = store.subscribe(() => (count += 1));

  store.set(ViewState.SUBMITTING);
  assert.equal(count, 1);

  off();
  store.set(ViewState.TRACKING);
  assert.equal(count, 1, "listener should not fire after unsubscribe");
});

test("multiple subscribers all fire; context defaults to {}", () => {
  const store = createViewStateStore();
  let a = 0;
  let b = 0;
  store.subscribe(() => (a += 1));
  store.subscribe(() => (b += 1));
  store.set(ViewState.TRACKING);
  assert.equal(a, 1);
  assert.equal(b, 1);
  assert.deepEqual(store.context(), {});
});
