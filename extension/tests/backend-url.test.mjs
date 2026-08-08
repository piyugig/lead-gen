// core/config.js URL rules + ui/settings.js permission flow.
//
// This is the seam that decides which backend the extension will talk to, so the
// tests are mostly about what it *refuses*. Two rules carry real weight:
//
//   - a remote backend must be https, because every request carries the user's
//     bearer token and plain http would put it on the wire in the clear;
//   - a remote backend is only saved once Chrome has actually granted access to
//     it, so a URL that cannot be reached is never left in storage looking as
//     though it worked.
import "./_stubs.mjs";
import { StubElement } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  hostPermissionFor,
  isLocalHost,
  needsHostPermission,
  parseBackendBaseUrl,
} from "../core/config.js";
import { createSettings } from "../ui/settings.js";

// --- URL rules --------------------------------------------------------------

test("http is accepted on the local machine", () => {
  // How a single-user install has always worked, and must keep working.
  assert.deepEqual(parseBackendBaseUrl("http://127.0.0.1:8000"), {
    ok: true,
    value: "http://127.0.0.1:8000",
  });
  assert.equal(parseBackendBaseUrl("http://localhost:8000").ok, true);
});

test("https is accepted anywhere", () => {
  // A hosted deployment, or a tunnel to a machine with no public address.
  assert.deepEqual(parseBackendBaseUrl("https://api.nqd.ai"), {
    ok: true,
    value: "https://api.nqd.ai",
  });
  assert.equal(parseBackendBaseUrl("https://abc-123.trycloudflare.com").ok, true);
  assert.equal(parseBackendBaseUrl("https://192.168.1.29:8443").ok, true);
});

test("plain http to another machine is refused, with the reason", () => {
  // The rule that matters: the token would travel readable by anything in between.
  const result = parseBackendBaseUrl("http://192.168.1.29:8000");

  assert.equal(result.ok, false);
  assert.match(result.error, /https/);
  assert.match(result.error, /token/);
});

test("a non-http scheme is refused", () => {
  assert.equal(parseBackendBaseUrl("ftp://example.com").ok, false);
  assert.equal(parseBackendBaseUrl("file:///etc/passwd").ok, false);
});

test("blank and malformed input are refused", () => {
  assert.equal(parseBackendBaseUrl("").ok, false);
  assert.equal(parseBackendBaseUrl("   ").ok, false);
  assert.equal(parseBackendBaseUrl("not a url").ok, false);
});

test("paths and trailing slashes are stripped", () => {
  // The stored value is a base the API prefix is appended to; a stray path would
  // produce `https://host/api/v1/api/v1/...`.
  assert.equal(parseBackendBaseUrl("https://api.nqd.ai/").value, "https://api.nqd.ai");
  assert.equal(parseBackendBaseUrl("https://api.nqd.ai/some/path").value, "https://api.nqd.ai");
});

test("local hosts are recognised, including IPv6 loopback", () => {
  assert.equal(isLocalHost("127.0.0.1"), true);
  assert.equal(isLocalHost("localhost"), true);
  assert.equal(isLocalHost("[::1]"), true);
  assert.equal(isLocalHost("api.nqd.ai"), false);
});

test("only remote backends need a permission", () => {
  // Local origins are declared in the manifest, so asking again would be noise.
  assert.equal(needsHostPermission("http://127.0.0.1:8000"), false);
  assert.equal(needsHostPermission("https://api.nqd.ai"), true);
});

test("the permission asked for is scoped to that one origin", () => {
  // Never a wildcard: the panel should reach the backend someone chose, and
  // nothing else.
  assert.equal(hostPermissionFor("https://api.nqd.ai"), "https://api.nqd.ai/*");
  assert.equal(hostPermissionFor("https://host.test:8443"), "https://host.test:8443/*");
});

// --- The save flow ----------------------------------------------------------

function mountSettings({ contains = false, grant = true } = {}) {
  const asked = [];
  const permissions = {
    async contains({ origins }) {
      asked.push({ kind: "contains", origins });
      return contains;
    },
    async request({ origins }) {
      asked.push({ kind: "request", origins });
      return grant;
    },
  };
  const input = new StubElement("input");
  const saveButton = new StubElement("button");
  const message = new StubElement("p");
  let savedCalls = 0;
  createSettings({
    section: new StubElement("section"),
    input,
    saveButton,
    message,
    onSaved: async () => {
      savedCalls += 1;
    },
    permissions,
  });
  return { input, saveButton, message, asked, saved: () => savedCalls };
}

/**
 * Click Save and wait for the outcome to actually land.
 *
 * The click handler is fire-and-forget (`void save()`), so waiting a fixed few
 * milliseconds would let a slow save finish during the *next* test — passing or
 * failing for reasons that have nothing to do with the case under test. Every
 * path through `save()` ends by writing a message, so that is the signal.
 */
async function clickSave(view) {
  view.message.textContent = "";
  view.saveButton.click();
  for (let i = 0; i < 500; i += 1) {
    if (view.message.textContent) return;
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  throw new Error("Save never reported an outcome.");
}

test("a local URL is saved without asking Chrome for anything", async () => {
  const view = mountSettings();
  view.input.value = "http://127.0.0.1:8000";

  await clickSave(view);

  assert.deepEqual(view.asked, [], "the manifest already covers local addresses");
  assert.equal(view.saved(), 1);
  assert.match(view.message.textContent, /Saved/);
});

test("a remote URL asks Chrome for access to exactly that origin", async () => {
  const view = mountSettings({ contains: false, grant: true });
  view.input.value = "https://api.nqd.ai";

  await clickSave(view);

  assert.deepEqual(view.asked, [
    { kind: "contains", origins: ["https://api.nqd.ai/*"] },
    { kind: "request", origins: ["https://api.nqd.ai/*"] },
  ]);
  assert.equal(view.saved(), 1);
});

test("an already-granted origin is not asked for again", async () => {
  const view = mountSettings({ contains: true });
  view.input.value = "https://api.nqd.ai";

  await clickSave(view);

  assert.deepEqual(
    view.asked.map((call) => call.kind),
    ["contains"],
    "re-prompting a user who already said yes trains them to click through prompts"
  );
});

test("a refused permission does not change the backend", async () => {
  // The failure this prevents: a URL saved, then every later request failing with
  // an opaque network error that looks like the backend is down.
  const view = mountSettings({ contains: false, grant: false });
  view.input.value = "https://api.nqd.ai";

  await clickSave(view);

  assert.equal(view.saved(), 0, "onSaved must not run when the panel cannot reach it");
  assert.match(view.message.textContent, /did not grant access/);
});

test("an invalid URL never reaches the permission prompt", async () => {
  const view = mountSettings();
  view.input.value = "http://192.168.1.29:8000";

  await clickSave(view);

  assert.deepEqual(view.asked, []);
  assert.equal(view.saved(), 0);
  assert.match(view.message.textContent, /https/);
});
