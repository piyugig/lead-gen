// The panel's view-state machine.
//
// One explicit state at a time (design section 6): the panel renders from it, so
// it can never show a stale mix of form + status. This is a tiny observable store
// -- set a state (with optional context), and subscribers repaint. Transitions
// themselves are decided by the composition root; this just holds and broadcasts.

import { createLogger } from "../core/log.js";

const log = createLogger("ui.state");

/**
 * The phases the panel moves through. The specific terminal job status
 * (completed/partial/failed/cancelled) is a detail of the tracked job rendered
 * within TRACKING/TERMINAL, not a separate view state.
 * @readonly
 * @enum {string}
 */
export const ViewState = Object.freeze({
  /** The search form is shown and enabled. */
  IDLE: "idle",
  /** A submission is in flight; the form is disabled. */
  SUBMITTING: "submitting",
  /** A job is being observed (live polling + status). */
  TRACKING: "tracking",
});

/**
 * The job statuses that will never change again -- polling stops on these.
 * Mirrors the backend JobStatus.is_terminal.
 * @type {ReadonlySet<string>}
 */
const TERMINAL_STATUSES = new Set(["completed", "partial", "failed", "cancelled"]);

/**
 * @param {string} jobStatus
 * @returns {boolean} whether the job has reached a final state
 */
export function isTerminalStatus(jobStatus) {
  return TERMINAL_STATUSES.has(jobStatus);
}

/**
 * @typedef {object} ViewStateStore
 * @property {() => string} get                       current state
 * @property {() => Record<string, unknown>} context  data attached to the current state
 * @property {(next: string, context?: Record<string, unknown>) => void} set
 * @property {(listener: (state: string, context: Record<string, unknown>) => void) => (() => void)} subscribe
 */

/**
 * Create a view-state store.
 * @param {string} [initial]
 * @returns {ViewStateStore}
 */
export function createViewStateStore(initial = ViewState.IDLE) {
  let state = initial;
  /** @type {Record<string, unknown>} */
  let context = {};
  /** @type {Set<(state: string, context: Record<string, unknown>) => void>} */
  const listeners = new Set();

  return {
    get: () => state,
    context: () => context,
    set(next, ctx = {}) {
      state = next;
      context = ctx;
      log.debug("->", next, ctx);
      for (const listener of listeners) {
        listener(state, context);
      }
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
