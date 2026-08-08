// The live job-status view.
//
// Renders one SearchStatus into the status region: the query, a status badge,
// the running lead count, elapsed time, and any message or error. While the job
// is active it offers Cancel; once terminal it summarises the outcome and offers a
// New search. It is a pure renderer -- the poller feeds it statuses, and it calls
// back to the composition root for Cancel / New search rather than acting itself.

import { createLogger } from "../core/log.js";
import { isTerminalStatus } from "./state.js";

const log = createLogger("ui.status");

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
 * Format a number of seconds as "M:SS".
 * @param {number} totalSeconds
 * @returns {string}
 */
function formatDuration(totalSeconds) {
  const whole = Math.max(0, Math.floor(totalSeconds));
  const minutes = Math.floor(whole / 60);
  const seconds = String(whole % 60).padStart(2, "0");
  return `${minutes}:${seconds}`;
}

/**
 * Elapsed seconds for a job: its final duration once finished, otherwise the time
 * since it started (0 while still pending).
 * @param {SearchStatus} status
 * @returns {number}
 */
function computeElapsed(status) {
  if (status.finishedAt && typeof status.durationSeconds === "number") {
    return status.durationSeconds;
  }
  if (status.startedAt) {
    const started = Date.parse(status.startedAt);
    if (!Number.isNaN(started)) {
      return (Date.now() - started) / 1000;
    }
  }
  return 0;
}

/**
 * Human summary line for a terminal job.
 * @param {SearchStatus} status
 * @returns {string}
 */
function terminalSummary(status) {
  const n = status.leadsFound;
  const leads = `${n} lead${n === 1 ? "" : "s"}`;
  switch (status.status) {
    case "completed":
      return `Completed — ${leads} found.`;
    case "partial":
      return status.query.expand
        ? `Partial — ${leads} found; not every nearby area could be covered.`
        : `Partial — ${leads} found before the scrape was interrupted.`;
    case "cancelled":
      return `Cancelled — ${leads} found before you stopped it.`;
    case "failed":
      return "The search failed.";
    default:
      return "";
  }
}

/**
 * @typedef {object} StatusView
 * @property {(status: SearchStatus, opts?: { reconnecting?: boolean }) => void} render
 * @property {() => void} showLoading
 * @property {() => void} showReconnecting
 * @property {() => void} setCancelling
 * @property {() => void} clear
 */

/**
 * Build the status view.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.container
 * @param {() => void} deps.onCancel
 * @param {() => void} deps.onNewSearch
 * @returns {StatusView}
 */
export function createStatusView({ container, onCancel, onNewSearch }) {
  /** @type {SearchStatus | null} */
  let lastStatus = null;
  let cancelling = false;
  // A line describing what this browser is doing for the job right now
  // (Milestone 7). Null in server-execution mode, where nothing local happens.
  let scrapeActivity = null;

  /**
   * @param {SearchStatus} status
   * @param {{ reconnecting?: boolean }} [opts]
   */
  function render(status, opts = {}) {
    lastStatus = status;
    const terminal = isTerminalStatus(status.status);
    if (terminal) {
      cancelling = false;
    }

    const card = make("div", "status-card");

    const title = `${status.query.category} · ${status.query.location}`;
    card.append(make("h2", "status-card__heading", title));

    // Flag an expanding search so the ticking count and any "areas skipped" message
    // read in context. A this-location-only search shows no tag.
    if (status.query.expand) {
      card.append(make("p", "status-card__tag", "Expanding search — covering nearby areas to reach your target."));
    }

    // What this browser is doing right now. Shown only while the job is live: on a
    // finished job it would describe work that is over, which reads as a stall.
    if (scrapeActivity && !terminal) {
      card.append(make("p", "status-card__activity", scrapeActivity));
    }

    // Badge + (while active) a spinner.
    const header = make("div", "status-card__row");
    header.append(make("span", `status-badge status-badge--${status.status}`, status.status));
    if (!terminal) {
      header.append(make("span", "spinner", ""));
    }
    card.append(header);

    // Lead count -- the number that ticks up while running.
    const count = make("p", "leads-count");
    count.append(
      make("span", "leads-count__n", String(status.leadsFound)),
      make("span", "leads-count__label", ` lead${status.leadsFound === 1 ? "" : "s"} found`),
    );
    card.append(count);

    // Elapsed time.
    card.append(make("p", "status-card__meta", `Elapsed ${formatDuration(computeElapsed(status))}`));

    // A transient message from the backend (e.g. "Search started.").
    if (status.message) {
      card.append(make("p", "status-card__note", status.message));
    }

    // Terminal outcome / failure detail.
    if (terminal) {
      card.append(make("p", "status-card__summary-line", terminalSummary(status)));
      if (status.status === "failed" && status.errorMessage) {
        const err = make("p", "status-error");
        err.append(
          make("span", "status-error__code", status.errorCode ?? "ERROR"),
          make("span", "status-error__msg", ` ${status.errorMessage}`),
        );
        card.append(err);
      }
    }

    // A reconnecting note when a poll transiently failed.
    if (opts.reconnecting) {
      card.append(make("p", "status-card__reconnecting", "Reconnecting to the backend…"));
    }

    // Actions.
    if (terminal) {
      const newSearch = make("button", "button button--block", "New search");
      newSearch.addEventListener("click", () => onNewSearch());
      card.append(newSearch);
    } else {
      const cancel = make("button", "button button--block button--danger", cancelling ? "Cancelling…" : "Cancel");
      cancel.disabled = cancelling;
      cancel.addEventListener("click", () => {
        cancelling = true;
        onCancel();
        render(status); // repaint the button into its "Cancelling…" state
      });
      card.append(cancel);
    }

    container.replaceChildren(card);
  }

  return {
    render,
    showLoading() {
      const card = make("div", "status-card");
      card.append(make("div", "status-card__row", "Loading job…"), make("span", "spinner", ""));
      container.replaceChildren(card);
    },
    showReconnecting() {
      if (lastStatus) {
        render(lastStatus, { reconnecting: true });
      }
    },
    /**
     * Set (or clear, with null) the line describing local scraping activity.
     *
     * Repaints immediately so progress from the worker is visible between the
     * poller's ticks, which are seconds apart.
     * @param {string | null} activity
     */
    setScrapeActivity(activity) {
      if (activity === scrapeActivity) {
        return;
      }
      scrapeActivity = activity;
      if (lastStatus) {
        render(lastStatus);
      }
    },
    setCancelling() {
      cancelling = true;
      if (lastStatus) {
        render(lastStatus);
      }
      log.debug("cancel requested");
    },
    clear() {
      lastStatus = null;
      cancelling = false;
      scrapeActivity = null;
      container.replaceChildren();
    },
  };
}
