"""The composition root.

This is the **only** place in the application where a port is bound to a
concrete adapter. Everything else receives its collaborators through its
constructor and never knows which implementation it got -- which is precisely
what makes GoogleMapsScraper swappable for JustDialScraper, and SQLite for
Postgres.

It is also the only place that owns *lifetimes*. Resources that must be created
once and torn down cleanly -- the Playwright browser, the database engine, the
HTTP client -- are built here and registered for shutdown, so the FastAPI
lifespan hook has exactly one thing to call.

Deliberately hand-written rather than pulled from a DI framework: the graph is
small, the wiring is explicit and greppable, and a reader can see the entire
object graph on one screen.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Self

from app.common.proxy import ProxyConfig
from app.common.rate_limiter import RateLimiter
from app.common.retry import RetryPolicy
from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.core.logging_config import get_logger
from app.domain.entities import RawBusiness
from app.domain.enums import SourceType
from app.domain.ports.auth import EntitlementPort, TokenValidatorPort
from app.domain.ports.browser import BrowserPort
from app.domain.ports.client_scrape import ClientScrapeBrokerPort
from app.domain.ports.enricher import EnricherPort
from app.domain.ports.exporter import ExporterPort
from app.domain.ports.health import HealthCheckPort
from app.domain.ports.http_client import HttpClientPort
from app.domain.ports.repository import (
    JobLeadRepositoryPort,
    JobRepositoryPort,
    LeadRepositoryPort,
    LocationRepositoryPort,
)
from app.domain.ports.scraper import ScraperPort
from app.domain.value_objects import Fingerprint
from app.infrastructure.auth import MockEntitlement, MockJwtValidator
from app.infrastructure.browser import PlaywrightBrowser
from app.infrastructure.client_scrape import InMemoryClientScrapeBroker
from app.infrastructure.db import Database, apply_migrations, create_database
from app.infrastructure.export import LeadExporter
from app.infrastructure.http import HttpxClient
from app.infrastructure.repositories import (
    SqlJobLeadRepository,
    SqlJobRepository,
    SqlLeadRepository,
    SqlLocationRepository,
)
from app.modules.scraping.categories import CategoryCatalogue
from app.modules.scraping.deduplicator import fingerprint_for
from app.modules.scraping.enrichment.website_enricher import WebsiteEnricher
from app.modules.scraping.providers.client import ClientScraper
from app.modules.scraping.providers.google_maps.client_instructions import (
    google_maps_instructions,
)
from app.modules.scraping.providers.google_maps.provider import GoogleMapsScraper
from app.modules.scraping.providers.google_places import (
    DailyRequestBudget,
    GooglePlacesScraper,
    PlacesTextSearchClient,
)
from app.modules.scraping.providers.openstreetmap import (
    NominatimGeocoder,
    OpenStreetMapScraper,
    OverpassClient,
)
from app.modules.scraping.providers.openstreetmap._transport import (
    NOMINATIM_THROTTLE,
    OVERPASS_THROTTLE,
)
from app.modules.scraping.registry import ScraperRegistry
from app.modules.scraping.runner import SearchRunner
from app.modules.system.checks import (
    BrowserHealthCheck,
    ConfigurationHealthCheck,
    DatabaseHealthCheck,
    ExportDirectoryHealthCheck,
    FilesystemHealthCheck,
)
from app.modules.system.service import HealthService

logger = get_logger(__name__)

ShutdownHook = Callable[[], Awaitable[None]]


class Container:
    """Builds and owns the application's object graph.

    Components are constructed lazily and cached, so importing the container is
    cheap and nothing expensive is built until it is first needed.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # Monotonic: immune to the system clock being adjusted mid-run, which
        # would otherwise make uptime jump or go negative.
        self._started_at: float = time.monotonic()
        self._shutdown_hooks: list[tuple[str, ShutdownHook]] = []

        # Lazily-built singletons.
        self._database: Database | None = None
        self._lead_repository: LeadRepositoryPort | None = None
        self._location_repository: LocationRepositoryPort | None = None
        self._category_catalogue: CategoryCatalogue | None = None
        self._job_repository: JobRepositoryPort | None = None
        self._job_lead_repository: JobLeadRepositoryPort | None = None
        self._browser: PlaywrightBrowser | None = None
        self._scraper_registry: ScraperRegistry | None = None
        self._http_client: HttpxClient | None = None
        self._osm_http_client_instance: HttpxClient | None = None
        self._google_places_http_client_instance: HttpxClient | None = None
        self._enricher: EnricherPort | None = None
        self._exporter: ExporterPort | None = None
        self._token_validator: TokenValidatorPort | None = None
        self._entitlement: EntitlementPort | None = None
        self._submit_rate_limiter: RateLimiter | None = None
        self._batch_rate_limiter: RateLimiter | None = None
        self._client_scrape_broker: ClientScrapeBrokerPort | None = None
        self._search_runner: SearchRunner | None = None
        self._health_checks: tuple[HealthCheckPort, ...] | None = None
        self._health_service: HealthService | None = None

    # -- Configuration ------------------------------------------------------
    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def started_at(self) -> float:
        """Process start time on the monotonic clock."""
        return self._started_at

    @property
    def uptime_seconds(self) -> float:
        return round(time.monotonic() - self._started_at, 3)

    # -- Persistence --------------------------------------------------------
    @property
    def database(self) -> Database:
        """The database engine, built once and owned for the process lifetime.

        Constructing it does not open a connection; `startup` initialises the
        schema and registers the dispose hook.
        """
        if self._database is None:
            self._database = create_database(self._settings)
        return self._database

    @property
    def lead_repository(self) -> LeadRepositoryPort:
        if self._lead_repository is None:
            self._lead_repository = SqlLeadRepository(self.database.session_factory)
        return self._lead_repository

    @property
    def job_repository(self) -> JobRepositoryPort:
        if self._job_repository is None:
            self._job_repository = SqlJobRepository(self.database.session_factory)
        return self._job_repository

    @property
    def job_lead_repository(self) -> JobLeadRepositoryPort:
        if self._job_lead_repository is None:
            self._job_lead_repository = SqlJobLeadRepository(self.database.session_factory)
        return self._job_lead_repository

    @property
    def location_repository(self) -> LocationRepositoryPort:
        if self._location_repository is None:
            self._location_repository = SqlLocationRepository(self.database.session_factory)
        return self._location_repository

    @property
    def category_catalogue(self) -> CategoryCatalogue:
        if self._category_catalogue is None:
            self._category_catalogue = CategoryCatalogue.default()
        return self._category_catalogue

    # -- Scraping -----------------------------------------------------------
    @property
    def browser(self) -> BrowserPort:
        """The headless browser the scrapers render pages with.

        Constructing it is cheap and does not launch Chromium -- the browser
        starts lazily on the first scrape (see `PlaywrightBrowser`).
        """
        return self._playwright_browser()

    def _playwright_browser(self) -> PlaywrightBrowser:
        if self._browser is None:
            self._browser = PlaywrightBrowser(self._settings, proxy=self._browser_proxy())
        return self._browser

    # -- Outbound proxy (Milestone 6, P4.2) ---------------------------------
    def _proxy(self) -> ProxyConfig | None:
        """The configured outbound proxy, or None when proxying is switched off.

        Built on demand rather than cached: it is a frozen three-field value, so
        constructing one costs nothing and there is no shared state to keep.
        """
        proxy = self._settings.proxy
        if not proxy.enabled:
            return None
        return ProxyConfig(server=proxy.server, username=proxy.username, password=proxy.password)

    def _browser_proxy(self) -> ProxyConfig | None:
        """The proxy for browser traffic -- the Google-Maps ban risk."""
        return self._proxy() if self._settings.proxy.use_for_browser else None

    def _http_proxy_url(self, *, use_proxy: bool) -> str | None:
        """The proxy as an httpx URL for one client, or None to let it go direct.

        Each HTTP client asks separately, because enrichment and OpenStreetMap
        have different reasons to be proxied (or not) -- see `ProxySection`.
        """
        if not use_proxy:
            return None
        proxy = self._proxy()
        return proxy.as_url() if proxy is not None else None

    @property
    def scraper_registry(self) -> ScraperRegistry:
        """Every provider the job runner can scrape with, keyed by source.

        Built once and cached. It holds the Google Maps provider and -- when
        `openstreetmap.enabled` -- the OpenStreetMap provider; adding the next one
        (JustDial, a directory) is a single line here and nothing else, since the
        Step-5 job runner resolves a request's providers through this registry and
        never names a concrete scraper. No browser is launched by building it (the
        Google provider only *holds* the lazily started browser; OSM uses no browser).
        """
        if self._scraper_registry is None:
            scrapers: list[ScraperPort] = [self._google_provider()]
            if self._settings.openstreetmap.enabled:
                scrapers.append(self._open_street_map_scraper())
            if self._settings.google_places.enabled:
                scrapers.append(self._google_places_scraper())
            self._scraper_registry = ScraperRegistry(scrapers)
        return self._scraper_registry

    def _google_provider(self) -> ScraperPort:
        """Google Maps, scraped either by this server or by the user's browser.

        Exactly one of the two is registered (Milestone 7,
        `client_scrape.google_execution`). They are mutually exclusive on purpose:
        an operator who has decided this server must never touch Google should not
        be one dropdown selection away from doing it anyway.
        """
        if self._settings.client_scrape.google_execution == "client":
            return ClientScraper(
                source=SourceType.GOOGLE_MAPS_CLIENT,
                broker=self.client_scrape_broker,
                instructions=google_maps_instructions,
            )
        return self._google_maps_scraper()

    @property
    def client_scrape_broker(self) -> ClientScrapeBrokerPort:
        """Routes scrape instructions between running jobs and users' browsers.

        Always built, even in 'server' execution mode: it holds no resources until
        a task is opened, and having it unconditionally keeps the API layer free of
        a mode check it would otherwise need on every client endpoint.
        """
        if self._client_scrape_broker is None:
            cs = self._settings.client_scrape
            self._client_scrape_broker = InMemoryClientScrapeBroker(
                claim_timeout_s=cs.claim_timeout_s,
                idle_timeout_s=cs.idle_timeout_s,
                max_records_multiplier=cs.max_records_multiplier,
            )
        return self._client_scrape_broker

    def _open_street_map_scraper(self) -> OpenStreetMapScraper:
        """Assemble the OpenStreetMap provider from its injected collaborators.

        Built only when `openstreetmap.enabled`; it uses a dedicated HTTP client so
        Nominatim/Overpass see the OSM User-Agent and timeout, not enrichment's.
        """
        osm = self._settings.openstreetmap
        http = self._osm_http_client()
        # The throttles are process-wide (one IP, one budget); only their limit is
        # configuration.
        for throttle in (NOMINATIM_THROTTLE, OVERPASS_THROTTLE):
            throttle.configure(max_concurrent=osm.max_concurrent_requests)
        return OpenStreetMapScraper(
            NominatimGeocoder(http, base_url=osm.nominatim_url),
            OverpassClient(http, base_url=osm.overpass_url),
            fingerprint=self._fingerprint(),
            retry_policy=self._osm_retry_policy(),
            max_elements=osm.max_elements,
            query_timeout_s=max(1, osm.request_timeout_ms // 1000),
        )

    def _google_places_scraper(self) -> GooglePlacesScraper:
        """Assemble the Google Places API provider. Built only when enabled."""
        places = self._settings.google_places
        client = PlacesTextSearchClient(
            self._google_places_http_client(),
            endpoint=places.endpoint,
            api_key=places.api_key,
            language_code=places.language_code,
            budget=DailyRequestBudget(places.max_requests_per_day),
        )
        return GooglePlacesScraper(
            client,
            fingerprint=self._fingerprint(),
            retry_policy=RetryPolicy(
                max_attempts=places.retry_max_attempts,
                base_delay_seconds=places.retry_base_delay_s,
                max_delay_seconds=places.retry_max_delay_s,
                multiplier=places.retry_multiplier,
                jitter=places.retry_jitter,
            ),
            max_pages=places.max_pages,
        )

    def _google_places_http_client(self) -> HttpxClient:
        """A dedicated client for the Places API, closed on shutdown when enabled.

        Never proxied: the API authenticates by key, not by IP, so a proxy would only
        add latency and a failure point.
        """
        if self._google_places_http_client_instance is None:
            places = self._settings.google_places
            self._google_places_http_client_instance = HttpxClient(
                user_agent="LeadGenerator/1.0",
                request_timeout_ms=places.request_timeout_ms,
                total_timeout_factor=2.0,
            )
        return self._google_places_http_client_instance

    def _osm_http_client(self) -> HttpxClient:
        """A dedicated HTTP client for OSM, with its own User-Agent and timeout.

        Separate from the enrichment client because Nominatim's usage policy wants a
        descriptive identity and OSM's endpoints need a longer timeout than a website
        fetch -- both are OSM configuration, not enrichment configuration. Closed on
        shutdown via its own hook (registered in `startup` when OSM is enabled).
        """
        if self._osm_http_client_instance is None:
            osm = self._settings.openstreetmap
            self._osm_http_client_instance = HttpxClient(
                user_agent=osm.user_agent,
                request_timeout_ms=osm.request_timeout_ms,
                proxy_url=self._http_proxy_url(
                    use_proxy=self._settings.proxy.use_for_openstreetmap
                ),
            )
        return self._osm_http_client_instance

    def _osm_retry_policy(self) -> RetryPolicy:
        """The OSM provider's retry/backoff schedule, entirely from configuration."""
        osm = self._settings.openstreetmap
        return RetryPolicy(
            max_attempts=osm.retry_max_attempts,
            base_delay_seconds=osm.retry_base_delay_s,
            max_delay_seconds=osm.retry_max_delay_s,
            multiplier=osm.retry_multiplier,
            jitter=osm.retry_jitter,
        )

    def _google_maps_scraper(self) -> GoogleMapsScraper:
        """Assemble the reference provider from its injected collaborators."""
        return GoogleMapsScraper(
            self._playwright_browser(),
            fingerprint=self._fingerprint(),
            retry_policy=self._scrape_retry_policy(),
            detail_fetch_enabled=self._settings.scraping.detail_fetch_enabled,
            detail_fetch_max=self._settings.scraping.detail_fetch_max,
            detail_fetch_budget_s=self._settings.scraping.detail_fetch_budget_s,
        )

    def _fingerprint(self) -> Callable[[RawBusiness], Fingerprint]:
        """The dedup identity strategy, bound to the configured region code.

        The collector calls this to deduplicate; binding `default_country_code`
        here is what keeps the region a configuration value rather than a
        constant buried in the fingerprinting code.
        """
        return partial(
            fingerprint_for,
            default_country_code=self._settings.scraping.default_country_code,
        )

    def _scrape_retry_policy(self) -> RetryPolicy:
        """The provider's retry/backoff schedule, entirely from configuration."""
        scraping = self._settings.scraping
        return RetryPolicy(
            max_attempts=scraping.retry_max_attempts,
            base_delay_seconds=scraping.retry_base_delay_s,
            max_delay_seconds=scraping.retry_max_delay_s,
            multiplier=scraping.retry_multiplier,
            jitter=scraping.retry_jitter,
        )

    # -- Enrichment ---------------------------------------------------------
    @property
    def http_client(self) -> HttpClientPort:
        """The pooled HTTP client enrichment fetches business websites with.

        Built once and closed on shutdown. Constructing it is cheap and opens no
        connection -- the pool is created on first use.
        """
        if self._http_client is None:
            self._http_client = HttpxClient(
                user_agent=self._settings.enrichment.user_agent,
                request_timeout_ms=self._settings.enrichment.request_timeout_ms,
                proxy_url=self._http_proxy_url(use_proxy=self._settings.proxy.use_for_enrichment),
                max_body_bytes=self._settings.enrichment.max_response_bytes,
                block_private_networks=self._settings.enrichment.block_private_networks,
                total_timeout_factor=2.0,
                allow_environment_proxies=self._settings.enrichment.allow_environment_proxies,
            )
        return self._http_client

    @property
    def enricher(self) -> EnricherPort:
        """The website enricher the job runner calls between scrape and persist.

        It shares the container's HTTP client, so every website fetch goes through
        one pool that is closed exactly once at shutdown.
        """
        if self._enricher is None:
            self._enricher = WebsiteEnricher(
                self.http_client,
                config=self._settings.enrichment,
                retry_policy=self._enrichment_retry_policy(),
            )
        return self._enricher

    def _enrichment_retry_policy(self) -> RetryPolicy:
        """The enricher's retry/backoff schedule, entirely from configuration."""
        enrichment = self._settings.enrichment
        return RetryPolicy(
            max_attempts=enrichment.retry_max_attempts,
            base_delay_seconds=enrichment.retry_base_delay_s,
            max_delay_seconds=enrichment.retry_max_delay_s,
            multiplier=enrichment.retry_multiplier,
            jitter=enrichment.retry_jitter,
        )

    @property
    def token_validator(self) -> TokenValidatorPort:
        """Validates bearer tokens for the API auth layer (Milestone 6).

        Selected by `auth.mode`: the development HS256 mock now, and NQD's JWKS
        validator once wired. Built once; holds no connection. Reading it under
        `mode='nqd'` before that adapter exists fails loudly rather than silently
        leaving the API open.
        """
        if self._token_validator is None:
            auth = self._settings.auth
            if auth.mode == "mock":
                self._token_validator = MockJwtValidator(secret=auth.mock_secret)
            else:
                raise ConfigurationError(
                    "The 'nqd' token validator is not wired yet; use auth.mode='mock'.",
                    details={"mode": auth.mode},
                )
        return self._token_validator

    @property
    def entitlement(self) -> EntitlementPort:
        """Resolves a caller's subscription for the API's 402 gate (Milestone 6).

        The config-driven mock now, NQD's real entitlement source once wired.
        Building it validates `mock_subscription_expires_at`, so a malformed date
        fails at startup rather than mid-request.
        """
        if self._entitlement is None:
            auth = self._settings.auth
            if auth.mode == "mock":
                self._entitlement = MockEntitlement(
                    active=auth.mock_subscription_active,
                    expires_at=self._parse_expiry(auth.mock_subscription_expires_at),
                )
            else:
                raise ConfigurationError(
                    "The 'nqd' entitlement source is not wired yet; use auth.mode='mock'.",
                    details={"mode": auth.mode},
                )
        return self._entitlement

    @staticmethod
    def _parse_expiry(raw: str) -> datetime | None:
        """Parse a config ISO-8601 expiry, treating a naive value as UTC."""
        if raw.strip() == "":
            return None
        try:
            parsed = datetime.fromisoformat(raw.strip())
        except ValueError as exc:
            raise ConfigurationError(
                "auth.mock_subscription_expires_at is not a valid ISO-8601 datetime.",
                details={"value": raw},
                cause=exc,
            ) from exc
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)

    @property
    def submit_rate_limiter(self) -> RateLimiter:
        """The per-user token bucket that caps search submissions (Milestone 6)."""
        if self._submit_rate_limiter is None:
            rl = self._settings.rate_limit
            self._submit_rate_limiter = RateLimiter(
                capacity=rl.submit_burst,
                refill_per_second=rl.submit_per_minute / 60.0,
            )
        return self._submit_rate_limiter

    @property
    def batch_rate_limiter(self) -> RateLimiter:
        """The per-user bucket that caps client scrape deliveries (Milestone 7).

        Its own bucket, not the submission one: a single honest scrape posts many
        batches, so sharing that budget would throttle the normal case.
        """
        if self._batch_rate_limiter is None:
            cs = self._settings.client_scrape
            self._batch_rate_limiter = RateLimiter(
                capacity=cs.batch_burst,
                refill_per_second=cs.batch_per_minute / 60.0,
            )
        return self._batch_rate_limiter

    @property
    def exporter(self) -> ExporterPort:
        """Renders a job's leads to a downloadable document (CSV in Phase 1)."""
        if self._exporter is None:
            self._exporter = LeadExporter()
        return self._exporter

    # -- Jobs ---------------------------------------------------------------
    @property
    def search_runner(self) -> SearchRunner:
        """The asynchronous job runner behind `POST /search`.

        Built once and cached; `startup` starts its worker and registers its
        `stop` as a shutdown hook so in-flight work is cancelled before the
        browser, HTTP client and database it depends on are torn down.
        """
        if self._search_runner is None:
            self._search_runner = SearchRunner(
                job_repository=self.job_repository,
                lead_repository=self.lead_repository,
                job_lead_repository=self.job_lead_repository,
                location_repository=self.location_repository,
                scraper_registry=self.scraper_registry,
                enricher=self.enricher,
                config=self._settings.jobs,
                default_country_code=self._settings.scraping.default_country_code,
            )
        return self._search_runner

    # -- Health -------------------------------------------------------------
    @property
    def health_checks(self) -> tuple[HealthCheckPort, ...]:
        """Every registered health probe.

        Step 3 extends this tuple with `BrowserHealthCheck`. The endpoint, the
        service and the response schema all pick up a new probe with no further
        change -- that is the point of the port.
        """
        if self._health_checks is None:
            self._health_checks = (
                ConfigurationHealthCheck(self._settings),
                FilesystemHealthCheck(self._settings),
                DatabaseHealthCheck(self._settings, self.database.ping),
                BrowserHealthCheck(self._settings, self._playwright_browser().health_snapshot),
                ExportDirectoryHealthCheck(self._settings),
            )
        return self._health_checks

    @property
    def health_service(self) -> HealthService:
        if self._health_service is None:
            self._health_service = HealthService(
                settings=self._settings,
                checks=self.health_checks,
                started_at=self._started_at,
            )
        return self._health_service

    # -- Lifecycle ----------------------------------------------------------
    def register_shutdown_hook(self, name: str, hook: ShutdownHook) -> None:
        """Register a coroutine to run when the application shuts down.

        Hooks run in reverse registration order (last in, first out), so a
        resource is always torn down before whatever it depends on.

        Args:
            name: Used in the shutdown log line, so a hook that hangs is
                identifiable rather than anonymous.
            hook: A zero-argument coroutine function.
        """
        self._shutdown_hooks.append((name, hook))
        logger.debug("Registered a shutdown hook.", extra={"hook": name})

    async def startup(self) -> Self:
        """Bring the container's eager resources up.

        Step 1 has none: the health checks are pure and lazily built. Step 2
        opens the database engine here, and Step 3 launches the browser. Keeping
        the hook in place from the start means those steps add a line, not a
        restructuring.
        """
        logger.info(
            "Container starting.",
            extra={
                "environment": self._settings.app.environment.value,
                "version": self._settings.app.version,
            },
        )
        await self._init_database()
        # The browser launches lazily, but register its teardown now so that
        # whenever it *is* started, it is guaranteed to be closed on shutdown.
        self.register_shutdown_hook("browser", self._playwright_browser().stop)
        # The enrichment HTTP client is built now (cheap; opens no connection) so
        # its pool is guaranteed to be closed on shutdown.
        self.register_shutdown_hook("http", self.http_client.aclose)
        # The OpenStreetMap provider owns a second pooled client (its own identity
        # and timeout); close it too, but only when the provider is enabled.
        if self._settings.openstreetmap.enabled:
            self.register_shutdown_hook("openstreetmap_http", self._osm_http_client().aclose)
        if self._settings.google_places.enabled:
            self.register_shutdown_hook(
                "google_places_http", self._google_places_http_client().aclose
            )
        # Touch the health service, the scraper registry and the enricher so that a
        # wiring mistake (a missing config value, two providers claiming one
        # source) surfaces at startup rather than on the first request. None of
        # these launches the browser or opens a connection.
        _ = self.health_service
        _ = self.scraper_registry
        _ = self.enricher
        # Start the job runner last so its shutdown hook runs first (LIFO),
        # cancelling any in-flight job before the browser/HTTP/DB it uses close.
        await self.search_runner.recover_interrupted()
        self.search_runner.start()
        self.register_shutdown_hook("job_runner", self.search_runner.stop)
        logger.info(
            "Container started.",
            extra={
                "health_checks": [check.name for check in self.health_checks],
                "scrapers": [source.value for source in self.scraper_registry.available],
                "enrichment": self._settings.enrichment.enabled,
                # Which outbound traffic leaves through the proxy -- worth one log
                # line, because a deployment that believes it is proxied while
                # scraping from its own IP is exactly how an IP gets banned.
                "proxy": self._proxy_summary(),
            },
        )
        return self

    def _proxy_summary(self) -> str:
        """A log-safe one-line summary of what the proxy is applied to."""
        proxy = self._proxy()
        if proxy is None:
            return "off"
        settings = self._settings.proxy
        scopes = [
            name
            for name, used in (
                ("browser", settings.use_for_browser),
                ("enrichment", settings.use_for_enrichment),
                ("openstreetmap", settings.use_for_openstreetmap),
            )
            if used
        ]
        return f"{proxy.describe()} -> {','.join(scopes) if scopes else 'nothing'}"

    async def _init_database(self) -> None:
        """Open the database, ensure its schema, and register its teardown.

        In-memory databases (tests, ephemeral runs) get their schema from the ORM
        metadata: an ``:memory:`` database has no history to migrate and lives
        only as long as the process. Durable databases are brought to the latest
        Alembic revision instead, so their schema is versioned and reversible.
        The migration runs in a worker thread because Alembic is synchronous and
        must not nest an event loop inside this one.
        """
        database = self.database
        # Fail fast: a broken connection should abort startup, not surface on the
        # first request.
        await database.ping()

        if database.is_memory:
            await database.create_all()
            logger.info("Database schema created from ORM metadata (in-memory).")
        else:
            await asyncio.to_thread(apply_migrations, self._settings.database_url())

        self.register_shutdown_hook("database", database.dispose)

    async def shutdown(self) -> None:
        """Run every shutdown hook, in reverse order, and never give up early.

        One hook raising must not prevent the rest from running -- a browser that
        fails to close cannot be allowed to leak the database connection pool
        too. Failures are logged and the teardown continues.
        """
        if not self._shutdown_hooks:
            logger.info("Container shutting down. No resources to release.")
            return

        logger.info(
            "Container shutting down.",
            extra={"hook_count": len(self._shutdown_hooks)},
        )

        for name, hook in reversed(self._shutdown_hooks):
            try:
                await hook()
                logger.debug("Shutdown hook completed.", extra={"hook": name})
            except Exception:  # one failing hook must not abort the rest
                logger.exception("A shutdown hook failed.", extra={"hook": name})

        self._shutdown_hooks.clear()
        logger.info("Container shut down.")


def build_container(settings: Settings) -> Container:
    """Construct the container. The single entry point to the object graph."""
    return Container(settings)
