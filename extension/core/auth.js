// Authentication token store.
//
// Holds the bearer token the ApiClient attaches to every backend request. It is
// persisted in chrome.storage so a login survives the panel closing. This module
// owns only *storage* of the token; obtaining one is the login view's job (a pasted
// developer token today, an NQD OAuth flow later).
//
// When NQD's OAuth is wired, a `login()` that runs
// `chrome.identity.launchWebAuthFlow` (Authorization Code + PKCE) and stores the
// resulting access token will live here; the rest of the extension is already
// structured to call `getAuthToken()` and react to a 401, so nothing downstream
// changes.

import { STORAGE_KEYS } from "./config.js";
import { getValue, removeValue, setValue } from "./storage.js";

/**
 * The stored bearer token, or `null` when signed out.
 * @returns {Promise<string | null>}
 */
export async function getAuthToken() {
  const token = await getValue(STORAGE_KEYS.authToken, null);
  return typeof token === "string" && token.trim() !== "" ? token : null;
}

/**
 * Persist a bearer token (signs the user in).
 * @param {string} token
 * @returns {Promise<void>}
 */
export async function setAuthToken(token) {
  await setValue(STORAGE_KEYS.authToken, token.trim());
}

/**
 * Forget the stored token (signs the user out).
 * @returns {Promise<void>}
 */
export async function clearAuthToken() {
  await removeValue(STORAGE_KEYS.authToken);
}
