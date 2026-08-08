// The subscription renew-lock screen (Milestone 6, P3.2).
//
// Shown when the backend answers 402: the user is signed in but has no active
// subscription (never subscribed, or it lapsed). It explains the situation, links
// to NQD.ai to renew, and offers a retry (re-check after paying). The composition
// root owns the retry/logout behaviour; this view only renders.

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
 * @typedef {object} LockedView
 * @property {(message: string) => void} render
 * @property {(busy: boolean) => void} setBusy
 */

/**
 * Build the renew-lock screen.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.container
 * @param {string} deps.billingUrl   where "Renew" sends the user
 * @param {() => void} deps.onRetry   re-check the subscription after paying
 * @returns {LockedView}
 */
export function createLockedView({ container, billingUrl, onRetry }) {
  const message = h("p", { class: "locked__message" }, [
    "An active subscription is required to use Lead Generator.",
  ]);
  const retry = /** @type {HTMLButtonElement} */ (
    h("button", { id: "locked-retry", type: "button", class: "button button--block" }, [
      "I've renewed — check again",
    ])
  );

  const card = h("section", { class: "locked" }, [
    h("h2", { class: "locked__heading" }, ["Subscription needed"]),
    message,
    h("a", { class: "button button--primary button--block", href: billingUrl, target: "_blank", rel: "noopener" }, [
      "Renew at NQD.ai",
    ]),
    retry,
  ]);

  container.replaceChildren(card);

  retry.addEventListener("click", () => onRetry());

  return {
    /** @param {string} text */
    render(text) {
      message.textContent = text;
    },
    /** @param {boolean} busy */
    setBusy(busy) {
      retry.disabled = busy;
      retry.textContent = busy ? "Checking…" : "I've renewed — check again";
    },
  };
}
