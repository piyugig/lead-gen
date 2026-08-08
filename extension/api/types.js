// Shared type definitions for the API layer.
//
// Pure JSDoc @typedefs -- no runtime code. They describe the camelCase shapes the
// ApiClient returns (the wire is snake_case; the client maps it in one place, the
// way the backend's `from_domain` maps the other direction). Importing modules
// reference these with `@type {import("./types.js").SearchStatus}` for editor
// checking without any build step.

/**
 * A job's lifecycle state. Mirrors the backend JobStatus enum.
 * @typedef {"pending" | "running" | "completed" | "partial" | "failed" | "cancelled"} JobStatus
 */

/**
 * A lead's enrichment state. Mirrors the backend LeadStatus enum.
 * @typedef {"new" | "enriched" | "enrichment_failed"} LeadStatus
 */

/**
 * A scraper source type. Mirrors the backend SourceType enum.
 * @typedef {"google_maps" | "just_dial" | "manual"} SourceType
 */

/**
 * The input to a search submission. Only `category` and `location` are required;
 * the rest are omitted from the request body when undefined so the backend applies
 * its defaults. `expand` defaults to true (auto-expansion) on the backend, so it is
 * sent only when the user opted out (false).
 * @typedef {object} SearchRequestInput
 * @property {string} category
 * @property {string} location
 * @property {number} [maxResults]
 * @property {string[]} [providers]
 * @property {boolean} [expand]      Expand outward to nearby areas until maxResults; default true. Set false for this-location-only.
 * @property {string} [countryCode]  Calling-code digits ("91" India, "1" USA); omitted → server default.
 */

/**
 * The `202` response to a submission.
 * @typedef {object} SearchAccepted
 * @property {string} jobId
 * @property {JobStatus} status
 */

/**
 * The query a job is running, echoed back on its status.
 * @typedef {object} SearchQueryInfo
 * @property {string} category
 * @property {string} location
 * @property {number} maxResults
 * @property {string[]} providers
 * @property {boolean} expand      Whether this search expanded outward across nearby areas.
 * @property {string} countryCode  Calling-code digits echoed by the backend (e.g. "91", "1").
 */

/**
 * A job's current state -- what a poll returns. Timestamps are ISO-8601 strings
 * (UTC) as sent by the backend; the UI formats them for display.
 * @typedef {object} SearchStatus
 * @property {string} jobId
 * @property {JobStatus} status
 * @property {SearchQueryInfo} query
 * @property {number} leadsFound       Leads found so far (live while running).
 * @property {string} createdAt
 * @property {string | null} startedAt
 * @property {string | null} finishedAt
 * @property {number | null} durationSeconds
 * @property {string | null} message
 * @property {string | null} errorCode    Stable code when the job FAILED.
 * @property {string | null} errorMessage
 */

/**
 * One scraped, enriched lead.
 * @typedef {object} Lead
 * @property {number | null} leadId
 * @property {string} name
 * @property {string | null} category
 * @property {string | null} phone           E.164 form, when known.
 * @property {string | null} primaryEmail
 * @property {string[]} emails
 * @property {string | null} website
 * @property {string | null} address
 * @property {string | null} city
 * @property {number | null} rating
 * @property {number | null} reviewsCount
 * @property {string} source
 * @property {string | null} sourceRef
 * @property {LeadStatus} status
 * @property {Object.<string,string>} socials  Present social profiles as {platform: url}.
 */

/**
 * One locality from the pincode/area catalogue (F2 autocomplete + autofill).
 * @typedef {object} LocationHit
 * @property {string} pincode
 * @property {string} area
 * @property {string} district
 * @property {string} state
 */

/**
 * A job's leads, in discovery order.
 * @typedef {object} SearchResults
 * @property {string} jobId
 * @property {number} count
 * @property {Lead[]} leads
 */

export {};
