// Tiny leveled console logger.
//
// The backend logs everywhere with a level and a scope; the extension mirrors
// that so the panel's behaviour is observable in DevTools. This is deliberately
// minimal -- console under the hood -- but centralised so every module logs the
// same way and the threshold is set in one place (from core/config.js at start).

/** @typedef {"debug" | "info" | "warn" | "error"} LogLevel */

/** @type {Record<LogLevel, number>} */
const LEVELS = { debug: 10, info: 20, warn: 30, error: 40 };

const APP_TAG = "[lead-generator]";

/** @type {number} */
let threshold = LEVELS.info;

/**
 * Set the minimum level that will be emitted. Unknown names are ignored (the
 * previous threshold stands) so a bad config value can never silence logging.
 * @param {string} level
 */
export function setLogLevel(level) {
  const resolved = LEVELS[/** @type {LogLevel} */ (level)];
  if (typeof resolved === "number") {
    threshold = resolved;
  }
}

/**
 * Create a logger bound to a scope, e.g. createLogger("api") -> "[lead-generator] [api] ...".
 * @param {string} scope
 */
export function createLogger(scope) {
  const prefix = `${APP_TAG} [${scope}]`;

  /**
   * @param {LogLevel} level
   * @param {"debug" | "info" | "warn" | "error"} method
   * @param {unknown[]} args
   */
  const emit = (level, method, args) => {
    if (LEVELS[level] >= threshold) {
      // eslint-disable-next-line no-console
      console[method](prefix, ...args);
    }
  };

  return {
    /** @param {...unknown} args */
    debug: (...args) => emit("debug", "debug", args),
    /** @param {...unknown} args */
    info: (...args) => emit("info", "info", args),
    /** @param {...unknown} args */
    warn: (...args) => emit("warn", "warn", args),
    /** @param {...unknown} args */
    error: (...args) => emit("error", "error", args),
  };
}
