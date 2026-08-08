// The pagination engine, running in the user's browser (Milestone 7, M7.3).
//
// A faithful port of `backend/app/infrastructure/browser/pagination.py`. That file
// was written Playwright-free -- all page interaction sits behind a controller
// interface -- which is exactly why the algorithm could move here unchanged: the
// signature comparison, the stop conditions, the cycle detection and the strategy
// dispatch are all pure logic over a narrow controller.
//
// Two properties carried over deliberately, because they are what make a scrape in
// somebody else's browser safe to run:
//
// * **Infinite scrolling is never assumed.** Every loop is bounded by hard caps
//   (`maxSteps`, `maxTimeS`) *and* by content progress: it stops when the page's
//   signature stops changing, when a previously-seen signature reappears (a cycle),
//   when an end sentinel shows up, or when the strategy cannot advance. Termination
//   is guaranteed whatever the page does.
// * **It owns no DOM.** Everything the page can do is behind the controller, so
//   this file is testable under plain `node --test` with a fake -- no browser, and
//   no test dependency the extension would otherwise not need.
//
// The controller shape (all async):
//   dismissConsent(selectors) -> void
//   waitReady(selector|null)  -> void
//   stabilize(itemSelector)   -> void
//   observe(itemSelector)     -> { html, url, count, signature }
//   isPresent(selector)       -> boolean
//   scroll(selector)          -> boolean   (false when the container is gone)
//   click(selector)           -> boolean   (false when not present/clickable)

/** @typedef {"scroll_feed" | "click_next" | "click_load_more"} PaginationStrategy */

export const SCROLL_FEED = "scroll_feed";
export const CLICK_NEXT = "click_next";
export const CLICK_LOAD_MORE = "click_load_more";

/**
 * The hard guardrails that make every strategy terminate.
 *
 * Defaults mirror `config/default.yaml`'s scraping section. They are the engine's
 * termination policy, not a provider's preference: a page cannot weaken them.
 */
export const DEFAULT_LIMITS = Object.freeze({
  maxSteps: 60,
  maxNoProgressSteps: 3,
  maxTimeS: 120,
});

/**
 * Stream one snapshot per pagination step until a stop condition fires.
 *
 * Always yields at least one snapshot -- including for an empty result set, which
 * is a real outcome the caller must be able to report as "no results" rather than
 * as a failure.
 *
 * @param {object} controller The page interface to drive.
 * @param {object} plan Strategy plus the structural selectors, from the server.
 * @param {object} [options]
 * @param {object} [options.limits] Termination guardrails.
 * @param {() => number} [options.now] Monotonic clock in seconds, injectable so
 *   the time cap is testable without waiting for it.
 * @param {(event: object) => void} [options.onStep] Progress callback, so the UI
 *   can show what is happening without this module knowing there is a UI.
 * @yields {{ html: string, url: string, step: number }}
 */
export async function* paginate(controller, plan, options = {}) {
  const limits = { ...DEFAULT_LIMITS, ...(options.limits || {}) };
  const now = options.now || (() => Date.now() / 1000);
  const onStep = options.onStep || (() => {});

  validateLimits(limits);
  validatePlan(plan);

  await controller.dismissConsent(plan.consentSelectors || []);
  await controller.waitReady(plan.waitForSelector ?? null);

  const start = now();
  let step = 0;
  let noProgress = 0;
  const seenSignatures = new Set();
  let previousSignature = null;

  for (;;) {
    await controller.stabilize(plan.itemSelector);
    const observation = await controller.observe(plan.itemSelector);
    yield { html: observation.html, url: observation.url, step };

    const changed = observation.signature !== previousSignature;
    const elapsedS = now() - start;
    onStep({ step, items: observation.count, changed, elapsedS });

    const stop = stopReason({
      sentinelPresent: await sentinelPresent(controller, plan),
      changed,
      signature: observation.signature,
      seen: seenSignatures,
      // The count this step *would* reach, so the cap is compared against the
      // step being decided rather than the one before it.
      noProgress: noProgress + (changed ? 0 : 1),
      limits,
      step,
      elapsedS,
    });

    noProgress = changed ? 0 : noProgress + 1;
    seenSignatures.add(observation.signature);
    previousSignature = observation.signature;

    if (stop !== null) {
      onStep({ step, stopped: stop, elapsedS });
      return;
    }

    const advanced = await advance(controller, plan);
    if (!advanced) {
      onStep({ step, stopped: "no_more_pages", elapsedS });
      return;
    }
    step += 1;
  }
}

/**
 * Decide whether to stop *after* the current snapshot, and why.
 *
 * Order matters: an explicit end sentinel or a detected cycle is a cleaner signal
 * than the no-progress heuristic, and the hard caps are the last line of defence.
 */
function stopReason({
  sentinelPresent,
  changed,
  signature,
  seen,
  noProgress,
  limits,
  step,
  elapsedS,
}) {
  if (sentinelPresent) return "end_sentinel";
  if (changed && seen.has(signature)) return "cycle_detected";
  if (!changed && noProgress >= limits.maxNoProgressSteps) return "no_new_content";
  if (step + 1 >= limits.maxSteps) return "max_steps";
  if (elapsedS >= limits.maxTimeS) return "max_time";
  return null;
}

async function sentinelPresent(controller, plan) {
  if (!plan.endSentinelSelector) return false;
  return await controller.isPresent(plan.endSentinelSelector);
}

/**
 * Perform the strategy's advancing action; report whether it did anything.
 *
 * Dispatch is purely on the strategy -- never on which site is being scraped.
 */
async function advance(controller, plan) {
  switch (plan.strategy) {
    case SCROLL_FEED:
      return await controller.scroll(required(plan.scrollSelector, "scrollSelector"));
    case CLICK_NEXT:
      return await controller.click(required(plan.nextSelector, "nextSelector"));
    case CLICK_LOAD_MORE: {
      if (await controller.click(required(plan.loadMoreSelector, "loadMoreSelector"))) {
        return true;
      }
      // Hybrid fallback: the button vanished, but a feed may keep growing on
      // scroll (JustDial and IndiaMART behave this way).
      if (plan.scrollSelector) return await controller.scroll(plan.scrollSelector);
      return false;
    }
    default:
      throw new Error(`Unknown pagination strategy: ${plan.strategy}`);
  }
}

function required(value, name) {
  if (!value) throw new Error(`The navigation plan is missing required selector '${name}'.`);
  return value;
}

function validateLimits(limits) {
  if (!(limits.maxSteps >= 1)) throw new Error("maxSteps must be at least 1.");
  if (!(limits.maxNoProgressSteps >= 1)) throw new Error("maxNoProgressSteps must be at least 1.");
  if (!(limits.maxTimeS > 0)) throw new Error("maxTimeS must be positive.");
}

function validatePlan(plan) {
  if (!plan || !plan.itemSelector) {
    throw new Error("The navigation plan needs an itemSelector.");
  }
}
