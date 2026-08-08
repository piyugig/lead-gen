// core/auth.js: the bearer-token store (Milestone 6, P2.3).
import "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { clearAuthToken, getAuthToken, setAuthToken } from "../core/auth.js";

test("no token by default", async () => {
  await clearAuthToken();
  assert.equal(await getAuthToken(), null);
});

test("set then get returns the token, trimmed", async () => {
  await setAuthToken("  abc.def.ghi  ");
  assert.equal(await getAuthToken(), "abc.def.ghi");
});

test("clear removes the token", async () => {
  await setAuthToken("xyz.tok.en");
  await clearAuthToken();
  assert.equal(await getAuthToken(), null);
});

test("a blank stored token reads as signed-out", async () => {
  await setAuthToken("   ");
  assert.equal(await getAuthToken(), null);
});
