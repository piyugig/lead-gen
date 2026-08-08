// The one error type the client raises.
//
// The backend returns every failure in a single envelope:
//   { error: { code, message, retryable, details, request_id } }
// so the extension has one error path, not three. ApiError mirrors that shape.
// UI code branches on `code` (stable), displays `message` (human-safe), respects
// `retryable`, and can surface `requestId` for support. Two synthetic codes cover
// the cases the backend cannot describe because the request never produced a
// proper envelope: BACKEND_UNREACHABLE and UNEXPECTED_RESPONSE.

/**
 * A normalised backend error.
 */
export class ApiError extends Error {
  /**
   * @param {object} init
   * @param {string} init.code
   * @param {string} init.message
   * @param {boolean} [init.retryable]
   * @param {Record<string, unknown> | null} [init.details]
   * @param {string | null} [init.requestId]
   * @param {number | null} [init.status]
   */
  constructor({ code, message, retryable = false, details = null, requestId = null, status = null }) {
    super(message);
    this.name = "ApiError";
    /** @type {string} Stable machine-readable code -- branch on this. */
    this.code = code;
    /** @type {boolean} Whether retrying the identical request could succeed. */
    this.retryable = retryable;
    /** @type {Record<string, unknown> | null} Structured context (never secrets). */
    this.details = details;
    /** @type {string | null} Correlation id to quote when reporting a problem. */
    this.requestId = requestId;
    /** @type {number | null} HTTP status, when there was a response. */
    this.status = status;
  }

  /**
   * Build an ApiError from a non-2xx Response by reading the error envelope.
   * Falls back to a synthetic UNEXPECTED_RESPONSE when the body is not the
   * envelope (e.g. a proxy 502 with an HTML page).
   * @param {Response} response
   * @returns {Promise<ApiError>}
   */
  static async fromResponse(response) {
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }

    const envelope = body && typeof body === "object" ? body.error : null;
    if (envelope && typeof envelope.code === "string") {
      return new ApiError({
        code: envelope.code,
        message: typeof envelope.message === "string" ? envelope.message : "The request failed.",
        retryable: Boolean(envelope.retryable),
        details: envelope.details ?? null,
        requestId: typeof envelope.request_id === "string" ? envelope.request_id : null,
        status: response.status,
      });
    }

    return new ApiError({
      code: "UNEXPECTED_RESPONSE",
      message: `The backend returned an unexpected ${response.status} response.`,
      retryable: response.status >= 500,
      status: response.status,
    });
  }

  /**
   * Build an ApiError for a request that never reached the backend (it is down,
   * the URL is wrong, or the host is blocked).
   * @param {unknown} cause
   * @returns {ApiError}
   */
  static fromNetworkError(cause) {
    const message = cause instanceof Error ? cause.message : String(cause);
    return new ApiError({
      code: "BACKEND_UNREACHABLE",
      message: "Could not reach the backend. Check that it is running.",
      retryable: true,
      details: { cause: message },
    });
  }
}
