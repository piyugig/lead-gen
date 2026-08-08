// ui/disclosure.js + core/consent.js: the first-run screen for client scraping.
//
// This is not an ordinary view test. The screen exists to satisfy two Chrome Web
// Store conditions -- disclose what is collected (C2) and disclose that the scrape
// runs in the user's own signed-in session (C4) -- so the assertions are about
// *what it says* and *that it cannot be skipped*, not about markup shape. A
// refactor that quietly drops the account-risk paragraph would pass a structural
// test and fail this one, which is the point.
import "./_stubs.mjs";
import { findById, makeEvent } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createDisclosureView } from "../ui/disclosure.js";
import {
  DISCLOSURE_VERSION,
  grantScrapeConsent,
  hasScrapeConsent,
  revokeScrapeConsent,
} from "../core/consent.js";

function mount() {
  const root = document.createElement("section");
  const calls = { accepted: 0, declined: 0 };
  const view = createDisclosureView(root, {
    onAccept: () => (calls.accepted += 1),
    onDecline: () => (calls.declined += 1),
  });
  return { root, view, calls };
}

function text(root) {
  return (root.textContent || "").toLowerCase();
}

test("it says what is read and where it goes", async () => {
  const { root } = mount();

  const body = text(root);

  assert.match(body, /business listings|business leads/);
  assert.match(body, /server/);
});

test("it says the scrape runs in the user's own browser and account", async () => {
  // Condition C4. This is a real transfer of risk from the operator to the
  // customer, so it must be stated in the product, not only in a policy page.
  const { root } = mount();

  const body = text(root);

  assert.match(body, /your own google account|your account/);
  assert.match(body, /rate-limit|block/);
});

test("it names the alternative that avoids the risk", async () => {
  // A disclosure the user cannot act on is a warning, not a choice.
  const { root } = mount();

  assert.match(text(root), /openstreetmap/);
});

test("consent cannot be given without an explicit tick", async () => {
  const { root, calls } = mount();
  const accept = findById(root, "disclosure-accept");

  accept.click();

  assert.equal(accept.disabled, true);
  assert.equal(calls.accepted, 0, "clicking past the screen must not consent");
});

test("ticking the box enables accepting", async () => {
  const { root, calls } = mount();
  const confirm = findById(root, "disclosure-confirm");
  const accept = findById(root, "disclosure-accept");

  confirm.checked = true;
  confirm.dispatchEvent(makeEvent("change"));
  accept.click();

  assert.equal(accept.disabled, false);
  assert.equal(calls.accepted, 1);
});

test("declining is always available", async () => {
  const { root, calls } = mount();

  findById(root, "disclosure-decline").click();

  assert.equal(calls.declined, 1);
});

test("consent is recorded and read back", async () => {
  await revokeScrapeConsent();
  assert.equal(await hasScrapeConsent(), false);

  await grantScrapeConsent("2026-07-29T00:00:00Z");

  assert.equal(await hasScrapeConsent(), true);
});

test("a bumped disclosure version invalidates old consent", async () => {
  // Changed data practices must be disclosed again rather than inherited from a
  // version of the text the user never saw.
  await grantScrapeConsent();
  await chrome.storage.local.set({
    "leadgen:scrapeConsent": { version: DISCLOSURE_VERSION + 1, acceptedAt: "x" },
  });

  assert.equal(await hasScrapeConsent(), false);
});

test("consent can be withdrawn", async () => {
  await grantScrapeConsent();

  await revokeScrapeConsent();

  assert.equal(await hasScrapeConsent(), false);
});
