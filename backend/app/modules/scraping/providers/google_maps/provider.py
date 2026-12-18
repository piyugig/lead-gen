"""`GoogleMapsScraper` -- the reference `ScraperPort` implementation.

This is the shape every future provider (JustDial, IndiaMART, Yellow Pages, a
directory) copies: it is *thin*. It owns only what is specific to one source --
the search URL, the navigation plan, and the translation of engine/DOM signals
into domain errors -- and delegates everything reusable:

* driving the browser  -> `BrowserPort.paginate` (Module 4),
* turning snapshots into deduplicated records -> `ResultCollector` (Module 2),
* parsing one snapshot  -> `parser.parse_snapshot` (this package),
* the selectors/URL/signatures -> `selectors.py` (this package).

It contains no Playwright, no HTML parsing, no dedup logic, and no fingerprint
strategy. What it *does* own is error meaning: it detects Google's CAPTCHA/block
walls, distinguishes a genuinely empty search (`NoResultsError`) from a stale-
selector break (`ParseError` from the parser), and re-raises every engine error
with provider context -- so only domain-level errors ever leave a provider.

Streaming is preserved end to end: a CAPTCHA detected mid-scroll raises *after*
the leads found before it have been yielded, which the job runner (Step 5) turns
into a PARTIAL job.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import replace

from app.common.retry import RetryPolicy
from app.core.exceptions import (
    AppError,
    BlockedByTargetError,
    BrowserError,
    CaptchaDetectedError,
    NoResultsError,
    OperationTimeoutError,
    ParseError,
)
from app.core.logging_config import get_logger
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.navigation import NavigationPlan, PageSnapshot, PaginationStrategy
from app.domain.ports.browser import BrowserPort
from app.domain.ports.scraper import ScraperPort
from app.domain.value_objects import Fingerprint
from app.modules.scraping.collector import ResultCollector
from app.modules.scraping.providers.google_maps import selectors
from app.modules.scraping.providers.google_maps.parser import (
    DetailFields,
    detect_block,
    parse_detail,
    parse_snapshot,
)

logger = get_logger(__name__)

# The static navigation plan for a Maps search: scroll the results feed, count
# cards, dismiss consent, stop on the end sentinel. Nothing here is query-
# dependent, so it is built once.
_NAVIGATION_PLAN = NavigationPlan(
    strategy=PaginationStrategy.SCROLL_FEED,
    item_selector=selectors.RESULT_CARD,
    scroll_selector=selectors.RESULTS_FEED,
    wait_for_selector=selectors.RESULTS_FEED,
    end_sentinel_selector=selectors.END_SENTINEL,
    consent_selectors=selectors.CONSENT_BUTTONS,
)

# Engine errors that are transient and, *before any result is yielded*, safe to
# retry (the initial navigation is idempotent). Never retried mid-stream.
_RETRYABLE_ENGINE_ERRORS = (OperationTimeoutError, BrowserError)

# The errors this provider surfaces, all re-raised with provider context.
_PROVIDER_ERRORS = (
    CaptchaDetectedError,
    BlockedByTargetError,
    ParseError,
    OperationTimeoutError,
    BrowserError,
)


def _default_jitter() -> float:
    return random.random()  # noqa: S311 - backoff jitter, not a security primitive


class GoogleMapsScraper(ScraperPort):
    """Streams `RawBusiness` records for a search, from Google Maps."""

    def __init__(
        self,
        browser: BrowserPort,
        *,
        fingerprint: Callable[[RawBusiness], Fingerprint],
        retry_policy: RetryPolicy,
        detail_fetch_enabled: bool = False,
        detail_fetch_max: int = 60,
        detail_fetch_budget_s: float = 90.0,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter_source: Callable[[], float] = _default_jitter,
    ) -> None:
        self._browser = browser
        self._fingerprint = fingerprint
        self._retry_policy = retry_policy
        # Detail-page phone fallback (I1): when on, a result whose list card showed
        # no phone has its detail page opened to fill one, up to `detail_fetch_max`
        # fetches per scrape (bounding both time and request volume against Google).
        self._detail_fetch_enabled = detail_fetch_enabled
        self._detail_fetch_max = detail_fetch_max
        # Cap on the time spent inside detail fetches per scrape (paging time is not
        # counted). Each fetch can take up to two navigation timeouts, and the paging
        # stream is paused meanwhile, so without this one area could run for many
        # minutes and blow straight through the job's time budget.
        self._detail_fetch_budget_s = detail_fetch_budget_s
        self._monotonic = monotonic
        self._sleep = sleep
        self._jitter_source = jitter_source

    @property
    def source(self) -> SourceType:
        return SourceType.GOOGLE_MAPS

    @property
    def requires_browser(self) -> bool:
        """Yes: every result comes from a rendered, paginated Maps page."""
        return True

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        # `job_id` is unused here: this provider fetches from the server, so it
        # needs no channel back to a particular user. Only a client-executed
        # provider does. See `ScraperPort.scrape` for why it is required anyway.
        del job_id
        url = self._build_url(query)
        context = {"provider": self.source.value, "term": query.term}
        logger.info(
            "Starting Google Maps scrape.",
            extra={"provider": self.source.value, "term": query.term, "max": query.max_results},
        )

        yielded = 0
        try:
            # aclosing on each layer: when the runner stops early, the whole chain
            # (and with it the browser context) closes now, inside the runner's
            # browser slot -- not later under GC, after the slot went to another job.
            async with (
                aclosing(self._collect_with_initial_retry(url, query.max_results)) as stream,
                aclosing(self._with_detail(stream)) as detailed,
            ):
                async for business in detailed:
                    yielded += 1
                    yield business
        except _PROVIDER_ERRORS as exc:
            # Only domain-level errors leave a provider, each with provider context.
            raise self._with_context(exc, context) from exc

        if yielded == 0:
            # A clean run that matched nothing: a distinct outcome from a failure.
            raise NoResultsError(
                f"Google Maps returned no results for {query.term!r}.", details=context
            )
        logger.info(
            "Google Maps scrape finished.",
            extra={"provider": self.source.value, "term": query.term, "count": yielded},
        )

    async def _collect_with_initial_retry(
        self, url: str, limit: int
    ) -> AsyncGenerator[RawBusiness]:
        """Collect, retrying a transient failure only while nothing has yielded.

        Once a result is streamed the run is no longer idempotent (re-running
        would double-scrape), so a later failure propagates to become a
        PARTIAL/FAILED job at Step 5 instead of being retried here.
        """
        attempt = 0
        while True:
            attempt += 1
            produced = 0
            try:
                async with aclosing(self._collect_once(url, limit)) as businesses:
                    async for business in businesses:
                        produced += 1
                        yield business
                return
            except _RETRYABLE_ENGINE_ERRORS as exc:
                if produced > 0 or attempt >= self._retry_policy.max_attempts:
                    raise
                delay = self._retry_policy.delay_for(attempt, self._jitter_source())
                logger.warning(
                    "Retrying the Google Maps scrape after a transient failure.",
                    extra={
                        "provider": self.source.value,
                        "reason": f"{type(exc).__name__}: {exc}",
                        "attempt": attempt,
                        "max_attempts": self._retry_policy.max_attempts,
                        "delay_seconds": round(delay, 3),
                    },
                )
                await self._sleep(delay)

    async def _collect_once(self, url: str, limit: int) -> AsyncGenerator[RawBusiness]:
        collector = ResultCollector(parse_snapshot, fingerprint=self._fingerprint)
        async with aclosing(
            collector.collect(self._guarded_snapshots(url), limit=limit)
        ) as businesses:
            async for business in businesses:
                yield business

    async def _guarded_snapshots(self, url: str) -> AsyncIterator[PageSnapshot]:
        """Pass engine snapshots through, raising on a Google anti-bot wall.

        Detection lives here (Google-specific), not in the engine (provider-
        agnostic). Raising mid-stream keeps every snapshot already yielded, so a
        wall becomes a PARTIAL result, not a lost run.

        The snapshot source is closed in a ``finally`` so that when a consumer
        stops early -- the collector reaching ``max_results``, or a ``GeneratorExit``
        thrown in from upstream -- the browser page and its context are torn down
        *now*, while the browser is still alive, instead of later under GC (which
        would raise a raw ``TargetClosedError`` on the already-closed browser and
        leak the context on every capped scrape). Mirrors ``ResultCollector._aclose``.
        """
        snapshots = self._browser.paginate(url, _NAVIGATION_PLAN)
        try:
            async for snapshot in snapshots:
                blocked = detect_block(snapshot.html)
                if blocked == "captcha":
                    raise CaptchaDetectedError()
                if blocked == "block":
                    raise BlockedByTargetError()
                yield snapshot
        finally:
            if isinstance(snapshots, AsyncGenerator):
                await snapshots.aclose()

    async def _with_detail(
        self, businesses: AsyncIterator[RawBusiness]
    ) -> AsyncGenerator[RawBusiness]:
        """Fill missing phones from each result's detail page (I1).

        Only results whose list card had no phone are fetched, and only up to
        `detail_fetch_max` per scrape. Streaming is preserved (each business is
        enriched as it flows through), and a detail-page failure is swallowed --
        the list-card data is kept -- so the fallback can never abort a scrape.
        """
        if not self._detail_fetch_enabled:
            async for business in businesses:
                yield business
            return

        fetched = 0
        # Only time spent on detail pages counts against the budget; list paging
        # (navigation, scrolling) has its own limit and must not use this one up.
        spent = 0.0
        async for business in businesses:
            place_url = business.extra.get("place_url")
            if (
                not business.raw_phone
                and place_url
                and fetched < self._detail_fetch_max
                and spent < self._detail_fetch_budget_s
            ):
                fetched += 1
                started = self._monotonic()
                business = await self._fill_from_detail(business, place_url)
                spent += self._monotonic() - started
            yield business

    async def _fill_from_detail(self, business: RawBusiness, place_url: str) -> RawBusiness:
        """Open a result's detail page and merge phone/website/address into it."""
        try:
            html = await self._browser.fetch(
                place_url, wait_for_selector=selectors.DETAIL_READY_SELECTOR
            )
        except _RETRYABLE_ENGINE_ERRORS as exc:
            # Best-effort: a slow or blocked detail page must not fail the scrape.
            logger.debug(
                "Detail-page fetch failed; keeping the list-card data.",
                extra={
                    "provider": self.source.value,
                    "business": business.name,
                    "reason": type(exc).__name__,
                },
            )
            return business
        return self._merge_detail(business, parse_detail(html))

    def _merge_detail(self, business: RawBusiness, detail: DetailFields) -> RawBusiness:
        """Fill only the fields the list card left empty; never overwrite one."""
        phone = business.raw_phone or detail.phone
        website = business.raw_website or detail.website
        address = business.address or detail.address
        if (phone, website, address) == (
            business.raw_phone,
            business.raw_website,
            business.address,
        ):
            return business  # the detail page added nothing
        logger.debug(
            "Filled lead fields from its detail page.",
            extra={"provider": self.source.value, "business": business.name},
        )
        return replace(business, raw_phone=phone, raw_website=website, address=address)

    def _build_url(self, query: SearchQuery) -> str:
        return selectors.build_search_url(query.term)

    def _with_context(self, exc: AppError, context: dict[str, str]) -> AppError:
        """Re-raise an error with provider/term context merged into its details."""
        merged = {**exc.details, **context}
        return type(exc)(exc.message, details=merged, cause=exc.cause)
