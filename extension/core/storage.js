// Thin async wrapper over chrome.storage.local.
//
// Everything the panel persists (the backend URL, the active job id, the last
// query) goes through here so keys are namespaced consistently and the rest of
// the code deals in plain get/set/remove without touching the chrome.storage
// shape. chrome.storage.local returns promises on MV3 (Chrome 88+), so no
// callback wrapping is needed.

import { createLogger } from "./log.js";

const log = createLogger("storage");

const NAMESPACE = "leadgen";

/**
 * @param {string} key
 * @returns {string} the namespaced storage key
 */
function namespaced(key) {
  return `${NAMESPACE}:${key}`;
}

/**
 * Read one value, returning `fallback` when the key is absent.
 * @template T
 * @param {string} key
 * @param {T | null} [fallback]
 * @returns {Promise<T | null>}
 */
export async function getValue(key, fallback = null) {
  const storageKey = namespaced(key);
  try {
    const result = await chrome.storage.local.get(storageKey);
    return Object.prototype.hasOwnProperty.call(result, storageKey)
      ? /** @type {T} */ (result[storageKey])
      : fallback;
  } catch (error) {
    log.error("get failed for", key, error);
    return fallback;
  }
}

/**
 * Write one value.
 * @param {string} key
 * @param {unknown} value
 * @returns {Promise<void>}
 */
export async function setValue(key, value) {
  try {
    await chrome.storage.local.set({ [namespaced(key)]: value });
  } catch (error) {
    log.error("set failed for", key, error);
    throw error;
  }
}

/**
 * Remove one value.
 * @param {string} key
 * @returns {Promise<void>}
 */
export async function removeValue(key) {
  try {
    await chrome.storage.local.remove(namespaced(key));
  } catch (error) {
    log.error("remove failed for", key, error);
  }
}
