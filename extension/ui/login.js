// The login screen (Milestone 6, P2.3).
//
// Gates the app until the user is signed in. Today it accepts a development bearer
// token (minted with `scripts/mint_dev_token.py`) so the authenticated API can be
// exercised before NQD's OAuth is live; the "Sign in with NQD" button is where the
// real `chrome.identity.launchWebAuthFlow` login slots in. This view renders and
// collects input only -- the composition root verifies the token against the
// backend and switches views.

import { createLogger } from "../core/log.js";

const log = createLogger("ui.login");

/**
 * @param {string} tag
 * @param {Record<string, string>} [attrs]
 * @param {(Node | string)[]} [children]
 * @returns {HTMLElement}
 */
function h(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    node.setAttribute(key, value);
  }
  for (const child of children) {
    node.append(child);
  }
  return node;
}

/**
 * @typedef {object} LoginView
 * @property {(message: string | null) => void} setError
 * @property {(busy: boolean) => void} setBusy
 * @property {() => void} focus
 * @property {() => void} clear
 */

/**
 * Build the login screen.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.container
 * @param {(token: string) => void} deps.onSubmitToken  called with a non-empty pasted token
 * @returns {LoginView}
 */
export function createLoginView({ container, onSubmitToken }) {
  const nqdButton = /** @type {HTMLButtonElement} */ (
    h("button", { type: "button", class: "button button--primary button--block", disabled: "" }, [
      "Sign in with NQD (coming soon)",
    ])
  );

  const tokenInput = /** @type {HTMLTextAreaElement} */ (
    h("textarea", {
      id: "login-token",
      class: "field__input login__token",
      rows: "3",
      autocomplete: "off",
      spellcheck: "false",
      placeholder: "Paste your access token",
    })
  );

  const signIn = /** @type {HTMLButtonElement} */ (
    h("button", { id: "login-submit", type: "button", class: "button button--primary button--block" }, [
      "Sign in",
    ])
  );

  const errorLine = h("p", { class: "form-error", role: "alert", hidden: "" });

  const card = h("section", { class: "login" }, [
    h("h2", { class: "login__heading" }, ["Sign in"]),
    h("p", { class: "login__intro" }, [
      "Lead Generator is part of your NQD.ai subscription. Sign in to continue.",
    ]),
    nqdButton,
    h("div", { class: "login__divider" }, [h("span", {}, ["or use a developer token"])]),
    h("label", { class: "field__label", for: "login-token" }, ["Access token"]),
    tokenInput,
    signIn,
    errorLine,
    h("p", { class: "field__hint" }, [
      "Developer sign-in for testing before NQD login is live. Generate a token with ",
      h("code", {}, ["scripts/mint_dev_token.py"]),
      ".",
    ]),
  ]);

  container.replaceChildren(card);

  /** @param {string | null} message */
  const setError = (message) => {
    if (message) {
      errorLine.textContent = message;
      errorLine.hidden = false;
    } else {
      errorLine.textContent = "";
      errorLine.hidden = true;
    }
  };

  /** @param {boolean} busy */
  const setBusy = (busy) => {
    signIn.disabled = busy;
    tokenInput.disabled = busy;
    signIn.textContent = busy ? "Signing in…" : "Sign in";
  };

  signIn.addEventListener("click", () => {
    const token = tokenInput.value.trim();
    if (token === "") {
      setError("Paste your access token to sign in.");
      tokenInput.focus();
      return;
    }
    setError(null);
    log.debug("submitting token for verification");
    onSubmitToken(token);
  });

  return {
    setError,
    setBusy,
    focus() {
      tokenInput.focus();
    },
    clear() {
      tokenInput.value = "";
      setError(null);
      setBusy(false);
    },
  };
}
