// ui/status.js: badge, live count, expanding-search tag, terminal summaries.
import "./_stubs.mjs";
import { StubElement, findByClass } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createStatusView } from "../ui/status.js";

function status(overrides = {}) {
  return {
    jobId: "j1",
    status: "running",
    query: { category: "dentist", location: "Jaipur", maxResults: 50, providers: [], expand: false },
    leadsFound: 3,
    createdAt: "2026-01-01T00:00:00Z",
    startedAt: null,
    finishedAt: null,
    durationSeconds: null,
    message: null,
    errorCode: null,
    errorMessage: null,
    ...overrides,
  };
}

function mount() {
  const container = new StubElement("div");
  let cancelled = 0;
  let newSearch = 0;
  const view = createStatusView({
    container,
    onCancel: () => (cancelled += 1),
    onNewSearch: () => (newSearch += 1),
  });
  return { container, view, counts: () => ({ cancelled, newSearch }) };
}

test("renders the badge and the live lead count", () => {
  const m = mount();
  m.view.render(status({ status: "running", leadsFound: 5 }));

  const badge = findByClass(m.container, "status-badge--running");
  assert.ok(badge, "running badge present");
  assert.equal(badge.textContent, "running");

  const count = findByClass(m.container, "leads-count");
  assert.match(count.textContent, /5 leads found/);
});

test("expanding search shows the expanding tag", () => {
  const m = mount();
  m.view.render(status({ query: { ...status().query, expand: true } }));
  const tag = findByClass(m.container, "status-card__tag");
  assert.ok(tag, "expanding tag present");
  assert.match(tag.textContent, /Expanding search/i);
});

test("no tag on a this-location-only search", () => {
  const m = mount();
  m.view.render(status({ query: { ...status().query, expand: false } }));
  assert.equal(findByClass(m.container, "status-card__tag"), null);
});

test("PARTIAL summary is expansion-aware vs this-location-only", () => {
  const expandView = mount();
  expandView.view.render(
    status({ status: "partial", leadsFound: 12, query: { ...status().query, expand: true } }),
  );
  const expandSummary = findByClass(expandView.container, "status-card__summary-line");
  assert.match(expandSummary.textContent, /not every nearby area could be covered/i);

  const onlyView = mount();
  onlyView.view.render(
    status({ status: "partial", leadsFound: 12, query: { ...status().query, expand: false } }),
  );
  const onlySummary = findByClass(onlyView.container, "status-card__summary-line");
  assert.match(onlySummary.textContent, /before the scrape was interrupted/i);
});

test("completed summary pluralises correctly (1 lead)", () => {
  const m = mount();
  m.view.render(status({ status: "completed", leadsFound: 1 }));
  const summary = findByClass(m.container, "status-card__summary-line");
  assert.match(summary.textContent, /Completed — 1 lead found/);
});

test("failed status renders the error code and message", () => {
  const m = mount();
  m.view.render(status({ status: "failed", errorCode: "SCRAPE_FAILED", errorMessage: "boom" }));
  const err = findByClass(m.container, "status-error");
  assert.ok(err);
  assert.match(err.textContent, /SCRAPE_FAILED/);
  assert.match(err.textContent, /boom/);
});

test("terminal state offers New search; active state offers Cancel", () => {
  const active = mount();
  active.view.render(status({ status: "running" }));
  const cancelBtn = findByClass(active.container, "button--danger");
  assert.ok(cancelBtn, "cancel button while active");
  cancelBtn.dispatchEvent({ type: "click", preventDefault() {} });
  assert.equal(active.counts().cancelled, 1);

  const done = mount();
  done.view.render(status({ status: "completed", leadsFound: 4 }));
  const newBtn = findByClass(done.container, "button--block");
  assert.ok(newBtn);
  newBtn.dispatchEvent({ type: "click", preventDefault() {} });
  assert.equal(done.counts().newSearch, 1);
});
