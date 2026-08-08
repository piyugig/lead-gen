// The single gateway to the backend.
//
// Every network call in the extension goes through ApiClient -- ui/* never calls
// fetch directly. The client resolves the base URL fresh on each request (from a
// provider function) so a settings change takes effect immediately, and turns any
// failure into an ApiError. This module owns the request plumbing and the health
// probe; Module 6.2 extends it with the search/providers/results/export methods.

import { buildApiBase } from "../core/config.js";
import { createLogger } from "../core/log.js";
import { ApiError } from "./errors.js";

const log = createLogger("api");

/**
 * @typedef {object} HealthResult
 * @property {boolean} reachable  Whether the backend answered at all.
 * @property {boolean} serving    True on HTTP 200 (healthy or degraded); false on 503.
 * @property {"healthy" | "degraded" | "unhealthy" | "unreachable"} status
 * @property {number | null} httpStatus
 * @property {any | null} body     The parsed HealthResponse, when there was one.
 */

/** @typedef {import("./types.js").SearchAccepted} SearchAccepted */
/** @typedef {import("./types.js").SearchStatus} SearchStatus */
/** @typedef {import("./types.js").SearchResults} SearchResults */
/** @typedef {import("./types.js").SearchRequestInput} SearchRequestInput */
/** @typedef {import("./types.js").Lead} Lead */
/** @typedef {import("./types.js").LocationHit} LocationHit */

// --- Wire -> domain mappers -------------------------------------------------
// The backend speaks snake_case; the rest of the extension speaks camelCase.
// Confining that translation here keeps the wire contract in one place (the
// mirror image of the backend's `from_domain`) so UI code never sees `job_id`.

/**
 * @param {any} raw
 * @returns {SearchAccepted}
 */
function mapAccepted(raw) {
  return { jobId: raw.job_id, status: raw.status };
}

/**
 * @param {any} raw
 * @returns {import("./types.js").SearchQueryInfo}
 */
function mapQuery(raw) {
  return {
    category: raw.category,
    location: raw.location,
    maxResults: raw.max_results,
    providers: Array.isArray(raw.providers) ? raw.providers : [],
    expand: raw.expand ?? true,
    countryCode: raw.country_code ?? "",
  };
}

/**
 * @param {any} raw
 * @returns {SearchStatus}
 */
function mapStatus(raw) {
  return {
    jobId: raw.job_id,
    status: raw.status,
    query: mapQuery(raw.query),
    leadsFound: raw.leads_found,
    createdAt: raw.created_at,
    startedAt: raw.started_at ?? null,
    finishedAt: raw.finished_at ?? null,
    durationSeconds: raw.duration_seconds ?? null,
    message: raw.message ?? null,
    errorCode: raw.error_code ?? null,
    errorMessage: raw.error_message ?? null,
  };
}

/**
 * @param {any} raw
 * @returns {Lead}
 */
function mapLead(raw) {
  return {
    leadId: raw.lead_id ?? null,
    name: raw.name,
    category: raw.category ?? null,
    phone: raw.phone ?? null,
    primaryEmail: raw.primary_email ?? null,
    emails: Array.isArray(raw.emails) ? raw.emails : [],
    website: raw.website ?? null,
    address: raw.address ?? null,
    city: raw.city ?? null,
    rating: raw.rating ?? null,
    reviewsCount: raw.reviews_count ?? null,
    source: raw.source,
    sourceRef: raw.source_ref ?? null,
    status: raw.status,
    socials: raw.socials && typeof raw.socials === "object" ? raw.socials : {},
  };
}

/**
 * @param {any} raw
 * @returns {LocationHit}
 */
function mapLocation(raw) {
  return {
    pincode: raw.pincode,
    area: raw.area,
    district: raw.district,
    state: raw.state,
  };
}

/**
 * One scrape instruction from the server (Milestone 7).
 *
 * `instructions` is passed through untouched: it is the site contract -- URL,
 * selectors, field map, signatures -- and the scraping engine is the only thing
 * that reads inside it. Renaming its keys here would put this file in the path of
 * every future selector change, which is exactly what delivering them from the
 * server was meant to avoid.
 *
 * @param {any} raw
 * @returns {ScrapeTask}
 */
function mapScrapeTask(raw) {
  return {
    taskId: raw.task_id,
    jobId: raw.job_id,
    source: raw.source,
    term: raw.term,
    location: raw.location,
    maxResults: raw.max_results,
    instructions: raw.instructions ?? {},
  };
}

export class ApiClient {
  /**
   * @param {() => Promise<string>} baseUrlProvider  resolves the backend base URL
   * @param {object} [options]
   * @param {() => Promise<string | null>} [options.tokenProvider]  resolves the bearer token, or null
   * @param {() => void} [options.onUnauthorized]  called when any request returns 401
   * @param {(error: ApiError) => void} [options.onSubscriptionRequired]  called when any request returns 402
   */
  constructor(
    baseUrlProvider,
    { tokenProvider = async () => null, onUnauthorized = () => {}, onSubscriptionRequired = () => {} } = {},
  ) {
    /** @type {() => Promise<string>} */
    this._baseUrlProvider = baseUrlProvider;
    /** @type {() => Promise<string | null>} */
    this._tokenProvider = tokenProvider;
    /** @type {() => void} */
    this._onUnauthorized = onUnauthorized;
    /** @type {(error: ApiError) => void} */
    this._onSubscriptionRequired = onSubscriptionRequired;
  }

  /**
   * Resolve the full URL for a versioned API path (e.g. "/search").
   * @param {string} path
   * @returns {Promise<string>}
   */
  async _url(path) {
    const base = buildApiBase(await this._baseUrlProvider());
    return `${base}${path}`;
  }

  /**
   * Perform a request against a versioned API path and return the parsed body.
   * Throws an ApiError on any non-2xx response or network failure. This is the
   * shared core every endpoint method (here and in Module 6.2) builds on.
   *
   * @template T
   * @param {"GET" | "POST" | "DELETE"} method
   * @param {string} path
   * @param {{ body?: unknown, parse?: "json" | "text" | "none" }} [options]
   * @returns {Promise<T>}
   */
  async _request(method, path, { body = undefined, parse = "json" } = {}) {
    const url = await this._url(path);
    const accept =
      parse === "blob"
        ? "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, */*"
        : parse === "text"
          ? "text/csv, application/json"
          : "application/json";
    /** @type {RequestInit} */
    const init = { method, headers: { Accept: accept } };
    if (body !== undefined) {
      init.headers = { ...init.headers, "Content-Type": "application/json" };
      init.body = JSON.stringify(body);
    }
    // Attach the bearer token when signed in; the backend gates every app route on it.
    const token = await this._tokenProvider();
    if (token) {
      init.headers = { ...init.headers, Authorization: `Bearer ${token}` };
    }

    let response;
    try {
      response = await fetch(url, init);
    } catch (error) {
      log.warn(method, url, "network error", error);
      throw ApiError.fromNetworkError(error);
    }

    if (!response.ok) {
      const apiError = await ApiError.fromResponse(response);
      log.warn(method, url, "->", response.status, apiError.code);
      // A 401 means the session is gone/invalid; a 402 means no active subscription.
      // Let the shell drop to the login screen or the renew-lock screen respectively.
      if (response.status === 401) {
        this._onUnauthorized();
      } else if (response.status === 402) {
        this._onSubscriptionRequired(apiError);
      }
      throw apiError;
    }

    if (parse === "none") {
      return /** @type {T} */ (null);
    }
    // `maybeJson` exists for one endpoint: asking for scraping work answers 204
    // when there is none ready yet. That is an ordinary answer the worker polls
    // on, so it must arrive as null rather than as a JSON parse failure.
    if (parse === "maybeJson") {
      return /** @type {T} */ (response.status === 204 ? null : await response.json());
    }
    if (parse === "blob") {
      return /** @type {T} */ (await response.blob());
    }
    if (parse === "text") {
      return /** @type {T} */ (await response.text());
    }
    return /** @type {T} */ (await response.json());
  }

  /**
   * Probe the backend's health. Unlike other calls this never throws: a 503 is a
   * valid "unhealthy" answer, not a client error, and an unreachable backend is
   * reported as such so the panel can show a red dot rather than crash.
   * @returns {Promise<HealthResult>}
   */
  async health() {
    let url;
    try {
      url = await this._url("/health");
      const response = await fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" });
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      const status =
        body && typeof body.status === "string"
          ? body.status
          : response.status === 200
            ? "healthy"
            : "unhealthy";
      return {
        reachable: true,
        serving: response.status === 200,
        status,
        httpStatus: response.status,
        body,
      };
    } catch (error) {
      log.warn("health", url, "unreachable", error);
      return { reachable: false, serving: false, status: "unreachable", httpStatus: null, body: null };
    }
  }

  /**
   * List the scraper source types the backend has registered.
   * @returns {Promise<string[]>}
   */
  async listProviders() {
    /** @type {{ providers: string[] }} */
    const body = await this._request("GET", "/providers");
    return Array.isArray(body.providers) ? body.providers : [];
  }

  /**
   * Submit a search. Returns the accepted job (id + initial status) to poll.
   * Only the fields the caller set are sent, so the backend applies its own
   * defaults for the rest.
   * @param {SearchRequestInput} input
   * @returns {Promise<SearchAccepted>}
   */
  async submitSearch(input) {
    /** @type {Record<string, unknown>} */
    const body = { category: input.category, location: input.location };
    if (input.maxResults !== undefined) {
      body.max_results = input.maxResults;
    }
    if (input.providers !== undefined) {
      body.providers = input.providers;
    }
    // expand defaults to true on the backend; send it only when opting out.
    if (input.expand === false) {
      body.expand = false;
    }
    if (input.countryCode) {
      body.country_code = input.countryCode;
    }
    const raw = await this._request("POST", "/search", { body });
    return mapAccepted(raw);
  }

  /**
   * Poll one job's current state.
   * @param {string} jobId
   * @returns {Promise<SearchStatus>}
   */
  async getJob(jobId) {
    const raw = await this._request("GET", `/search/${encodeURIComponent(jobId)}`);
    return mapStatus(raw);
  }

  /**
   * List recent jobs, newest first.
   * @returns {Promise<SearchStatus[]>}
   */
  async listJobs() {
    /** @type {{ jobs: any[] }} */
    const body = await this._request("GET", "/search");
    return Array.isArray(body.jobs) ? body.jobs.map(mapStatus) : [];
  }

  /**
   * Request cancellation of a pending/running job. Returns its updated status.
   * @param {string} jobId
   * @returns {Promise<SearchStatus>}
   */
  async cancelJob(jobId) {
    const raw = await this._request("DELETE", `/search/${encodeURIComponent(jobId)}`);
    return mapStatus(raw);
  }

  /**
   * Read the leads a job produced, in discovery order.
   * @param {string} jobId
   * @returns {Promise<SearchResults>}
   */
  async getResults(jobId) {
    /** @type {{ job_id: string, count: number, leads: any[] }} */
    const raw = await this._request("GET", `/search/${encodeURIComponent(jobId)}/results`);
    return {
      jobId: raw.job_id,
      count: raw.count,
      leads: Array.isArray(raw.leads) ? raw.leads.map(mapLead) : [],
    };
  }

  /**
   * Fetch a job's leads as an XLSX workbook (a Blob). The caller saves it; see
   * ui/export.js. XLSX (not CSV) so phone/pincode columns survive Excel.
   * @param {string} jobId
   * @returns {Promise<Blob>}
   */
  async exportXlsx(jobId) {
    return this._request("GET", `/search/${encodeURIComponent(jobId)}/export`, { parse: "blob" });
  }

  /**
   * Ask whether the server has scraping work for this job to run here.
   *
   * `null` is an ordinary answer, not an error: an expanding search is often
   * between localities, so the worker is expected to keep asking. A 409 means the
   * job is over and the worker should stop asking altogether -- that one throws.
   *
   * @param {string} jobId
   * @returns {Promise<ScrapeTask | null>}
   */
  async nextScrapeTask(jobId) {
    const raw = await this._request(
      "GET",
      `/search/${encodeURIComponent(jobId)}/scrape-task`,
      { parse: "maybeJson" }
    );
    return raw === null ? null : mapScrapeTask(raw);
  }

  /**
   * Hand the server a chunk of what this browser found.
   *
   * Called repeatedly during one scrape rather than once at the end, so a run cut
   * short -- the panel closed, the tab crashed -- still leaves behind everything
   * found before that point.
   *
   * @param {string} jobId
   * @param {string} taskId
   * @param {object[]} businesses
   * @returns {Promise<void>}
   */
  async deliverScrapeBatch(jobId, taskId, businesses) {
    await this._request(
      "POST",
      `/search/${encodeURIComponent(jobId)}/scrape-task/${encodeURIComponent(taskId)}/batch`,
      { body: { businesses }, parse: "none" }
    );
  }

  /**
   * Tell the server how a scrape task ended.
   * @param {string} jobId
   * @param {string} taskId
   * @param {"ok" | "no_results" | "blocked" | "error"} outcome
   * @param {string} [message]
   * @returns {Promise<void>}
   */
  async completeScrapeTask(jobId, taskId, outcome, message = "") {
    await this._request(
      "POST",
      `/search/${encodeURIComponent(jobId)}/scrape-task/${encodeURIComponent(taskId)}/complete`,
      { body: { outcome, message }, parse: "none" }
    );
  }

  /**
   * Autocomplete business categories. A blank query returns the first page.
   * @param {string} query
   * @param {number} [limit]
   * @returns {Promise<string[]>}
   */
  async listCategories(query, limit = 10) {
    const params = new URLSearchParams({ q: query ?? "", limit: String(limit) });
    /** @type {{ categories: string[] }} */
    const body = await this._request("GET", `/categories?${params.toString()}`);
    return Array.isArray(body.categories) ? body.categories : [];
  }

  /**
   * Autocomplete localities by area-name prefix. When `country` is given ("IN" or
   * "US") the backend restricts results to that country (5-digit US ZIPs vs 6-digit
   * India pincodes); it is appended only when set so existing callers are unaffected.
   * @param {string} query
   * @param {number} [limit]
   * @param {string} [country]  "IN" | "US"; omitted → no country filter.
   * @returns {Promise<LocationHit[]>}
   */
  async searchAreas(query, limit = 8, country) {
    const params = new URLSearchParams({ q: query ?? "", limit: String(limit) });
    if (country) {
      params.set("country", country);
    }
    /** @type {{ locations: any[] }} */
    const body = await this._request("GET", `/locations/search?${params.toString()}`);
    return Array.isArray(body.locations) ? body.locations.map(mapLocation) : [];
  }

  /**
   * Autocomplete whole cities/districts. Each hit is a distinct city (deduped by
   * district) carrying a representative pincode/area, so it shares the LocationHit
   * shape. A blank query browses the first page. When `country` is given ("IN" or
   * "US") the backend restricts results to that country; it is appended only when set.
   * @param {string} query
   * @param {number} [limit]
   * @param {string} [country]  "IN" | "US"; omitted → no country filter.
   * @returns {Promise<LocationHit[]>}
   */
  async listCities(query, limit = 8, country) {
    const params = new URLSearchParams({ q: query ?? "", limit: String(limit) });
    if (country) {
      params.set("country", country);
    }
    /** @type {{ locations: any[] }} */
    const body = await this._request("GET", `/locations/cities?${params.toString()}`);
    return Array.isArray(body.locations) ? body.locations.map(mapLocation) : [];
  }

  /**
   * Reverse lookup: the localities registered under a pincode.
   * @param {string} pincode
   * @returns {Promise<LocationHit[]>}
   */
  async lookupPincode(pincode) {
    /** @type {{ locations: any[] }} */
    const body = await this._request("GET", `/locations/pincode/${encodeURIComponent(pincode)}`);
    return Array.isArray(body.locations) ? body.locations.map(mapLocation) : [];
  }
}
