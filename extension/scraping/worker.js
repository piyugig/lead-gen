// The scrape worker: ask the server for work, do it here, report back (M7.4).
//
// One loop, deliberately dumb. It never decides *what* to search -- the server owns
// the strategy, the location catalogue and the expansion -- so this file has no
// opinion about maps, areas or leads. It asks, runs, reports, asks again.
//
// It lives in the **side panel**, not the service worker. An MV3 service worker is
// killed after roughly thirty seconds of idle, and a scrape runs for minutes; a
// worker that could be terminated mid-run would leave the server holding a task
// nobody is going to finish. The panel is alive exactly as long as the user is
// looking at it, which is honest and observable.
//
// The consequence, accepted and surfaced: **closing the panel pauses the scrape.**
// The server's lease then expires and the job finishes PARTIAL with a message
// saying so, keeping every lead delivered up to that point.

import { createLogger } from "../core/log.js";
import { runScrapeTask } from "./engine.js";

const log = createLogger("scrape-worker");

/** How long to wait before asking for work again when there is none. */
const IDLE_POLL_MS = 1500;
/** How many records to send per delivery. */
const BATCH_SIZE = 25;

/**
 * Create a worker that runs this job's scraping until it is told to stop.
 *
 * @param {object} deps
 * @param {object} deps.client The API client.
 * @param {(event: object) => void} [deps.onProgress]
 * @param {object} [deps.engine] Injectable for tests; defaults to the real engine.
 * @param {(ms: number) => Promise<void>} [deps.sleep]
 */
export function createScrapeWorker({ client, onProgress = () => {}, engine, sleep } = {}) {
  const run = engine?.runScrapeTask || runScrapeTask;
  const wait = sleep || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));

  let running = false;
  let stopped = false;

  return {
    get running() {
      return running;
    },

    /**
     * Serve one job until it is finished, cancelled or stopped.
     *
     * Resolves rather than throws when the job ends: a finished job is the normal
     * way this loop terminates, not an error condition.
     *
     * @param {string} jobId
     */
    async serve(jobId) {
      running = true;
      stopped = false;
      onProgress({ phase: "waiting", jobId });
      try {
        while (!stopped) {
          let task;
          try {
            task = await client.nextScrapeTask(jobId);
          } catch (error) {
            // 409 means the job is over: stop asking. Anything else (a dropped
            // connection, a restart) is worth one more try after a pause.
            if (error?.status === 409) {
              onProgress({ phase: "job_finished", jobId });
              return;
            }
            log.warn("could not ask for work", error);
            await wait(IDLE_POLL_MS);
            continue;
          }

          if (task === null) {
            await wait(IDLE_POLL_MS);
            continue;
          }
          await this.runOne(task);
        }
      } finally {
        running = false;
        onProgress({ phase: "stopped", jobId });
      }
    },

    /**
     * Run one task and report its outcome.
     *
     * The outcome is reported even when delivery failed partway, because a task
     * the server never hears about again is one it must wait out a lease on --
     * a job left "running" for minutes after the work actually ended.
     *
     * @param {object} task
     */
    async runOne(task) {
      onProgress({ phase: "scraping", task: { term: task.term, location: task.location } });
      let pending = [];

      const flush = async () => {
        if (pending.length === 0) return;
        const batch = pending;
        pending = [];
        await client.deliverScrapeBatch(task.jobId, task.taskId, batch);
      };

      let result;
      try {
        result = await run(task, {
          onBatch: async (records) => {
            pending = pending.concat(records);
            while (pending.length >= BATCH_SIZE) {
              const batch = pending.slice(0, BATCH_SIZE);
              pending = pending.slice(BATCH_SIZE);
              await client.deliverScrapeBatch(task.jobId, task.taskId, batch);
            }
          },
          onProgress: (event) => onProgress({ phase: "scraping", ...event }),
          isCancelled: () => stopped,
        });
        await flush();
      } catch (error) {
        log.warn("the scrape failed", error);
        result = { outcome: "error", message: String(error?.message || error), count: 0 };
      }

      try {
        await client.completeScrapeTask(task.jobId, task.taskId, result.outcome, result.message);
      } catch (error) {
        // The task is already gone (the job was cancelled, or the lease lapsed).
        // There is nothing useful left to do and nothing lost: the server has
        // already drawn its own conclusion.
        log.warn("could not report the outcome", error);
      }
      onProgress({ phase: "task_done", outcome: result.outcome, count: result.count });
      return result;
    },

    /** Ask the loop to stop after the current step. */
    stop() {
      stopped = true;
    },
  };
}
