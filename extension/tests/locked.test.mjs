// ui/locked.js: the subscription renew-lock screen (Milestone 6, P3.2).
import "./_stubs.mjs";
import { StubElement, findById, findByClass } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createLockedView } from "../ui/locked.js";

function mount() {
  const container = new StubElement("div");
  let retried = 0;
  const view = createLockedView({
    container,
    billingUrl: "https://nqd.ai",
    onRetry: () => (retried += 1),
  });
  return { container, view, retried: () => retried, retry: findById(container, "locked-retry") };
}

test("renders the given message", () => {
  const h = mount();
  h.view.render("Your subscription has expired.");
  const msg = findByClass(h.container, "locked__message");
  assert.match(msg.textContent, /expired/i);
});

test("the retry button invokes onRetry", () => {
  const h = mount();
  h.retry.click();
  assert.equal(h.retried(), 1);
});

test("setBusy disables the retry button", () => {
  const h = mount();
  h.view.setBusy(true);
  assert.equal(h.retry.disabled, true);
  h.view.setBusy(false);
  assert.equal(h.retry.disabled, false);
});
