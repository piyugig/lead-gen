// The results view: the leads a finished job produced.
//
// On a terminal job it fetches GET /search/{id}/results and renders one card per
// lead (all fields), plus an Export Excel button. The side panel is narrow, so a
// card list reads far better than a wide horizontal table. Handles the empty case
// (a completed search that found nothing) and the export button's own busy/error
// states. It renders into the results region, below the status card.

import { createLogger } from "../core/log.js";

const log = createLogger("ui.results");

/** @typedef {import("../api/client.js").ApiClient} ApiClient */
/** @typedef {import("../api/types.js").Lead} Lead */
/** @typedef {import("../api/types.js").SearchStatus} SearchStatus */

/**
 * @param {string} tag
 * @param {string} [className]
 * @param {string} [text]
 * @returns {HTMLElement}
 */
function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

/**
 * A labelled field row, or null when the value is empty.
 * @param {string} label
 * @param {string | null | undefined} value
 * @returns {HTMLElement | null}
 */
function field(label, value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const row = make("div", "lead-field");
  row.append(make("span", "lead-field__label", label), make("span", "lead-field__value", String(value)));
  return row;
}

/**
 * A field whose value is a link (email/website), or null when empty.
 * @param {string} label
 * @param {string | null} value
 * @param {string} href
 * @returns {HTMLElement | null}
 */
function linkField(label, value, href) {
  if (!value) {
    return null;
  }
  const row = make("div", "lead-field");
  const link = /** @type {HTMLAnchorElement} */ (make("a", "lead-field__link", value));
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  row.append(make("span", "lead-field__label", label), link);
  return row;
}

// Social platforms rendered on a lead card, in a fixed display order. Labels are
// plain text (no icon fonts -- the extension CSP blocks external font/icon loads).
const _SOCIAL_ORDER = ["instagram", "whatsapp", "linkedin", "facebook", "twitter", "youtube"];
/** @type {Record<string, string>} */
const _SOCIAL_LABELS = {
  instagram: "Instagram",
  whatsapp: "WhatsApp",
  linkedin: "LinkedIn",
  facebook: "Facebook",
  twitter: "Twitter",
  youtube: "YouTube",
};

/**
 * A row of social-profile links for a lead, or null when there are none.
 * @param {Object.<string, string>} socials  {platform: url}
 * @returns {HTMLElement | null}
 */
function socialRow(socials) {
  if (!socials || typeof socials !== "object") {
    return null;
  }
  const present = _SOCIAL_ORDER.filter((platform) => typeof socials[platform] === "string" && socials[platform] !== "");
  if (present.length === 0) {
    return null;
  }
  const row = make("div", "lead-socials");
  for (const platform of present) {
    const label = _SOCIAL_LABELS[platform] ?? platform;
    const link = /** @type {HTMLAnchorElement} */ (make("a", "lead-social", label));
    link.href = socials[platform];
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.setAttribute("aria-label", `${label} profile`);
    row.append(link);
  }
  return row;
}

/**
 * Build one lead card.
 * @param {Lead} lead
 * @returns {HTMLElement}
 */
function leadCard(lead) {
  const card = make("article", "lead-card");

  const head = make("div", "lead-card__head");
  head.append(make("h3", "lead-card__name", lead.name));
  head.append(make("span", `status-badge status-badge--lead-${lead.status}`, lead.status.replace("_", " ")));
  card.append(head);

  if (lead.category) {
    card.append(make("p", "lead-card__category", lead.category));
  }

  if (typeof lead.rating === "number") {
    const reviews = typeof lead.reviewsCount === "number" ? ` (${lead.reviewsCount})` : "";
    card.append(make("p", "lead-card__rating", `★ ${lead.rating}${reviews}`));
  }

  const body = make("div", "lead-card__body");
  const extraEmails = lead.emails.filter((email) => email !== lead.primaryEmail);
  const rows = [
    field("Phone", lead.phone),
    linkField("Email", lead.primaryEmail, `mailto:${lead.primaryEmail}`),
    extraEmails.length > 0 ? field("More emails", extraEmails.join(", ")) : null,
    linkField("Website", lead.website, lead.website ?? "#"),
    field("Address", lead.address),
    field("City", lead.city),
    field("Source", lead.source),
  ].filter((row) => row !== null);
  body.append(...rows);
  card.append(body);

  const socials = socialRow(lead.socials);
  if (socials) {
    card.append(socials);
  }

  return card;
}

/**
 * @typedef {object} ResultsView
 * @property {(jobId: string, status: SearchStatus) => Promise<void>} load
 * @property {() => void} clear
 */

/**
 * Build the results view.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.container
 * @param {ApiClient} deps.client
 * @param {(jobId: string) => Promise<void>} deps.onExport
 * @returns {ResultsView}
 */
export function createResultsView({ container, client, onExport }) {
  /**
   * Render the header (count + export) and the lead cards (or an empty note).
   * @param {string} jobId
   * @param {number} count
   * @param {Lead[]} leads
   * @param {SearchStatus} status
   */
  function render(jobId, count, leads, status) {
    container.replaceChildren();

    const header = make("div", "results-header");
    const noun = `${count} lead${count === 1 ? "" : "s"}`;
    header.append(make("h2", "results-header__count", noun));

    const exportButton = /** @type {HTMLButtonElement} */ (
      make("button", "button button--primary", "Export Excel")
    );
    exportButton.disabled = count === 0;
    const exportError = make("p", "results-export-error");
    exportError.hidden = true;

    exportButton.addEventListener("click", () => {
      exportError.hidden = true;
      exportButton.disabled = true;
      const original = exportButton.textContent;
      exportButton.textContent = "Exporting…";
      void onExport(jobId)
        .catch((error) => {
          exportError.textContent = error?.message ?? "Export failed.";
          exportError.hidden = false;
        })
        .finally(() => {
          exportButton.textContent = original;
          exportButton.disabled = count === 0;
        });
    });
    header.append(exportButton);
    container.append(header, exportError);

    if (count === 0) {
      const empty =
        status.status === "failed"
          ? "The search failed before any leads were saved."
          : "No leads were found for this search.";
      container.append(make("p", "results-empty", empty));
      return;
    }

    const list = make("div", "lead-list");
    for (const lead of leads) {
      list.append(leadCard(lead));
    }
    container.append(list);
  }

  return {
    async load(jobId, status) {
      container.replaceChildren(make("p", "results-loading", "Loading leads…"));
      try {
        const results = await client.getResults(jobId);
        log.debug("loaded", results.count, "leads for", jobId);
        render(jobId, results.count, results.leads, status);
      } catch (error) {
        container.replaceChildren(
          make("p", "results-export-error", error?.message ?? "Could not load the leads."),
        );
      }
    },
    clear() {
      container.replaceChildren();
    },
  };
}
