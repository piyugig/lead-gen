"""The configuration system.

One rule governs this module: **no value used by the application is written in
Python code**. Everything lives in `config/*.yaml` (defaults, committed) or
`.env` (secrets and machine-specific overrides, git-ignored), and is surfaced
here as a validated, fully-typed `Settings` object.

Resolution order, highest priority first:

    1. Process environment variables   (LG_SERVER__PORT=9000)
    2. .env file at the project root
    3. config/<environment>.yaml       (development / production / test)
    4. config/default.yaml

The layers deep-merge, so `config/production.yaml` only needs to state what
actually differs from the defaults.

Validation happens once, at import of the first `get_settings()` call. A bad
port number or an unwritable data directory therefore fails at startup with a
clear `ConfigurationError`, not halfway through a scrape.
"""

from __future__ import annotations

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlparse

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from app.core.constants import (
    CONFIG_DIR,
    DEFAULT_CONFIG_FILE,
    ENV_FILE,
    ENV_NESTED_DELIMITER,
    ENV_PREFIX,
    ENVIRONMENT_ENV_VAR,
    PROJECT_ROOT,
)
from app.core.exceptions import ConfigurationError


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------
class Environment(StrEnum):
    """The deployment environment, which selects the YAML override layer."""

    DEVELOPMENT = "development"
    PRODUCTION = "production"
    TEST = "test"


class LogLevel(StrEnum):
    """Standard library log levels, constrained so a typo fails at startup."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class LogFormat(StrEnum):
    """How a log record is rendered.

    `TEXT` is for humans reading a terminal; `JSON` is for the log file, where
    machine-parseable records make `jq`-style triage of a failed scrape possible.
    """

    TEXT = "text"
    JSON = "json"


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------
class Section(BaseModel):
    """Base for every configuration section.

    `frozen=True` here as well as on `Settings` is deliberate. Freezing only the
    outer model leaves `settings.server.port = 9000` perfectly legal, which would
    let one module mutate configuration that every other module has already read.
    Configuration is a fact about the process, not a variable.
    """

    # hide_input_in_errors: a rejected value (a malformed API key, a secret) must
    # never be echoed into a startup traceback or a log.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class AppSection(Section):
    """Identity of the running application."""

    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    environment: Environment
    debug: bool

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def is_test(self) -> bool:
        return self.environment is Environment.TEST


class ServerSection(Section):
    """HTTP server and CORS configuration."""

    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    reload: bool
    cors_origins: list[str] = Field(default_factory=list)
    cors_origin_regex: str | None = None
    graceful_shutdown_timeout: float = Field(gt=0)

    @model_validator(mode="after")
    def _warn_on_public_bind(self) -> ServerSection:
        """Refuse to bind to a public interface without an explicit opt-in.

        This is a local tool holding scraped personal data. Binding it to
        0.0.0.0 by accident would expose that data -- and an unauthenticated
        scraping API -- to the whole LAN. The opt-out is deliberately awkward.
        """
        public_binds = {"0.0.0.0", "::"}  # noqa: S104 - compared against, never bound
        if self.host in public_binds and os.getenv("LG_ALLOW_PUBLIC_BIND") != "1":
            raise ValueError(
                f"Refusing to bind to the public interface '{self.host}'. This service "
                "has no authentication and stores personal data. If you genuinely intend "
                "this, set the environment variable LG_ALLOW_PUBLIC_BIND=1."
            )
        return self


class PathsSection(Section):
    """Filesystem locations for runtime artefacts.

    Relative paths are resolved against the project root, never the process
    working directory, so behaviour does not change with how you launch the app.
    """

    data_dir: Path
    log_dir: Path
    export_dir: Path

    @field_validator("data_dir", "log_dir", "export_dir", mode="after")
    @classmethod
    def _resolve_against_root(cls, value: Path) -> Path:
        if value.is_absolute():
            return value
        return (PROJECT_ROOT / value).resolve()

    def all_dirs(self) -> tuple[Path, ...]:
        """Every directory the application expects to exist and be writable."""
        return (self.data_dir, self.log_dir, self.export_dir)


class LoggingSection(Section):
    """Console and file logging configuration."""

    level: LogLevel
    console_format: LogFormat
    file_format: LogFormat
    console_enabled: bool
    file_enabled: bool
    color: bool
    app_log_file: str = Field(min_length=1)
    error_log_file: str = Field(min_length=1)
    max_bytes: int = Field(gt=0)
    backup_count: int = Field(ge=0)
    log_requests: bool
    quiet_paths: list[str] = Field(default_factory=list)


class DatabaseSection(Section):
    """Database connection settings.

    Consumed in Step 2. Declared now because the health endpoint reports which
    database is configured, and because config belongs in config -- not in a
    module that happens to be written later.
    """

    url: str = Field(min_length=1)
    echo: bool
    busy_timeout_ms: int = Field(ge=0)
    enable_wal: bool

    @property
    def is_sqlite(self) -> bool:
        return self.url.startswith("sqlite")


# The request categories Playwright labels every network request with. Resource
# blocking is expressed against these, never against hardcoded hostnames, so it
# stays provider-agnostic; an unknown category in config is a typo we reject.
_PLAYWRIGHT_RESOURCE_TYPES: frozenset[str] = frozenset(
    {
        "document",
        "stylesheet",
        "image",
        "media",
        "font",
        "script",
        "texttrack",
        "xhr",
        "fetch",
        "eventsource",
        "websocket",
        "manifest",
        "other",
    }
)


class ScrapingSection(Section):
    """Browser and scraper behaviour.

    Consumed from Step 3 (the browser adapter and the providers). Declared here
    because every one of these is a knob an operator legitimately turns -- run
    headed to debug a selector, widen the timeout on a slow connection, change
    the region for phone normalisation -- and knobs belong in configuration.

    The stealth, resource-blocking and stability knobs (Step 3b-ii Module 3)
    follow the same rule: every anti-detection measure, every blocked request
    category, and every wait budget is configuration, so none of it is hardcoded
    in the engine and all of it can be tuned per deployment.
    """

    headless: bool
    navigation_timeout_ms: int = Field(gt=0)
    default_country_code: str = Field(min_length=1)
    locale: str = Field(min_length=1)
    user_agent: str = Field(min_length=1)
    viewport_width: int = Field(gt=0)
    viewport_height: int = Field(gt=0)
    max_scrolls: int = Field(ge=0)
    scroll_settle_ms: int = Field(ge=0)
    default_max_results: int = Field(gt=0)

    # Detail-page phone fallback (I1): open a result's detail page to fill a phone
    # its list card did not show. Only phone-less results are fetched, capped per
    # search to bound time and request volume against Google.
    detail_fetch_enabled: bool
    detail_fetch_max: int = Field(ge=0)
    # Wall-clock seconds one scrape may spend on detail pages before it stops.
    detail_fetch_budget_s: float = Field(default=90.0, gt=0)

    # --- Anti-detection (stealth) ------------------------------------------
    # Master switch for the stealth layer; when off, no launch flags, timezone
    # override, or navigator patches are applied.
    stealth_enabled: bool
    # The browser timezone, kept coherent with `locale` -- a locale/timezone
    # mismatch is itself a bot signal.
    timezone_id: str = Field(min_length=1)
    # Curated Chromium launch flags applied under stealth. Data, not code: an
    # operator can tune the fingerprint without a redeploy.
    launch_args: list[str] = Field(default_factory=list)

    # --- Resource blocking -------------------------------------------------
    # Abort non-essential requests for a faster, lighter, politer scrape.
    block_resources: bool
    # Playwright request *categories* to abort (image, media, font, ...). The
    # analytics/tracker "category" is expressed as URL keywords below, so
    # blocking never hardcodes a hostname.
    blocked_resource_types: list[str] = Field(default_factory=list)
    # Abort any request whose URL contains one of these substrings -- the
    # configurable analytics/trackers category. Empty by default.
    blocked_url_keywords: list[str] = Field(default_factory=list)

    # --- Waiting / stability -----------------------------------------------
    # A dynamic list counts as "settled" once its item count holds steady for
    # this long -- a deterministic DOM signal, preferred over a fixed sleep.
    stability_window_ms: int = Field(ge=0)
    # How often the item count is sampled while waiting for it to settle.
    stability_poll_ms: int = Field(gt=0)
    # Overall ceiling on waiting for a list to settle, so a perpetually-updating
    # page cannot hang the scrape.
    stability_timeout_ms: int = Field(gt=0)
    # Cap on the optional networkidle wait, which ad-heavy pages never reach.
    networkidle_timeout_ms: int = Field(ge=0)

    # --- Pagination guardrails ---------------------------------------------
    # Hard ceiling on pagination steps (scrolls or clicks), so no strategy can
    # loop forever -- infinite scrolling is never assumed.
    max_pagination_steps: int = Field(gt=0)
    # Stop after this many consecutive steps whose content signature is
    # unchanged: the feed has stopped producing anything new.
    max_no_progress_steps: int = Field(gt=0)
    # Overall wall-clock ceiling on a single paginated scrape.
    max_pagination_time_s: float = Field(gt=0)

    # --- Retry / backoff (provider scrape retries) -------------------------
    # Built into a `RetryPolicy` by the container and passed to every provider,
    # so the backoff schedule is an operator knob, never hardcoded at a call
    # site. Applies only to the idempotent initial navigation (transient timeout
    # or browser error); a failure after a result has been yielded is never
    # retried, because re-running would double-scrape.
    #
    # Total tries including the first; 1 disables retrying.
    retry_max_attempts: int = Field(ge=1)
    # The wait before the second attempt, in seconds.
    retry_base_delay_s: float = Field(ge=0)
    # A ceiling on the backoff wait, so it cannot run away.
    retry_max_delay_s: float = Field(ge=0)
    # The factor the delay grows by each attempt (2.0 = double).
    retry_multiplier: float = Field(ge=1.0)
    # Fraction of the delay added as randomness, in [0, 1], to de-synchronise
    # concurrent retries rather than let them resynchronise into a herd.
    retry_jitter: float = Field(ge=0.0, le=1.0)

    @field_validator("default_country_code", mode="after")
    @classmethod
    def _digits_only(cls, value: str) -> str:
        if not value.isdigit():
            raise ValueError("default_country_code must be digits only, e.g. '91'.")
        return value

    @field_validator("blocked_resource_types", mode="after")
    @classmethod
    def _known_resource_types(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - _PLAYWRIGHT_RESOURCE_TYPES)
        if unknown:
            valid = ", ".join(sorted(_PLAYWRIGHT_RESOURCE_TYPES))
            raise ValueError(
                f"Unknown Playwright resource type(s): {unknown}. Valid categories: {valid}."
            )
        return value


class EnrichmentSection(Section):
    """Website enrichment: fetching business sites to extract contact emails.

    Consumed from Step 4. Every value is an operator knob -- widen the timeout on a
    slow connection, present a different crawler identity -- so none of it is
    hardcoded in the HTTP client or the enricher. Later Step-4 modules add the
    crawl, extraction and politeness fields; this is the HTTP-client skeleton.
    """

    # Master switch: when off, enrichment is a no-op and leads pass through
    # unchanged (status stays NEW), so the feature can be disabled without code.
    enabled: bool
    # Per-request timeout when fetching a business website, in milliseconds.
    request_timeout_ms: int = Field(gt=0)
    # The most bytes of one response body to download; the rest is never fetched.
    max_response_bytes: int = Field(default=2_097_152, gt=0)
    # Refuse to fetch loopback/private/link-local/internal hosts (SSRF guard). Only
    # a test that serves a site from 127.0.0.1 turns this off.
    block_private_networks: bool = True
    # Route enrichment through HTTP(S)_PROXY/ALL_PROXY from the environment. Off by
    # default: behind a proxy the guard can only vet a URL's shape, not where its
    # name resolves (``169.254.169.254.nip.io``). Turn on only for a host that can
    # reach the internet solely through such a proxy. `proxy.use_for_enrichment`
    # (a configured proxy) is unaffected.
    allow_environment_proxies: bool = False
    # A coherent crawler identity, its own knob (separate from the stealth scraper
    # UA), sent on every enrichment request.
    user_agent: str = Field(min_length=1)
    # The most emails to keep per lead, after de-duplication.
    max_emails_per_lead: int = Field(gt=0)
    # Junk address fragments (placeholders, page-builders, trackers), matched
    # case-insensitively anywhere in an address. Data-driven, so tuning what counts
    # as junk never touches code.
    email_denylist: list[str] = Field(default_factory=list)
    # Ask each site's robots.txt before fetching, and honour a disallow.
    respect_robots: bool
    # Contact/about pages to fetch beyond the homepage. 0 = homepage only.
    max_contact_pages: int = Field(ge=0)
    # Markers (matched case-insensitively in a link's path or anchor text) that flag
    # a link as a contact/about page worth following. Data-driven.
    contact_link_keywords: list[str] = Field(default_factory=list)
    # Retry/backoff for the (idempotent) homepage fetch, built into a `RetryPolicy`
    # by the container. Only transient failures are retried; sub-pages are not.
    retry_max_attempts: int = Field(ge=1)
    retry_base_delay_s: float = Field(ge=0)
    retry_max_delay_s: float = Field(ge=0)
    retry_multiplier: float = Field(ge=1.0)
    retry_jitter: float = Field(ge=0.0, le=1.0)


class JobsSection(Section):
    """The asynchronous search-job runner (Step 5).

    Every value is an operator knob -- how many jobs run at once, how they are shared
    between tenants, how hard to enrich in parallel, how deep to buffer, how often to
    flush progress -- so none of it is hardcoded in the runner.
    """

    # --- Scheduling (Milestone 6, P4.2a) -----------------------------------
    # How many jobs may execute at once across ALL tenants. The runner used to run
    # exactly one; a shared deployment needs more, or one tenant's 30-minute
    # expanding sweep blocks everybody. Bounded because parallel jobs multiply
    # SQLite write pressure and container memory.
    max_concurrent_jobs: int = Field(gt=0)
    # How many of those slots a single owner may hold. This is what stops one
    # tenant filling the pool: their extra jobs wait while another tenant's job
    # starts. At 1, a single-tenant deployment behaves exactly as it always has --
    # one job at a time. The global cap always wins if this is set higher.
    max_concurrent_jobs_per_owner: int = Field(gt=0)
    # How many scrapes that drive the browser may run at once, across all jobs.
    # They share one Chromium and one outbound IP, so this is the tightest bound in
    # the runner: raising it costs memory and, against a search engine, invites a
    # block. Providers declare their own kind via `ScraperPort.requires_browser`.
    browser_scrape_concurrency: int = Field(gt=0)
    # The same bound for browser-free providers (HTTP APIs such as Overpass). Wider,
    # because the real limit there is the endpoint's politeness policy, not local
    # resources -- keep it modest anyway: those endpoints are free and shared.
    browserless_scrape_concurrency: int = Field(gt=0)
    # Ceiling on website enrichment fetches across ALL jobs. Without it, parallel
    # jobs multiply `lead_enrichment_concurrency` by the number of running jobs and
    # the deployment becomes a small crawler.
    global_enrichment_concurrency: int = Field(gt=0)

    # Websites enriched in parallel within a single job.
    lead_enrichment_concurrency: int = Field(gt=0)
    # Backpressure buffer between the scrape stream and the enrichment workers, so a
    # fast scrape cannot outrun enrichment and balloon memory.
    enrichment_queue_size: int = Field(gt=0)
    # How often (seconds) a running job's leads_found counter is flushed to the DB.
    progress_interval_s: float = Field(gt=0)
    # Cap on how many jobs `GET /search` returns.
    recent_jobs_limit: int = Field(gt=0)
    # Total wall-clock budget (seconds) for one expanding sweep -- the hard safety
    # stop so a search can never run forever (Milestone 5). Once exceeded the runner
    # stops starting new areas and finishes PARTIAL with what it has gathered.
    max_area_time_budget_s: float = Field(gt=0)
    # Absolute ceiling on how many localities one expanding search may scrape, a
    # second backstop alongside the time budget so a huge target over a dense
    # catalogue still terminates. Reaching it finishes PARTIAL.
    max_expansion_areas: int = Field(gt=0)
    # How many nearest not-yet-searched localities the runner pulls from the
    # catalogue per expansion step. Larger = fewer catalogue round-trips.
    nearest_batch_size: int = Field(gt=0)
    # How far (km) Phase 2 of an expanding search reaches into neighbouring
    # districts/cities. Phase 1 (the origin's own city) is unbounded; this bounds
    # only the spill beyond it.
    max_expansion_radius_km: float = Field(gt=0)


class OpenStreetMapSection(Section):
    """The OpenStreetMap (Overpass) provider (Milestone 3).

    A free, legal, browser-free source: a location is geocoded via Nominatim and a
    POI query is run against Overpass inside that area. Every value is an operator
    knob -- endpoints, identity, timeouts, caps, retry -- so nothing is hardcoded in
    the provider. Nominatim's usage policy requires a descriptive `user_agent` and a
    low request rate, which is why the identity and timeout are configuration, not
    constants.
    """

    # Master switch: when off, the provider is not built or registered, so a search
    # cannot select it. Lets the source be disabled without touching code.
    enabled: bool
    # The Nominatim geocoder base URL (location string -> coordinates + bbox).
    nominatim_url: str = Field(min_length=1)
    # The Overpass API endpoint that answers the POI query.
    overpass_url: str = Field(min_length=1)
    # A descriptive crawler identity, sent on every request -- required by
    # Nominatim's usage policy so operators can be contacted. Its own knob.
    user_agent: str = Field(min_length=1)
    # Per-request timeout for the geocode and Overpass calls, in milliseconds.
    request_timeout_ms: int = Field(gt=0)
    # Upper bound on elements Overpass returns for one query (a scrape cap that
    # complements the request's own max_results).
    max_elements: int = Field(gt=0)
    # How many Nominatim / Overpass requests may be in flight at once, process-wide
    # (per service). Request starts are also spaced (Nominatim: 1/s), but spacing
    # alone lets slow Overpass queries pile up and earn 429s.
    max_concurrent_requests: int = Field(default=2, ge=1)
    # Retry/backoff for the (idempotent) geocode + Overpass calls, built into a
    # `RetryPolicy` by the container. Only transient failures are retried.
    retry_max_attempts: int = Field(ge=1)
    retry_base_delay_s: float = Field(ge=0)
    retry_max_delay_s: float = Field(ge=0)
    retry_multiplier: float = Field(ge=1.0)
    retry_jitter: float = Field(ge=0.0, le=1.0)


class GooglePlacesSection(Section):
    """The Google Places API (New) provider: Google's data, without a browser.

    One Text Search request returns up to 20 places with phone and website, and
    pagination reaches at most 60 per query. Every request asking for phone or
    website is billed at the Text Search *Enterprise* SKU, so the request volume is
    capped here (`max_pages`, `max_requests_per_day`) -- an expanding sweep over
    hundreds of areas would otherwise run up a bill unnoticed.
    """

    # Master switch: off => not built or registered. Off by default: it needs a key.
    enabled: bool = False
    # The API key (Google Cloud -> Places API (New) enabled). A secret: set it from
    # the environment (LG_GOOGLE_PLACES__API_KEY), never in a committed file.
    api_key: str = ""
    # The Text Search (New) endpoint.
    endpoint: str = Field(
        default="https://places.googleapis.com/v1/places:searchText", min_length=1
    )
    # Per-request timeout, in milliseconds.
    request_timeout_ms: int = Field(default=15000, gt=0)
    # Pages fetched per query (20 places each; Google stops at 3 pages / 60 places).
    max_pages: int = Field(default=3, ge=1, le=3)
    # Language of names/addresses in the response.
    language_code: str = Field(default="en", min_length=2)
    # Process-wide cap on API requests per UTC day; 0 = no cap. Counted in memory,
    # so it restarts with the process -- a cost brake, not an accounting system.
    # 31/day keeps even a 31-day month (961) inside the Enterprise SKU's free
    # 1,000 a month -- as long as the process is not restarted mid-day.
    max_requests_per_day: int = Field(default=31, ge=0)
    # Retry/backoff for the idempotent search calls (429 and 5xx only).
    retry_max_attempts: int = Field(default=3, ge=1)
    retry_base_delay_s: float = Field(default=1.0, ge=0)
    retry_max_delay_s: float = Field(default=8.0, ge=0)
    retry_multiplier: float = Field(default=2.0, ge=1.0)
    retry_jitter: float = Field(default=0.2, ge=0.0, le=1.0)

    @field_validator("api_key")
    @classmethod
    def _strip_the_key(cls, value: str) -> str:
        """Trim a pasted key: a trailing newline from a secret file is not part of it."""
        return value.strip()

    @model_validator(mode="after")
    def _require_a_usable_key_when_enabled(self) -> GooglePlacesSection:
        """Enabled without a sendable key would fail every search; fail at startup.

        Checked only when the provider is on: with it off the key is never sent,
        so a leftover malformed value must not stop the whole service booting.
        """
        if not self.enabled:
            return self
        key = self.api_key
        if not key:
            raise ValueError(
                "google_places.enabled is true but google_places.api_key is empty. Set "
                "LG_GOOGLE_PLACES__API_KEY or turn the provider off."
            )
        if any(character.isspace() for character in key):
            raise ValueError("google_places.api_key must not contain whitespace.")
        # Sent as an HTTP header, which carries printable ASCII only: a non-ASCII
        # or control character would fail every request at send time.
        if any(not ("!" <= character <= "~") for character in key):
            raise ValueError("google_places.api_key must contain only printable ASCII characters.")
        return self


# ---------------------------------------------------------------------------
# YAML settings source
# ---------------------------------------------------------------------------
class YamlConfigSource(PydanticBaseSettingsSource):
    """Feeds a YAML file into pydantic-settings as one configuration layer.

    A missing file yields an empty layer rather than an error: only
    `config/default.yaml` is mandatory (enforced separately), because the
    environment-specific overlay is optional by design.
    """

    def __init__(self, settings_cls: type[BaseSettings], path: Path, *, required: bool) -> None:
        super().__init__(settings_cls)
        self._path = path
        self._required = required

    def _read(self) -> dict[str, Any]:
        if not self._path.is_file():
            if self._required:
                raise ConfigurationError(
                    f"Required configuration file is missing: {self._path}",
                    details={"path": str(self._path)},
                )
            return {}

        try:
            raw = self._path.read_text(encoding="utf-8")
            loaded = yaml.safe_load(raw)
        except OSError as exc:
            raise ConfigurationError(
                f"Configuration file could not be read: {self._path}",
                details={"path": str(self._path), "reason": str(exc)},
                cause=exc,
            ) from exc
        except yaml.YAMLError as exc:
            raise ConfigurationError(
                f"Configuration file is not valid YAML: {self._path}",
                details={"path": str(self._path), "reason": str(exc)},
                cause=exc,
            ) from exc

        if loaded is None:
            return {}
        if not isinstance(loaded, dict):
            raise ConfigurationError(
                f"Configuration file must contain a YAML mapping at the top level: {self._path}",
                details={"path": str(self._path), "found_type": type(loaded).__name__},
            )
        return loaded

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        # Required by the abstract base class. This source supplies the whole
        # mapping in __call__, so per-field lookup is never used.
        raise NotImplementedError

    def __call__(self) -> dict[str, Any]:
        return self._read()


def _resolve_environment() -> Environment:
    """Determine which environment overlay to load, before Settings exists.

    Chicken-and-egg: the settings object needs to know which YAML file to read,
    but that choice is itself configuration. We break the cycle by reading the
    environment variable directly, falling back to `app.environment` in
    default.yaml.
    """
    raw = os.getenv(ENVIRONMENT_ENV_VAR)

    if raw is None and DEFAULT_CONFIG_FILE.is_file():
        try:
            loaded = yaml.safe_load(DEFAULT_CONFIG_FILE.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigurationError(
                f"Could not read {DEFAULT_CONFIG_FILE} while resolving the environment.",
                details={"path": str(DEFAULT_CONFIG_FILE), "reason": str(exc)},
                cause=exc,
            ) from exc
        if isinstance(loaded, dict):
            app_section = loaded.get("app")
            if isinstance(app_section, dict):
                candidate = app_section.get("environment")
                raw = str(candidate) if candidate is not None else None

    if raw is None:
        return Environment.DEVELOPMENT

    try:
        return Environment(raw.strip().lower())
    except ValueError as exc:
        valid = ", ".join(e.value for e in Environment)
        raise ConfigurationError(
            f"Unknown environment {raw!r}. Valid values are: {valid}.",
            details={"provided": raw, "valid": [e.value for e in Environment]},
            cause=exc,
        ) from exc


# The development-only mock secret committed in config/default.yaml. Starting with
# auth enabled while it is still in use is refused (see Settings).
SHIPPED_MOCK_SECRET: Final[str] = "dev-only-mock-secret-change-me-in-production-32b"  # noqa: S105 -- the public dev value the guard refuses


class AuthSection(Section):
    """Authentication (Milestone 6): how a bearer token is validated.

    `enabled` is the master switch the API enforcement layer reads -- off leaves
    every route open, which is the backwards-compatible local-only default; a
    production deployment sets it on (`LG_AUTH__ENABLED=true`). `mode` selects the
    adapter: 'mock' verifies a development HS256 JWT against `mock_secret`; 'nqd'
    (wired when NQD's OAuth is available) verifies an RS256 token against NQD's JWKS.
    The `nqd_*` fields are placeholders until then.
    """

    enabled: bool
    mode: Literal["mock", "nqd"]
    # Shared HS256 secret for mode='mock'. Development only -- NOT a real secret;
    # anyone holding it can mint tokens. The real deployment uses mode='nqd'.
    mock_secret: str = Field(min_length=1)
    # Development entitlement (mode='mock'): whether a signed-in user is subscribed,
    # and an optional ISO-8601 expiry. Set active=false to simulate no subscription,
    # or an expiry in the past to simulate a lapsed one -- both -> 402.
    mock_subscription_active: bool = True
    mock_subscription_expires_at: str = ""
    nqd_issuer: str = ""
    nqd_jwks_url: str = ""
    nqd_audience: str = ""


# The proxy schemes every outbound adapter here can actually use: Chromium and
# httpx both speak HTTP/HTTPS proxies out of the box. SOCKS is deliberately
# excluded -- see `ProxySection`.
_PROXY_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})


class ProxySection(Section):
    """Outbound proxy for scraping traffic (Milestone 6, P4.2).

    A hosted deployment sends every request from one server IP, which is what
    Google's anti-bot systems key on -- so a shared instance gets blocked far
    sooner than a laptop does. Pointing this at a proxy (or a rotating proxy
    endpoint) spreads that load. Off by default: a local single-user run goes out
    over the user's own connection, which is both faster and free.

    `server` carries no credentials of its own -- Playwright takes them as
    separate fields, so they live in `username`/`password` here and are spliced
    into a URL only for the httpx adapters. Only http and https schemes are
    accepted: Chromium cannot authenticate a SOCKS proxy and httpx needs an extra
    dependency to speak SOCKS at all, so allowing socks5 would fail at runtime,
    mid-scrape, instead of loudly at config load.

    The `use_for_*` switches decide which traffic is proxied. The browser and
    enrichment fetches default on -- they are the ban risk. OpenStreetMap
    defaults off: Nominatim and Overpass are free community endpoints whose usage
    policy wants a stable, identifiable caller, and shared proxy addresses are
    frequently already blocked there.
    """

    enabled: bool
    server: str = ""
    username: str = ""
    password: str = ""
    use_for_browser: bool = True
    use_for_enrichment: bool = True
    use_for_openstreetmap: bool = False

    @field_validator("server", mode="after")
    @classmethod
    def _validate_server(cls, value: str) -> str:
        """A blank server is allowed (proxying off); anything else must be usable.

        No message echoes the value: it may embed a username and password, and
        these messages end up in the startup error and the logs. Only a scheme
        written before "://" is shown, since that part cannot hold credentials.
        """
        if not value:
            return value
        parsed = urlparse(value)
        if parsed.scheme not in _PROXY_SCHEMES:
            valid = ", ".join(sorted(_PROXY_SCHEMES))
            got = f"scheme {parsed.scheme!r}" if "://" in value else "no scheme"
            raise ValueError(
                f"proxy.server must use one of these schemes: {valid} "
                f"(got {got}). Chromium cannot authenticate SOCKS proxies."
            )
        if not parsed.hostname:
            raise ValueError("proxy.server needs a host, e.g. http://host:port.")
        if parsed.username or parsed.password:
            raise ValueError(
                "proxy.server must not embed credentials -- put them in "
                "proxy.username / proxy.password, which every adapter can use."
            )
        return value

    @model_validator(mode="after")
    def _require_a_server_when_enabled(self) -> ProxySection:
        """Turning proxying on without an endpoint is a misconfiguration, not a default.

        Silently falling back to a direct connection would be the worst outcome:
        the operator believes traffic is proxied while their server IP is exposed.
        """
        if self.enabled and not self.server:
            raise ValueError(
                "proxy.enabled is true but proxy.server is empty. Set the proxy "
                "endpoint (LG_PROXY__SERVER) or turn proxying off."
            )
        return self


class RateLimitSection(Section):
    """Per-user rate limiting (Milestone 6, P4.2).

    Caps how often one user may submit searches, so a single tenant cannot flood
    the shared serial runner or hammer a provider from the server's one IP.
    `enabled` is off by default (local single-tenant use); production sets it on.
    A token bucket: `submit_burst` tokens, refilled at `submit_per_minute`.
    """

    enabled: bool
    submit_per_minute: float = Field(gt=0)
    submit_burst: int = Field(gt=0)


class ClientScrapeSection(Section):
    """Scraping executed in the user's browser (Milestone 7).

    A hosted deployment sends every tenant's Google traffic from one IP, which is
    the signal anti-bot systems key on -- and when it trips it stops the product
    for everyone at once. Setting `google_execution` to 'client' moves the fetching
    into each user's own browser, so the request carries their address instead.

    The two are mutually exclusive on purpose: an operator who has decided the
    server must not touch Google should not be one dropdown selection away from
    doing it anyway. 'server' is the default, so nothing changes until an operator
    with a shipped extension opts in.

    The remaining fields exist because a client is untrusted and unreliable in
    ways a server-side provider is not -- it can vanish (the leases) and it can
    lie (the caps).
    """

    # 'server': the backend scrapes Google itself (the original behaviour).
    # 'client': the extension scrapes, and the backend only receives.
    google_execution: Literal["server", "client"]
    # How long a published task waits to be claimed before the job gives up on it.
    # Sized for "the side panel is not open right now", not for network latency.
    claim_timeout_s: float = Field(gt=0)
    # How long a claimed task may go silent before it is presumed dead. Must
    # comfortably exceed the client's slowest single page, or a working scrape
    # would be declared dead mid-run.
    idle_timeout_s: float = Field(gt=0)
    # Most records one POST may carry. Bounds a single abusive or buggy request.
    max_batch_size: int = Field(gt=0)
    # Ceiling on a task's total records, as a multiple of the search's own
    # max_results. Above 1 because deduplication happens after delivery, so an
    # honest client may legitimately send more rows than the search will keep.
    max_records_multiplier: float = Field(ge=1.0)
    # Longest accepted string in any delivered field. Nothing about a business
    # name or address needs more, and without it one request could carry megabytes.
    max_text_length: int = Field(gt=0)
    # Token bucket for result deliveries, per user. Separate from the submit limit
    # because a real scrape posts many batches per search -- sharing that budget
    # would throttle honest clients.
    batch_per_minute: float = Field(gt=0)
    batch_burst: int = Field(gt=0)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
class Settings(BaseSettings):
    """The fully validated application configuration.

    Injected everywhere via the DI container; never imported ad-hoc by a module
    that wants to peek at a value.
    """

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=ENV_NESTED_DELIMITER,
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="forbid",  # an unknown key in YAML is a typo, and typos must be loud
        frozen=True,  # configuration is immutable once loaded
        hide_input_in_errors=True,  # never echo a rejected secret into a traceback
    )

    app: AppSection
    server: ServerSection
    paths: PathsSection
    logging: LoggingSection
    database: DatabaseSection
    scraping: ScrapingSection
    enrichment: EnrichmentSection
    jobs: JobsSection
    openstreetmap: OpenStreetMapSection
    google_places: GooglePlacesSection = Field(default_factory=GooglePlacesSection)
    auth: AuthSection
    rate_limit: RateLimitSection
    proxy: ProxySection
    client_scrape: ClientScrapeSection

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Define the layer precedence. Earlier sources win."""
        environment = _resolve_environment()
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            file_secret_settings,
            YamlConfigSource(
                settings_cls, CONFIG_DIR / f"{environment.value}.yaml", required=False
            ),
            YamlConfigSource(settings_cls, DEFAULT_CONFIG_FILE, required=True),
        )

    @model_validator(mode="after")
    def _refuse_the_shipped_mock_secret(self) -> Settings:
        """Refuse to start with auth on, mode='mock' and the committed mock secret.

        That secret is in the repository, so anyone could mint a valid token for
        such an instance. docker-compose.yml already refuses to start without a
        secret of its own; this guard covers every other way of starting the app
        (k8s, a bare `uvicorn`). The test environment is exempt so fixtures can
        enable auth with the default config.
        """
        auth = self.auth
        if (
            auth.enabled
            and auth.mode == "mock"
            and auth.mock_secret == SHIPPED_MOCK_SECRET
            and not self.app.is_test
        ):
            raise ValueError(
                "auth is enabled in mode 'mock' with the mock_secret committed in "
                "config/default.yaml. Set LG_AUTH__MOCK_SECRET to 32+ random characters "
                "(or turn auth off with LG_AUTH__ENABLED=false)."
            )
        return self

    # --- Derived paths -----------------------------------------------------
    @property
    def app_log_path(self) -> Path:
        return self.paths.log_dir / self.logging.app_log_file

    @property
    def error_log_path(self) -> Path:
        return self.paths.log_dir / self.logging.error_log_file

    def sqlite_file(self) -> Path | None:
        """The on-disk SQLite file, or None for in-memory / non-SQLite databases.

        Used by the database health check in Step 2 and by the setup script,
        which must create the parent directory before SQLAlchemy touches it.
        """
        if not self.database.is_sqlite:
            return None
        _, _, tail = self.database.url.partition(":///")
        if not tail or tail == ":memory:":
            return None
        path = Path(tail)
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    def database_url(self) -> str:
        """The connection URL with any relative SQLite path made absolute.

        `config/default.yaml` promises that a relative SQLite path is resolved
        against the project root, and `ensure_directories` creates the directory
        there -- but SQLite itself resolves a relative path against the process
        working directory. Those two only agree when the app happens to be
        launched from the project root; started from `backend/` (which is what
        `scripts/run.ps1` does, so that `app` is importable) SQLite looks for a
        `backend/data/` that does not exist and startup dies with "unable to open
        database file". Absolutising here keeps the promise for every consumer --
        the engine and Alembic alike -- instead of at each call site.
        """
        sqlite_file = self.sqlite_file()
        if sqlite_file is None:
            return self.database.url
        scheme, _, _ = self.database.url.partition(":///")
        return f"{scheme}:///{sqlite_file.as_posix()}"

    def ensure_directories(self) -> None:
        """Create every runtime directory the application needs.

        Called once during startup, before logging handlers open their files.
        """
        targets = list(self.paths.all_dirs())
        sqlite_file = self.sqlite_file()
        if sqlite_file is not None:
            targets.append(sqlite_file.parent)

        for directory in targets:
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ConfigurationError(
                    f"Could not create the required directory: {directory}",
                    details={"path": str(directory), "reason": str(exc)},
                    cause=exc,
                ) from exc


# ---------------------------------------------------------------------------
# Accessors
# ---------------------------------------------------------------------------
_SETTINGS_LOAD_HINT: Final[str] = (
    "Check config/default.yaml, the environment overlay, and any LG_* environment "
    "variables or .env entries."
)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load, validate and cache the settings.

    Cached because configuration is immutable for the life of the process, and
    because re-reading three files on every dependency injection would be waste.

    Raises:
        ConfigurationError: If any layer is unreadable or the merged result
            fails validation.
    """
    try:
        return Settings()  # type: ignore[call-arg]  # every field is supplied by a settings source
    except ConfigurationError:
        raise  # already precise; do not re-wrap
    except ValidationError as exc:
        problems = [
            {
                "field": ".".join(str(part) for part in error["loc"]),
                "problem": error["msg"],
            }
            for error in exc.errors()
        ]
        summary = "; ".join(f"{p['field']}: {p['problem']}" for p in problems)
        raise ConfigurationError(
            f"Invalid configuration. {summary}. {_SETTINGS_LOAD_HINT}",
            details={"problems": problems},
            cause=exc,
        ) from exc


def reset_settings_cache() -> None:
    """Drop the cached settings so the next `get_settings()` re-reads the layers.

    Exists for the test suite, which mutates the environment between cases. It
    is never called by application code.
    """
    get_settings.cache_clear()
