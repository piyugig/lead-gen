// The first-run disclosure and consent screen (Milestone 7, conditions C2 + C4).
//
// Shown once, before this browser ever scrapes anything, and it must be read
// before it can be dismissed.
//
// Two obligations meet here, and neither is decoration:
//
// **C2 -- say what the extension does.** Chrome Web Store policy (enforced from
// 2026-08-01) requires all data collection to be prominently disclosed with the
// user's affirmative, informed consent, and reading the page the user is on is
// permitted only as a feature described plainly. So this screen states, in the
// product, that the extension reads business listings from map pages in this
// browser and sends them to the operator's server.
//
// **C4 -- say whose account is exposed.** The scrape runs in the user's own signed-in
// browser, so the activity is associated with *their* Google account and any rate
// limiting lands on them, not on the operator. That is a real transfer of risk from
// the business to the customer. Burying it in a policy document would be the kind
// of thing that is technically disclosed and practically hidden, so it is the
// second thing on the screen, in plain words.
//
// The consent is recorded per installation. Withdrawing it is possible from
// settings; a user who declines simply cannot use the client-scraping mode.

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
 * @typedef {object} DisclosureView
 * @property {() => void} show
 * @property {() => void} hide
 * @property {(busy: boolean) => void} setBusy
 */

/**
 * Build the disclosure screen.
 *
 * @param {HTMLElement} root The region to render into.
 * @param {object} handlers
 * @param {() => void} handlers.onAccept
 * @param {() => void} handlers.onDecline
 * @returns {DisclosureView}
 */
export function createDisclosureView(root, { onAccept, onDecline }) {
  const accept = h("button", { id: "disclosure-accept", class: "button", type: "button" }, [
    "I understand — continue",
  ]);
  const decline = h("button", { id: "disclosure-decline", class: "button button--ghost", type: "button" }, [
    "Not now",
  ]);

  accept.disabled = true;

  const confirm = h("input", { id: "disclosure-confirm", type: "checkbox" });
  // Gating the button on an explicit tick is what makes the consent affirmative
  // rather than incidental: a user cannot continue by reflexively clicking past it.
  confirm.addEventListener("change", () => {
    accept.disabled = !confirm.checked;
  });

  accept.addEventListener("click", () => {
    // Checked here as well as enforced by `disabled`. Belt and braces is warranted
    // for a consent gate specifically: this is the record that the user was told
    // what runs in their browser and under their account, and it should not rest
    // on an attribute being honoured.
    if (!confirm.checked) return;
    onAccept();
  });
  decline.addEventListener("click", () => onDecline());

  root.replaceChildren(
    h("div", { class: "disclosure" }, [
      h("h2", { class: "disclosure__title" }, ["Before your first search"]),

      h("p", { class: "disclosure__lead" }, [
        "This extension collects business leads by reading map search results ",
        "in this browser, and sending what it reads to your Lead Generator server.",
      ]),

      h("ul", { class: "disclosure__list" }, [
        h("li", {}, [
          h("strong", {}, ["What it reads: "]),
          "the business listings on the map results page — name, category, phone, ",
          "website, address and rating. Nothing else on the page, and nothing from ",
          "any other tab.",
        ]),
        h("li", {}, [
          h("strong", {}, ["Where it goes: "]),
          "to the Lead Generator backend you are signed in to, where the leads are ",
          "stored under your account so you can export them.",
        ]),
        h("li", {}, [
          h("strong", {}, ["What it does not do: "]),
          "it does not read your browsing history, your other tabs, your passwords, ",
          "or anything you type.",
        ]),
      ]),

      h("div", { class: "disclosure__warning" }, [
        h("h3", { class: "disclosure__warning-title" }, ["This runs in your own browser session"]),
        h("p", {}, [
          "Searches open a map page in a tab here, while you are signed in to your ",
          "own Google account. That means the activity is associated with ",
          h("strong", {}, ["your account, not the server's"]),
          ". If you run very large or very frequent searches, Google may rate-limit ",
          "or temporarily block ",
          h("strong", {}, ["your account"]),
          " — the same way it would if you browsed that quickly by hand.",
        ]),
        h("p", {}, [
          "This is the trade for searches that are not throttled by a shared server ",
          "address. If you would rather not take it on, use the OpenStreetMap ",
          "provider instead, which is fetched by the server and never touches your ",
          "browser or your accounts.",
        ]),
      ]),

      h("label", { class: "disclosure__confirm", for: "disclosure-confirm" }, [
        confirm,
        h("span", {}, ["I understand that searches run in this browser, using my own account."]),
      ]),

      h("div", { class: "disclosure__actions" }, [accept, decline]),
    ])
  );

  return {
    show() {
      root.hidden = false;
    },
    hide() {
      root.hidden = true;
    },
    setBusy(busy) {
      accept.disabled = busy || !confirm.checked;
      decline.disabled = busy;
    },
  };
}
