// Read one rendered Maps page into business records (Milestone 7, M7.3).
//
// A port of `backend/app/modules/scraping/providers/google_maps/parser.py` plus the
// generic extractor and transforms it leans on. It is *simpler* than the original
// for one reason: a content script has a real DOM, so `querySelector` replaces the
// selectolax tree the Python side has to build from a string.
//
// The selectors are not here. They arrive from the server in the scrape task
// (design decision D4), so a Google redesign is a server-side edit to
// `selectors.py` rather than an extension release waiting on Chrome Web Store
// review -- which, for a paid product, would mean days of every customer's
// searches returning nothing. This file therefore ships the *algorithm* only:
// selector ladders, `nth-child` degradation, the href climb, whitespace collapse,
// the named transforms, and the handful of Maps quirks a generic extractor cannot
// know (the place id, the "category · address" line, the ad redirector).
//
// Kept deliberately in step with the Python implementation: both are exercised
// against the same saved fixture pages, and a parity test compares them record for
// record, so a divergence fails a test instead of quietly halving someone's leads.

const WHITESPACE = /\s+/g;
const TRAILING_NTH_CHILD = /\s*:nth-child\(\s*\d+\s*\)\s*$/;
const SOURCE_REF = /!1s([^!]+)/;
const CATEGORY_ADDRESS_SPLIT = /\s*[·⋅]\s*/;
// Google renders small badges (wheelchair access and friends) with an icon font,
// so the glyph arrives as a Unicode private-use codepoint in its own segment of
// the info line. Meaningless without Google's font, and left in place it becomes
// the first thing in the address.
const ICON_GLYPH = /[\uE000-\uF8FF]/g;
const INTEGER = /\d[\d,]*/;
const DECIMAL = /\d+(?:\.\d+)?/;
const NON_DIGITS = /\D+/g;

// A sponsored card points its "Website" button at Google's ad click-through
// redirector rather than the business. Following one is a *billable ad click*
// against the advertiser, and it strands enrichment on a Google interstitial, so
// the lead would be marked enriched having learnt nothing.
const GOOGLE_REDIRECT_HOST = /(?:^|\.)(?:google(?:\.[a-z]{2,3}){1,2}|googleadservices\.com)$/i;
const REDIRECT_PATHS = ["/aclk", "/pagead/aclk", "/url"];
const DESTINATION_PARAMS = ["adurl", "q", "url"];

const TRACKING_PREFIXES = ["utm_"];
const TRACKING_PARAMS = new Set([
  "gclid", "gclsrc", "dclid", "fbclid", "msclkid", "yclid", "twclid", "ttclid",
  "igshid", "mc_eid", "mc_cid", "scid", "wickedid", "_ga", "_gl", "ref", "ref_src",
]);

/** The `attribute` sentinel meaning "read the element's text". */
const TEXT = "text";

// --- Value transforms -------------------------------------------------------
// The same vocabulary `normalize.py` registers, resolved by name because a field
// spec carries the transform as a string. An unknown name is an error rather than
// a silent pass-through: it means the server sent a contract this build does not
// implement, and quietly ignoring it would corrupt every value of that field.

const TRANSFORMS = {
  whitespace: (value) => collapse(value),
  lowercase: (value) => value.trim().toLowerCase() || null,
  digits: (value) => value.replace(NON_DIGITS, "") || null,
  integer: (value) => {
    const match = INTEGER.exec(value);
    return match ? match[0].replace(/,/g, "") || null : null;
  },
  decimal: (value) => {
    const match = DECIMAL.exec(value);
    return match ? match[0] : null;
  },
  absolute_url: (value, base) => absoluteUrl(value, base),
  strip_tracking_params: (value) => stripTracking(value),
  clean_url: (value, base) => {
    const absolute = absoluteUrl(value, base);
    return absolute === null ? null : stripTracking(absolute);
  },
};

/**
 * Parse one rendered page into business records.
 *
 * Returns `[]` for a genuinely empty search, a consent page or an anti-bot wall --
 * the caller distinguishes those via `detectPageState`, because "found nothing"
 * and "was stopped" must not become the same outcome for the user. Throws only for
 * the stale-selector case: the feed is present but no card matched.
 *
 * @param {ParentNode} root A document or element to read from.
 * @param {object} instructions The task's `instructions` payload from the server.
 * @returns {object[]} One record per card, in document order.
 */
export function parsePage(root, instructions) {
  const cards = Array.from(root.querySelectorAll(instructions.card));
  if (cards.length > 0) {
    const records = [];
    for (const card of cards) {
      const business = toBusiness(readCard(card, instructions.field_map, instructions.origin));
      // A card with no name cannot become a lead; skipping is normal, not an error.
      if (business !== null) records.push(business);
    }
    return records;
  }

  const state = detectPageState(root, instructions);
  if (state !== "ok") return [];
  if (root.querySelector(instructions.feed)) {
    throw new Error(
      "The results feed is present but no cards matched. The card selector is " +
        "likely stale -- update selectors.py on the server."
    );
  }
  return []; // the feed has not rendered yet: an early snapshot, not a failure
}

/**
 * Classify what the page is showing, using the server-supplied signatures.
 *
 * Returns "no_results", "captcha", "blocked" or "ok". The client reports this
 * rather than inferring from an empty page, so an anti-bot wall is never mistaken
 * for a search that genuinely matched nothing.
 *
 * @param {ParentNode} root
 * @param {object} instructions
 * @returns {"ok" | "no_results" | "captcha" | "blocked"}
 */
export function detectPageState(root, instructions) {
  const signatures = instructions.signatures || {};
  // Matched against the *markup*, not the visible text, exactly as the server-side
  // parser does. Several real signatures live only in attributes -- Google's bot
  // wall is identifiable by `id="recaptcha"` and a `/sorry/` form action long
  // before any of its prose is read -- so matching rendered text alone would miss
  // them and let a block be reported as an empty search.
  const markup = pageMarkup(root).toLowerCase();
  if (containsAny(markup, signatures.no_results)) return "no_results";
  if (containsAny(markup, signatures.captcha)) return "captcha";
  if (containsAny(markup, signatures.blocked)) return "blocked";
  return "ok";
}

/**
 * Whether this build understands the contract the server sent.
 *
 * The server stamps `instructions.version`; a client that silently scraped with a
 * payload shape it did not understand would return plausible nonsense, which is
 * worse than refusing.
 *
 * @param {object} instructions
 * @param {number} supported
 */
export function supportsInstructions(instructions, supported = 1) {
  return Number(instructions?.version) === supported;
}

// --- Card reading -----------------------------------------------------------

function readCard(card, fieldMap, origin) {
  const record = {};
  for (const spec of fieldMap) {
    const raw = resolveField(card, spec);
    record[spec.field] = raw === null ? null : applyTransform(raw, spec.transform, origin);
  }
  return record;
}

/** The first non-empty value across a field's selector ladder. */
function resolveField(card, spec) {
  for (const selector of candidateSelectors(spec.selectors)) {
    let match = null;
    try {
      match = card.querySelector(selector);
    } catch {
      continue; // a selector this engine cannot parse must not kill the record
    }
    if (match === null) continue;
    const value = readValue(match, spec.attribute);
    if (value) return value;
  }
  return null;
}

/**
 * Each selector, followed by its `nth-child`-degraded form.
 *
 * The degradation is what recovers a field when the site reorders or inserts an
 * element -- the single most common way a scrape half-breaks.
 */
function* candidateSelectors(selectors) {
  const seen = new Set();
  for (const selector of selectors) {
    for (const candidate of [selector, degradeNthChild(selector)]) {
      if (candidate && !seen.has(candidate)) {
        seen.add(candidate);
        yield candidate;
      }
    }
  }
}

function degradeNthChild(selector) {
  const degraded = selector.replace(TRAILING_NTH_CHILD, "").trim();
  return degraded && degraded !== selector.trim() ? degraded : null;
}

/** Read text or an attribute off an element, climbing to an ancestor `<a>` for href. */
function readValue(node, attribute) {
  if (attribute === TEXT) return collapse(node.textContent || "");

  let raw = node.getAttribute(attribute);
  if (raw === null && attribute === "href") {
    const anchor = node.closest ? node.closest("a") : null;
    if (anchor) raw = anchor.getAttribute("href");
  }
  return raw === null ? null : collapse(raw);
}

function applyTransform(value, transform, origin) {
  if (!transform) return value;
  const fn = TRANSFORMS[transform];
  if (!fn) throw new Error(`Unknown transform '${transform}' in the server's field map.`);
  return fn(value, origin);
}

// --- Maps quirks ------------------------------------------------------------

function toBusiness(record) {
  const name = record.name || record.name_aria;
  if (!name) return null;

  const [category, address] = splitCategoryAddress(record.category_address);
  const placeUrl = record.place_url || null;
  return {
    name,
    source_ref: extractSourceRef(placeUrl),
    category,
    raw_phone: record.raw_phone || null,
    raw_website: resolveWebsite(record.raw_website),
    address,
    rating: toNumber(record.rating),
    reviews_count: toInteger(record.reviews),
  };
}

/**
 * Split "Dental clinic · MI Road" into [category, address].
 *
 * With no separator the single value is the category (Google shows the category
 * alone for some listings). Icon glyphs are stripped first, which also empties any
 * icon-only segment so it drops out instead of shifting the address.
 */
function splitCategoryAddress(value) {
  if (!value) return [null, null];
  const parts = value
    .split(CATEGORY_ADDRESS_SPLIT)
    .map((part) => part.replace(ICON_GLYPH, "").trim())
    .filter((part) => part.length > 0);
  if (parts.length === 0) return [null, null];
  return [parts[0], parts.length > 1 ? parts.slice(1).join(", ") : null];
}

function extractSourceRef(placeUrl) {
  if (!placeUrl) return null;
  const match = SOURCE_REF.exec(placeUrl);
  return match ? match[1] : null;
}

/**
 * The business's own site, never a Google ad redirector.
 *
 * Unwraps the destination when the redirector carries one, and yields null when it
 * does not -- which is the truth, since such a card never showed a website.
 */
function resolveWebsite(raw) {
  if (!raw) return null;

  let parts;
  try {
    parts = new URL(raw);
  } catch {
    return raw; // a relative or odd value: leave it to the server to judge
  }
  const isRedirect =
    GOOGLE_REDIRECT_HOST.test(parts.hostname) &&
    REDIRECT_PATHS.some((path) => parts.pathname.startsWith(path));
  if (!isRedirect) return raw;

  for (const key of DESTINATION_PARAMS) {
    for (const candidate of parts.searchParams.getAll(key)) {
      if (candidate.startsWith("http://") || candidate.startsWith("https://")) {
        // The destination arrives raw, so give it the same de-tracking a directly
        // linked website gets.
        return stripTracking(candidate);
      }
    }
  }
  return null;
}

// --- URL helpers ------------------------------------------------------------

function absoluteUrl(value, base) {
  const raw = value.trim();
  if (!raw) return null;
  try {
    const url = base ? new URL(raw, base) : new URL(raw);
    url.hash = "";
    return url.toString();
  } catch {
    // No base and a relative value: return it untouched rather than guessing.
    return raw;
  }
}

function stripTracking(value) {
  const raw = value.trim();
  if (!raw) return null;
  let url;
  try {
    url = new URL(raw);
  } catch {
    return raw;
  }
  for (const key of Array.from(url.searchParams.keys())) {
    const low = key.toLowerCase();
    if (TRACKING_PARAMS.has(low) || TRACKING_PREFIXES.some((p) => low.startsWith(p))) {
      url.searchParams.delete(key);
    }
  }
  url.hash = "";
  let out = url.toString();
  // `URL` keeps a trailing "?" when every parameter was stripped; Python's
  // urlunsplit does not, and the two implementations must agree exactly.
  if (out.endsWith("?")) out = out.slice(0, -1);
  return out || null;
}

// --- Small helpers ----------------------------------------------------------

function collapse(value) {
  const collapsed = value.replace(WHITESPACE, " ").trim();
  return collapsed || null;
}

function pageMarkup(root) {
  if (root.documentElement) return root.documentElement.outerHTML;
  if (root.outerHTML) return root.outerHTML;
  return root.innerHTML || "";
}

function containsAny(haystack, needles) {
  if (!Array.isArray(needles)) return false;
  return needles.some((needle) => haystack.includes(String(needle).toLowerCase()));
}

function toNumber(value) {
  if (value === null || value === undefined) return null;
  const parsed = Number.parseFloat(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function toInteger(value) {
  if (value === null || value === undefined) return null;
  const parsed = Number.parseInt(value, 10);
  return Number.isFinite(parsed) ? parsed : null;
}
