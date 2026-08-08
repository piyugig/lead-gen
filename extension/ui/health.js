// The connection indicator: a coloured dot plus a label in the panel header.
//
// It reflects the last GET /health: green (healthy), amber (degraded, e.g. the
// export directory is broken but scraping still works), or red (unhealthy, or the
// backend is unreachable). The rest of the panel reads `serving` to decide whether
// Search may be attempted. This module renders and owns nothing but its two nodes.

import { createLogger } from "../core/log.js";

const log = createLogger("ui.health");

/** @typedef {import("../api/client.js").ApiClient} ApiClient */
/** @typedef {import("../api/client.js").HealthResult} HealthResult */

/**
 * Map a health result to the dot's modifier class and the label text.
 * @param {HealthResult} result
 * @returns {{ tone: "healthy" | "degraded" | "unhealthy", label: string, serving: boolean }}
 */
function present(result) {
  if (!result.reachable) {
    return { tone: "unhealthy", label: "Backend unreachable", serving: false };
  }
  if (result.status === "degraded") {
    return { tone: "degraded", label: "Backend degraded", serving: result.serving };
  }
  if (result.status === "healthy") {
    return { tone: "healthy", label: "Backend healthy", serving: result.serving };
  }
  return { tone: "unhealthy", label: "Backend unhealthy", serving: false };
}

/**
 * Wire a health indicator to its DOM nodes.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.dot     the coloured dot element
 * @param {HTMLElement} deps.label   the text label element
 * @param {ApiClient} deps.client
 * @param {(result: HealthResult) => void} [deps.onChange]  notified after each refresh
 * @returns {{ refresh: () => Promise<HealthResult>, lastResult: () => HealthResult | null }}
 */
export function createHealthIndicator({ dot, label, client, onChange }) {
  /** @type {HealthResult | null} */
  let last = null;

  const setPending = () => {
    dot.className = "health-dot health-dot--pending";
    label.textContent = "Checking…";
  };

  /**
   * Re-probe health and repaint. Never rejects.
   * @returns {Promise<HealthResult>}
   */
  const refresh = async () => {
    setPending();
    const result = await client.health();
    last = result;
    const view = present(result);
    dot.className = `health-dot health-dot--${view.tone}`;
    label.textContent = view.label;
    dot.title = view.label;
    log.debug("health:", view.tone, `(serving=${view.serving})`);
    if (onChange) {
      onChange(result);
    }
    return result;
  };

  return { refresh, lastResult: () => last };
}
