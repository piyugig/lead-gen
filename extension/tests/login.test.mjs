// ui/login.js: the login screen -- dev-token entry, submit, validation (M6, P2.3).
import "./_stubs.mjs";
import { StubElement, findById, findByClass, makeEvent } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createLoginView } from "../ui/login.js";

function mount() {
  const container = new StubElement("div");
  /** @type {string[]} */
  const submitted = [];
  const view = createLoginView({ container, onSubmitToken: (t) => submitted.push(t) });
  return {
    container,
    view,
    submitted,
    token: findById(container, "login-token"),
    signIn: findById(container, "login-submit"),
    error: findByClass(container, "form-error"),
  };
}

test("renders a token field and a sign-in button", () => {
  const h = mount();
  assert.ok(h.token, "token field present");
  assert.ok(h.signIn, "sign-in button present");
});

test("a blank token shows an error and does not submit", () => {
  const h = mount();
  h.token.value = "   ";
  h.signIn.dispatchEvent(makeEvent("click"));
  assert.equal(h.submitted.length, 0);
  assert.equal(h.error.hidden, false);
  assert.match(h.error.textContent, /token/i);
});

test("a pasted token is submitted, trimmed", () => {
  const h = mount();
  h.token.value = "  header.payload.signature  ";
  h.signIn.dispatchEvent(makeEvent("click"));
  assert.deepEqual(h.submitted, ["header.payload.signature"]);
});

test("setError shows then clears the message", () => {
  const h = mount();
  h.view.setError("nope");
  assert.equal(h.error.hidden, false);
  h.view.setError(null);
  assert.equal(h.error.hidden, true);
});

test("setBusy disables the button and the field", () => {
  const h = mount();
  h.view.setBusy(true);
  assert.equal(h.signIn.disabled, true);
  assert.equal(h.token.disabled, true);
  h.view.setBusy(false);
  assert.equal(h.signIn.disabled, false);
});
