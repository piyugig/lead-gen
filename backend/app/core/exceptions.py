"""The application's exception hierarchy.

Design rules:

* Every failure the application *expects* is modelled as an `AppError` subclass.
  Anything that escapes as a bare `Exception` is, by definition, a bug -- and the
  API layer reports it as `INTERNAL_ERROR` with a 500.

* Each error carries a **stable machine-readable `code`**. The Chrome extension
  branches on `error.code`, never on the human-readable message, so we are free
  to reword messages without breaking the client.

* Each error knows its own HTTP status. This keeps the mapping in one place
  instead of scattering `raise HTTPException(...)` through the business logic --
  which would drag FastAPI into layers that must stay framework-free.

* `details` carries structured context (which provider, which URL, how long it
  waited). It is what makes a log line actionable at 2am.

Subclasses defined here for *later* steps (scraping, browser, persistence,
export) are deliberately declared now: they are the contract that Steps 2-6
implement against, and defining them up front stops each step from inventing its
own ad-hoc error style.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Stable error identifiers shared by the backend and the Chrome extension."""

    # --- Generic -----------------------------------------------------------
    INTERNAL_ERROR = "INTERNAL_ERROR"
    CONFIGURATION_ERROR = "CONFIGURATION_ERROR"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    SUBSCRIPTION_REQUIRED = "SUBSCRIPTION_REQUIRED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"

    # --- Outbound I/O ------------------------------------------------------
    EXTERNAL_SERVICE_ERROR = "EXTERNAL_SERVICE_ERROR"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"

    # --- Persistence -------------------------------------------------------
    PERSISTENCE_ERROR = "PERSISTENCE_ERROR"
    DUPLICATE_LEAD = "DUPLICATE_LEAD"

    # --- Scraping ----------------------------------------------------------
    PROVIDER_NOT_FOUND = "PROVIDER_NOT_FOUND"
    SCRAPER_ERROR = "SCRAPER_ERROR"
    BROWSER_ERROR = "BROWSER_ERROR"
    PARSE_ERROR = "PARSE_ERROR"
    CAPTCHA_DETECTED = "CAPTCHA_DETECTED"
    BLOCKED_BY_TARGET = "BLOCKED_BY_TARGET"
    NO_RESULTS = "NO_RESULTS"
    CLIENT_SCRAPE_UNAVAILABLE = "CLIENT_SCRAPE_UNAVAILABLE"
    SCRAPE_TASK_NOT_FOUND = "SCRAPE_TASK_NOT_FOUND"

    # --- Enrichment --------------------------------------------------------
    ENRICHMENT_ERROR = "ENRICHMENT_ERROR"
    WEBSITE_UNREACHABLE = "WEBSITE_UNREACHABLE"

    # --- Jobs --------------------------------------------------------------
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    JOB_ALREADY_FINISHED = "JOB_ALREADY_FINISHED"
    JOB_CANCELLED = "JOB_CANCELLED"
    JOB_INTERRUPTED = "JOB_INTERRUPTED"

    # --- Export ------------------------------------------------------------
    EXPORT_ERROR = "EXPORT_ERROR"


class AppError(Exception):
    """Base class for every expected failure in the application.

    Attributes:
        code: Stable identifier the client branches on.
        http_status: The status the API layer should respond with.
        message: Human-readable description, safe to show a user.
        details: Structured, machine-readable context (never contains secrets).
        cause: The lower-level exception this wraps, if any.
        retryable: Whether retrying the exact same operation could plausibly
            succeed. Consumed by the retry policy in Step 3 -- a timeout is
            worth retrying, a validation error never is.
    """

    code: ErrorCode = ErrorCode.INTERNAL_ERROR
    http_status: int = 500
    default_message: str = "An unexpected error occurred."
    retryable: bool = False

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.message: str = message or self.default_message
        self.details: dict[str, Any] = details or {}
        self.cause: BaseException | None = cause
        super().__init__(self.message)
        if cause is not None:
            # Preserve the original traceback for the logs.
            self.__cause__ = cause

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the wire format consumed by the Chrome extension."""
        payload: dict[str, Any] = {
            "code": self.code.value,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            payload["details"] = self.details
        return payload

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(code={self.code.value!r}, "
            f"message={self.message!r}, details={self.details!r})"
        )


# ---------------------------------------------------------------------------
# Generic
# ---------------------------------------------------------------------------
class ConfigurationError(AppError):
    """The application is misconfigured and cannot safely start or continue.

    Raised during startup, which means an unreadable YAML file or an impossible
    port number fails loudly and immediately instead of surfacing as a bizarre
    error twenty minutes into a scrape.
    """

    code = ErrorCode.CONFIGURATION_ERROR
    http_status = 500
    default_message = "The application is misconfigured."


class ValidationError(AppError):
    """Caller-supplied input is invalid."""

    code = ErrorCode.VALIDATION_ERROR
    http_status = 422
    default_message = "The submitted data is invalid."


class NotFoundError(AppError):
    """The requested resource does not exist."""

    code = ErrorCode.NOT_FOUND
    http_status = 404
    default_message = "The requested resource was not found."


class ConflictError(AppError):
    """The request conflicts with the current state of the resource."""

    code = ErrorCode.CONFLICT
    http_status = 409
    default_message = "The request conflicts with the current state."


class AuthenticationError(AppError):
    """The caller is not authenticated: no token, or an invalid/expired one.

    Distinct from a subscription failure (a later phase), which is a 402 for an
    authenticated user whose subscription has lapsed. This is a 401: we do not know
    who you are.
    """

    code = ErrorCode.UNAUTHENTICATED
    http_status = 401
    default_message = "Authentication is required."


class SubscriptionRequiredError(AppError):
    """The caller is authenticated but has no active subscription.

    A 402 (Payment Required): distinct from a 401 (we do not know who you are). The
    extension maps this to its renew-lock screen; `details.reason` distinguishes a
    lapsed subscription from one that never existed.
    """

    code = ErrorCode.SUBSCRIPTION_REQUIRED
    http_status = 402
    default_message = "An active subscription is required."


class ServiceUnavailableError(AppError):
    """A dependency the application needs is not currently usable."""

    code = ErrorCode.SERVICE_UNAVAILABLE
    http_status = 503
    default_message = "A required service is unavailable."
    retryable = True


# ---------------------------------------------------------------------------
# Outbound I/O
# ---------------------------------------------------------------------------
class ExternalServiceError(AppError):
    """An upstream service (a website, a search engine) failed."""

    code = ErrorCode.EXTERNAL_SERVICE_ERROR
    http_status = 502
    default_message = "An external service failed."
    retryable = True


class OperationTimeoutError(AppError):
    """An operation exceeded its configured time budget.

    Deliberately *not* named `TimeoutError`: shadowing the builtin inside a
    package that also catches `asyncio.TimeoutError` is a trap for the next
    reader.
    """

    code = ErrorCode.TIMEOUT
    http_status = 504
    default_message = "The operation timed out."
    retryable = True


class RateLimitError(AppError):
    """We are sending requests faster than the target (or our own limiter) allows."""

    code = ErrorCode.RATE_LIMITED
    http_status = 429
    default_message = "Rate limit exceeded."
    retryable = True


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
class PersistenceError(AppError):
    """The database rejected an operation."""

    code = ErrorCode.PERSISTENCE_ERROR
    http_status = 500
    default_message = "A database error occurred."


class DuplicateLeadError(ConflictError):
    """A lead with the same fingerprint already exists.

    Note this is rarely *raised*: the repository upserts by fingerprint. It
    exists for the code paths that must treat a duplicate as an error rather
    than a merge (e.g. a future manual "add lead" endpoint).
    """

    code = ErrorCode.DUPLICATE_LEAD
    default_message = "This lead already exists."


# ---------------------------------------------------------------------------
# Scraping
# ---------------------------------------------------------------------------
class ScraperError(AppError):
    """Base class for every failure originating inside a scraper provider."""

    code = ErrorCode.SCRAPER_ERROR
    http_status = 502
    default_message = "The scraper failed."
    retryable = True


class ProviderNotFoundError(NotFoundError):
    """The requested scraper provider is not registered."""

    code = ErrorCode.PROVIDER_NOT_FOUND
    default_message = "The requested scraper provider is not available."


class BrowserError(ScraperError):
    """The browser failed to launch, navigate, or was closed unexpectedly."""

    code = ErrorCode.BROWSER_ERROR
    default_message = "The browser failed."


class ParseError(ScraperError):
    """The page loaded but its structure did not match our selectors.

    This is the error to watch: a spike in `PARSE_ERROR` means the target site
    changed its DOM and `selectors.py` needs updating.
    """

    code = ErrorCode.PARSE_ERROR
    default_message = "The page could not be parsed."
    retryable = False


class CaptchaDetectedError(ScraperError):
    """The target served a CAPTCHA or bot-verification interstitial.

    Not retryable: hammering the same request will only deepen the block. The
    job is finalised as PARTIAL when leads were already delivered (they are
    kept), or FAILED with this code when the wall came before any lead. The
    default message therefore says nothing about results: the runner adds that.
    """

    code = ErrorCode.CAPTCHA_DETECTED
    http_status = 503
    default_message = "The target site presented a CAPTCHA."
    retryable = False


class BlockedByTargetError(ScraperError):
    """The target refused us outright (HTTP 403, IP ban, "unusual traffic")."""

    code = ErrorCode.BLOCKED_BY_TARGET
    http_status = 503
    default_message = "The target site blocked the request."
    retryable = False


class ClientScrapeUnavailableError(ScraperError):
    """A client-executed scrape had no client: none took the task, or it vanished.

    The extension does the fetching for a client-executed provider (Milestone 7),
    so the side panel being closed, the browser quitting or the machine sleeping
    all look the same from here -- nobody is going to finish this task.

    Not retryable: retrying only waits out another lease. The runner treats it the
    way it treats an anti-bot wall, because the useful behaviour is identical --
    keep what was already delivered and stop asking for more.
    """

    code = ErrorCode.CLIENT_SCRAPE_UNAVAILABLE
    http_status = 503
    default_message = "The browser running this search stopped responding."
    retryable = False


class ScrapeTaskNotFoundError(NotFoundError):
    """A client referred to a scrape task that is unknown, finished or aborted.

    Expected in normal operation rather than exceptional: a reopened side panel or
    a duplicated tab can hold a task id the server has already moved past. The API
    answers 404 so a stale client stops instead of retrying forever.
    """

    code = ErrorCode.SCRAPE_TASK_NOT_FOUND
    default_message = "That scrape task is no longer active."


class NoResultsError(AppError):
    """The search was executed successfully but matched nothing.

    A first-class error rather than an empty list, because "Jaipur has no
    dentists" and "the scraper broke" must never look the same to the user.
    """

    code = ErrorCode.NO_RESULTS
    http_status = 404
    default_message = "The search returned no results."


# ---------------------------------------------------------------------------
# Enrichment
# ---------------------------------------------------------------------------
class EnrichmentError(AppError):
    """Website enrichment failed for a lead.

    Always non-fatal to the job: the lead is kept with status ENRICHMENT_FAILED.
    """

    code = ErrorCode.ENRICHMENT_ERROR
    http_status = 502
    default_message = "Enrichment failed."
    retryable = True


class WebsiteUnreachableError(EnrichmentError):
    """The lead's website did not respond, or responded with an error status."""

    code = ErrorCode.WEBSITE_UNREACHABLE
    default_message = "The website could not be reached."


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
class JobNotFoundError(NotFoundError):
    """No job exists with the given id."""

    code = ErrorCode.JOB_NOT_FOUND
    default_message = "The requested job was not found."


class JobAlreadyFinishedError(ConflictError):
    """The job has already reached a terminal state and cannot be acted upon."""

    code = ErrorCode.JOB_ALREADY_FINISHED
    default_message = "The job has already finished."


class JobCancelledError(AppError):
    """The job was cancelled by the user."""

    code = ErrorCode.JOB_CANCELLED
    http_status = 409
    default_message = "The job was cancelled."


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
class ExportError(AppError):
    """The export could not be produced or written."""

    code = ErrorCode.EXPORT_ERROR
    http_status = 500
    default_message = "The export failed."
