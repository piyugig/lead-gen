// Whether this installation has accepted the client-scraping disclosure (M7.4).
//
// Deliberately its own module rather than a boolean tucked into settings: the
// consent it records is a policy obligation (Chrome Web Store conditions C2 and
// C4), so the one place that decides "may this browser scrape yet?" should be easy
// to find and hard to bypass by accident.
//
// The record carries a version. If the disclosure text ever changes materially --
// a new kind of data, a different destination -- bumping `DISCLOSURE_VERSION`
// makes every existing user see it again, which is exactly what the policy on
// changed data practices requires. A silent edit to the wording would leave people
// consenting to something they never read.

import { STORAGE_KEYS } from "./config.js";
import { getValue, removeValue, setValue } from "./storage.js";

/** Bump when the disclosure's substance changes -- not for typos. */
export const DISCLOSURE_VERSION = 1;

/**
 * Whether this installation has accepted the current disclosure.
 * @returns {Promise<boolean>}
 */
export async function hasScrapeConsent() {
  const record = await getValue(STORAGE_KEYS.scrapeConsent, null);
  return Boolean(record) && Number(record.version) === DISCLOSURE_VERSION;
}

/**
 * Record acceptance of the current disclosure.
 * @param {string} [acceptedAt] ISO timestamp; injectable for tests.
 * @returns {Promise<void>}
 */
export async function grantScrapeConsent(acceptedAt = new Date().toISOString()) {
  await setValue(STORAGE_KEYS.scrapeConsent, { version: DISCLOSURE_VERSION, acceptedAt });
}

/**
 * Withdraw consent. The user can do this from settings; client scraping then
 * stops until they accept again.
 * @returns {Promise<void>}
 */
export async function revokeScrapeConsent() {
  await removeValue(STORAGE_KEYS.scrapeConsent);
}
