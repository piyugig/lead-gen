// Client configuration: constants and the backend base URL.
//
// Every tunable the extension has lives here (mirroring the backend's
// config-driven principle) -- nothing is hardcoded at a call site. The backend
// URL is the one runtime-editable value (design decision D4): it defaults to the
// local backend, is saved to chrome.storage, and is validated so the panel can
// never point at a host the manifest is not permitted to reach.

import { getValue, setValue } from "./storage.js";

/**
 * Immutable defaults and constants. Times are in milliseconds.
 */
export const CONFIG = Object.freeze({
  /** Where the backend lives out of the box; matches config/default.yaml. */
  defaultBackendBaseUrl: "http://127.0.0.1:8000",
  /** The API version prefix every endpoint sits behind. */
  apiV1Prefix: "/api/v1",
  /** Poll cadence while a job is pending/running (design section 7). */
  pollIntervalMs: 2000,
  /** Upper bound for the backoff applied after a transient poll failure. */
  pollBackoffMaxMs: 8000,
  /** Minimum level core/log.js will emit. */
  logLevel: "info",
  /** Where the renew-lock screen sends the user to manage their subscription. */
  nqdBillingUrl: "https://nqd.ai",
});

/**
 * chrome.storage keys the panel reads and writes. Centralised so no key string
 * is ever spelled out twice.
 */
export const STORAGE_KEYS = Object.freeze({
  backendBaseUrl: "backendBaseUrl",
  activeJobId: "activeJobId",
  lastQuery: "lastQuery",
  authToken: "authToken",
  scrapeConsent: "scrapeConsent",
});

/**
 * @typedef {{ ok: true, value: string } | { ok: false, error: string }} UrlParseResult
 */

/**
 * Hosts that may be reached over plain `http:`.
 *
 * Only the local machine. A backend anywhere else is reached across a network,
 * and every request carries the user's bearer token — over plain HTTP that token
 * is readable by anything between the two machines. So a remote backend must be
 * `https:`, and this is a rule rather than a warning because a warning about a
 * URL typed once, months ago, is a warning nobody sees again.
 */
const LOCAL_HOSTS = Object.freeze(["127.0.0.1", "localhost", "[::1]"]);

/**
 * Whether this host is the machine the extension is running on.
 * @param {string} hostname
 */
export function isLocalHost(hostname) {
  return LOCAL_HOSTS.includes(hostname);
}

/**
 * Validate and normalise a backend base URL.
 *
 * Accepts **any `https:` host** — a hosted deployment, or a tunnel to a machine
 * that has no public address of its own — plus `http:` on the local machine,
 * which is how a single-user install works and always has.
 *
 * Reaching a non-local host also needs Chrome's permission, which the extension
 * does *not* hold at install time: it is declared optional and requested when the
 * user saves the URL (see `ui/settings.js`). Asking only for the host someone
 * actually names is both narrower and easier for a reviewer to accept than a
 * blanket all-https grant at install.
 *
 * The normalised form is `<protocol>//<host>[:port]`, with any path or trailing
 * slash stripped.
 *
 * @param {string} raw
 * @returns {UrlParseResult}
 */
export function parseBackendBaseUrl(raw) {
  const trimmed = (raw ?? "").trim();
  if (trimmed === "") {
    return { ok: false, error: "Enter a URL, e.g. http://127.0.0.1:8000" };
  }

  let url;
  try {
    url = new URL(trimmed);
  } catch {
    return { ok: false, error: "That is not a valid URL. Try http://127.0.0.1:8000" };
  }

  if (url.protocol !== "http:" && url.protocol !== "https:") {
    return { ok: false, error: "The URL must start with http:// or https://" };
  }
  if (url.protocol === "http:" && !isLocalHost(url.hostname)) {
    return {
      ok: false,
      error:
        "A backend on another machine must use https:// — a plain http:// address " +
        "would send your sign-in token across the network in the clear.",
    };
  }

  return { ok: true, value: `${url.protocol}//${url.host}` };
}

/**
 * The host-permission pattern Chrome needs to let the panel call this backend.
 *
 * Scoped to the single origin the user named, never a wildcard: the extension
 * should be able to reach the one backend someone chose and nothing else.
 *
 * @param {string} baseUrl a value already returned by `parseBackendBaseUrl`
 * @returns {string} e.g. `https://api.example.com/*`
 */
export function hostPermissionFor(baseUrl) {
  const url = new URL(baseUrl);
  return `${url.protocol}//${url.host}/*`;
}

/**
 * Whether reaching this backend needs a permission the manifest does not already
 * grant. Local addresses are declared up front, so only remote ones do.
 * @param {string} baseUrl
 */
export function needsHostPermission(baseUrl) {
  return !isLocalHost(new URL(baseUrl).hostname);
}

/**
 * The backend base URL currently in effect: the stored value if it is present
 * and still valid, otherwise the default. Never throws.
 * @returns {Promise<string>}
 */
export async function getBackendBaseUrl() {
  const stored = await getValue(STORAGE_KEYS.backendBaseUrl, null);
  if (typeof stored === "string") {
    const parsed = parseBackendBaseUrl(stored);
    if (parsed.ok) {
      return parsed.value;
    }
  }
  return CONFIG.defaultBackendBaseUrl;
}

/**
 * Validate, normalise, and persist a new backend base URL.
 * @param {string} raw
 * @returns {Promise<UrlParseResult>} the parse result (already saved when ok)
 */
export async function setBackendBaseUrl(raw) {
  const parsed = parseBackendBaseUrl(raw);
  if (parsed.ok) {
    await setValue(STORAGE_KEYS.backendBaseUrl, parsed.value);
  }
  return parsed;
}

/**
 * Build the versioned API base (e.g. `http://127.0.0.1:8000/api/v1`) from a
 * backend base URL.
 * @param {string} backendBaseUrl
 * @returns {string}
 */
export function buildApiBase(backendBaseUrl) {
  return `${backendBaseUrl}${CONFIG.apiV1Prefix}`;
}
