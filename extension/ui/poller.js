// The polling loop that watches one job to completion.
//
// While a job is pending/running it re-reads GET /search/{id} every `intervalMs`,
// reporting each status via onTick and stopping the moment the job reaches a
// terminal state (onTerminal). It keeps a single poll in flight at a time, treats
// a 404 as "the job is gone" (onGone), and rides out a transient network blip with
// a capped exponential backoff instead of giving up. It never touches the DOM.

import { createLogger } from "../core/log.js";
import { isTerminalStatus } from "./state.js";

const log = createLogger("ui.poller");

/** @typedef {import("../api/client.js").ApiClient} ApiClient */
/** @typedef {import("../api/types.js").SearchStatus} SearchStatus */

/**
 * @typedef {object} Poller
 * @property {() => void} start   begin polling (an immediate first poll, then every interval)
 * @property {() => void} stop    cancel polling and any pending timer
 * @property {() => boolean} isRunning
 */

/**
 * Create a poller for one job.
 *
 * @param {object} deps
 * @param {ApiClient} deps.client
 * @param {string} deps.jobId
 * @param {number} deps.intervalMs                     cadence while pending/running
 * @param {number} deps.backoffMaxMs                   ceiling for transient-error backoff
 * @param {(status: SearchStatus) => void} deps.onTick
 * @param {(status: SearchStatus) => void} deps.onTerminal
 * @param {() => void} [deps.onGone]                   the job 404'd (cleared/expired)
 * @param {(error: any) => void} [deps.onError]        a transient poll failure (still retrying)
 * @param {{ set: (cb: () => void, ms: number) => any, clear: (handle: any) => void }} [deps.timer]
 * @returns {Poller}
 */
export function createPoller({
  client,
  jobId,
  intervalMs,
  backoffMaxMs,
  onTick,
  onTerminal,
  onGone,
  onError,
  timer,
}) {
  const setTimer = timer?.set ?? ((cb, ms) => setTimeout(cb, ms));
  const clearTimer = timer?.clear ?? ((handle) => clearTimeout(handle));

  let running = false;
  /** @type {any} */
  let handle = null;
  let backoff = intervalMs;

  const schedule = (ms) => {
    handle = setTimer(() => {
      handle = null;
      void tick();
    }, ms);
  };

  const tick = async () => {
    if (!running) {
      return;
    }
    try {
      const status = await client.getJob(jobId);
      if (!running) {
        return;
      }
      backoff = intervalMs; // recovered -- reset the backoff ladder
      onTick(status);
      if (isTerminalStatus(status.status)) {
        running = false;
        log.debug("terminal", jobId, status.status);
        onTerminal(status);
        return;
      }
      schedule(intervalMs);
    } catch (error) {
      if (!running) {
        return;
      }
      if (error && (error.code === "JOB_NOT_FOUND" || error.status === 404)) {
        running = false;
        log.debug("job gone", jobId);
        onGone?.();
        return;
      }
      // Transient (network/5xx): keep trying with a capped, growing delay.
      const delay = Math.min(backoff, backoffMaxMs);
      backoff = Math.min(backoff * 2, backoffMaxMs);
      log.warn("transient poll failure; retrying in", delay, "ms", error?.code ?? error);
      onError?.(error);
      schedule(delay);
    }
  };

  return {
    start() {
      if (running) {
        return;
      }
      running = true;
      backoff = intervalMs;
      log.debug("start", jobId, "every", intervalMs, "ms");
      void tick(); // poll immediately, don't wait one interval
    },
    stop() {
      if (!running && handle === null) {
        return;
      }
      running = false;
      if (handle !== null) {
        clearTimer(handle);
        handle = null;
      }
      log.debug("stop", jobId);
    },
    isRunning: () => running,
  };
}
