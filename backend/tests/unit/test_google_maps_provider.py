"""Tests for `GoogleMapsScraper`, driven by a fake `BrowserPort` (no browser).

The fake yields fixture snapshots (or raises engine errors), so these assert the
provider's orchestration and -- most importantly -- its error translation: an
empty search becomes `NoResultsError`, an anti-bot wall becomes CAPTCHA/block
(after partial results), a transient failure retries only while nothing has been
yielded, and every error carries provider context.
"""

from __future__ import annotations

import functools
import time
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path

import pytest

from app.common.retry import RetryPolicy
from app.core.exceptions import (
    BlockedByTargetError,
    BrowserError,
    CaptchaDetectedError,
    NoResultsError,
    OperationTimeoutError,
    ParseError,
)
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.navigation import NavigationPlan, PageSnapshot
from app.domain.ports.browser import BrowserPort
from app.modules.scraping.deduplicator import fingerprint_for
from app.modules.scraping.providers.google_maps import selectors
from app.modules.scraping.providers.google_maps.provider import GoogleMapsScraper

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent.parent / "fixtures" / "google_maps"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


# A "run" is what one paginate() call does: raise before yielding, yield some
# snapshots, or yield some then raise mid-stream.
type Run = Exception | list[str] | tuple[list[str], Exception]


class FakeBrowser(BrowserPort):
    def __init__(self, runs: Sequence[Run], *, detail_html: str | Exception | None = None) -> None:
        self._runs = list(runs)
        self._index = 0
        self.calls: list[tuple[str, NavigationPlan]] = []
        # What `fetch` (the detail-page load, I1) returns: HTML, an error to raise,
        # or None to reject any call (the default -- detail fetching stays off).
        self._detail_html = detail_html
        self.fetch_calls: list[str] = []

    async def fetch(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_selector: str | None = None,
        max_scrolls: int = 0,
    ) -> str:
        self.fetch_calls.append(url)
        if self._detail_html is None:
            raise NotImplementedError
        if isinstance(self._detail_html, Exception):
            raise self._detail_html
        return self._detail_html

    async def paginate(self, url: str, plan: NavigationPlan) -> AsyncIterator[PageSnapshot]:
        self.calls.append((url, plan))
        run = self._runs[self._index]
        self._index += 1
        if isinstance(run, Exception):
            raise run
        htmls, error = (run, None) if isinstance(run, list) else run
        for step, html in enumerate(htmls):
            yield PageSnapshot(html=html, url=url, step=step)
        if error is not None:
            raise error


class ClosingBrowser(BrowserPort):
    """A browser whose `paginate` records when its generator is finalized.

    Models the real adapter, which closes the browser context in a `finally`.
    Lets a test assert the provider tears the snapshot source down promptly on an
    early stop, instead of leaking it until GC.
    """

    def __init__(self, htmls: Sequence[str]) -> None:
        self._htmls = list(htmls)
        self.closed = False

    async def fetch(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_selector: str | None = None,
        max_scrolls: int = 0,
    ) -> str:
        raise NotImplementedError

    async def paginate(self, url: str, plan: NavigationPlan) -> AsyncIterator[PageSnapshot]:
        try:
            for step, html in enumerate(self._htmls):
                yield PageSnapshot(html=html, url=url, step=step)
        finally:
            self.closed = True


async def _no_sleep(_delay: float) -> None:
    return None


def _scraper(
    browser: BrowserPort,
    *,
    max_attempts: int = 3,
    detail_fetch_enabled: bool = False,
    detail_fetch_max: int = 60,
    detail_fetch_budget_s: float = 90.0,
    monotonic: Callable[[], float] | None = None,
) -> GoogleMapsScraper:
    return GoogleMapsScraper(
        browser,
        fingerprint=functools.partial(fingerprint_for, default_country_code="91"),
        retry_policy=RetryPolicy(max_attempts=max_attempts, base_delay_seconds=0.0, jitter=0.0),
        detail_fetch_enabled=detail_fetch_enabled,
        detail_fetch_max=detail_fetch_max,
        detail_fetch_budget_s=detail_fetch_budget_s,
        monotonic=monotonic or time.monotonic,
        sleep=_no_sleep,
        jitter_source=lambda: 0.0,
    )


_QUERY = SearchQuery(category="dentist", location="Jaipur", max_results=50)


async def _drain(scraper: GoogleMapsScraper, query: SearchQuery = _QUERY) -> list[RawBusiness]:
    return [business async for business in scraper.scrape(query, job_id="test-job")]


class TestResourceDeclaration:
    def test_it_declares_that_it_needs_the_browser(self) -> None:
        # The job runner bounds browser scrapes on this (M6, P4.2a): every result
        # here comes from a rendered, paginated page, sharing one Chromium and one IP.
        assert _scraper(FakeBrowser([[]])).requires_browser is True


class TestHappyPath:
    async def test_streams_the_parsed_businesses(self) -> None:
        browser = FakeBrowser([[_fixture("results_feed.html")]])
        businesses = await _drain(_scraper(browser))
        assert [b.name for b in businesses] == [
            "Acme Dental Clinic",
            "Bright Smile Dental",
            "City Dental Care",
        ]

    async def test_builds_the_search_url_and_navigation_plan(self) -> None:
        browser = FakeBrowser([[_fixture("results_feed.html")]])
        await _drain(_scraper(browser))
        url, plan = browser.calls[0]
        assert url == "https://www.google.com/maps/search/dentist+in+Jaipur?hl=en"
        assert plan.item_selector == selectors.RESULT_CARD
        assert plan.scroll_selector == selectors.RESULTS_FEED

    def test_source_is_google_maps(self) -> None:
        assert _scraper(FakeBrowser([])).source is SourceType.GOOGLE_MAPS


class TestDeduplication:
    async def test_duplicate_businesses_are_collapsed(self) -> None:
        browser = FakeBrowser([[_fixture("duplicates.html")]])
        businesses = await _drain(_scraper(browser))
        assert [b.name for b in businesses] == ["Dup Dental", "Unique Dental"]


class TestEmptyAndBlocked:
    async def test_an_empty_search_raises_no_results(self) -> None:
        browser = FakeBrowser([[_fixture("no_results.html")]])
        with pytest.raises(NoResultsError) as excinfo:
            await _drain(_scraper(browser))
        assert excinfo.value.details["provider"] == "google_maps"
        assert excinfo.value.details["term"] == "dentist in Jaipur"

    async def test_a_captcha_before_any_result_raises_captcha(self) -> None:
        browser = FakeBrowser([[_fixture("captcha.html")]])
        with pytest.raises(CaptchaDetectedError) as excinfo:
            await _drain(_scraper(browser))
        assert excinfo.value.details["provider"] == "google_maps"

    async def test_a_captcha_mid_stream_keeps_the_results_found_before_it(self) -> None:
        browser = FakeBrowser([[_fixture("results_feed.html"), _fixture("captcha.html")]])
        collected: list[RawBusiness] = []
        with pytest.raises(CaptchaDetectedError):
            async for business in _scraper(browser).scrape(_QUERY, job_id="test-job"):
                collected.append(business)
        assert [b.name for b in collected] == [
            "Acme Dental Clinic",
            "Bright Smile Dental",
            "City Dental Care",
        ]

    async def test_an_outright_block_raises_blocked(self) -> None:
        browser = FakeBrowser([["<html><body>Error 403: access denied</body></html>"]])
        with pytest.raises(BlockedByTargetError):
            await _drain(_scraper(browser))


class TestParseErrorTranslation:
    async def test_a_stale_selector_page_raises_parse_error_with_context(self) -> None:
        stale = '<div role="feed"><div class="Other"></div></div>'
        browser = FakeBrowser([[stale]])
        with pytest.raises(ParseError) as excinfo:
            await _drain(_scraper(browser))
        assert excinfo.value.details["provider"] == "google_maps"


class TestPromptTeardown:
    async def test_capping_early_finalizes_the_snapshot_source(self) -> None:
        # One snapshot carries three cards; max_results=1 makes the collector stop
        # inside the first snapshot, closing the stream while paginate is still
        # suspended at its yield. The source must be finalized *now* (its finally
        # run), not left for GC -- otherwise the real adapter's context.close()
        # would run after browser.stop() and raise a raw TargetClosedError.
        browser = ClosingBrowser([_fixture("results_feed.html")])
        query = SearchQuery(category="dentist", location="Jaipur", max_results=1)
        collected = [
            business async for business in _scraper(browser).scrape(query, job_id="test-job")
        ]
        assert len(collected) == 1
        assert browser.closed is True

    @pytest.mark.parametrize("detail_fetch_enabled", [False, True])
    async def test_a_consumer_stopping_early_closes_the_browser_before_returning(
        self, detail_fetch_enabled: bool
    ) -> None:
        # The runner stops a provider at the sweep target and then releases its
        # browser slot. The page must be closed by then, not later under GC.
        browser = ClosingBrowser([_fixture("results_feed.html")])
        stream = _scraper(browser, detail_fetch_enabled=detail_fetch_enabled).scrape(
            _QUERY, job_id="test-job"
        )
        first = await anext(stream)
        assert first.name
        assert browser.closed is False

        await stream.aclose()  # type: ignore[attr-defined]

        assert browser.closed is True


class TestRetry:
    async def test_a_transient_failure_before_any_result_is_retried(self) -> None:
        browser = FakeBrowser([OperationTimeoutError("blip"), [_fixture("results_feed.html")]])
        businesses = await _drain(_scraper(browser, max_attempts=3))
        assert len(businesses) == 3
        assert len(browser.calls) == 2  # retried once

    async def test_a_transient_failure_is_not_retried_after_yielding(self) -> None:
        # Yields three, then the engine times out mid-stream: not idempotent, so
        # it propagates rather than re-scraping.
        browser = FakeBrowser([([_fixture("results_feed.html")], OperationTimeoutError("mid"))])
        collected: list[RawBusiness] = []
        with pytest.raises(OperationTimeoutError):
            async for business in _scraper(browser, max_attempts=3).scrape(
                _QUERY, job_id="test-job"
            ):
                collected.append(business)
        assert len(collected) == 3
        assert len(browser.calls) == 1  # not retried

    async def test_retries_are_exhausted_then_the_error_propagates(self) -> None:
        browser = FakeBrowser(
            [OperationTimeoutError("1"), OperationTimeoutError("2"), OperationTimeoutError("3")]
        )
        with pytest.raises(OperationTimeoutError):
            await _drain(_scraper(browser, max_attempts=3))
        assert len(browser.calls) == 3

    async def test_a_browser_error_is_retryable_too(self) -> None:
        browser = FakeBrowser([BrowserError("crash"), [_fixture("results_feed.html")]])
        businesses = await _drain(_scraper(browser, max_attempts=2))
        assert len(businesses) == 3


class TestDetailFallback:
    # results_feed.html has three cards: two with a card phone, one without
    # (City Dental Care) -- the phone-less one is the detail fallback's target.

    async def test_it_is_off_by_default_and_opens_no_detail_page(self) -> None:
        browser = FakeBrowser([[_fixture("results_feed.html")]])
        businesses = await _drain(_scraper(browser))
        assert browser.fetch_calls == []
        assert any(b.raw_phone is None for b in businesses)  # the gap stays empty

    async def test_it_fills_a_missing_phone_from_the_detail_page(self) -> None:
        browser = FakeBrowser(
            [[_fixture("results_feed.html")]], detail_html=_fixture("detail_page.html")
        )
        businesses = await _drain(_scraper(browser, detail_fetch_enabled=True))
        # Only the single phone-less card was fetched (the two with phones skipped).
        assert len(browser.fetch_calls) == 1
        assert all(b.raw_phone for b in businesses)
        city = next(b for b in businesses if b.name == "City Dental Care")
        assert city.raw_phone == "+911412345678"

    async def test_the_cap_bounds_the_number_of_detail_fetches(self) -> None:
        browser = FakeBrowser(
            [[_fixture("results_feed.html")]], detail_html=_fixture("detail_page.html")
        )
        await _drain(_scraper(browser, detail_fetch_enabled=True, detail_fetch_max=0))
        assert browser.fetch_calls == []  # cap of 0 -> no detail page opened

    async def test_the_time_budget_stops_detail_fetching(self) -> None:
        browser = FakeBrowser(
            [[_fixture("results_feed.html")]], detail_html=_fixture("detail_page.html")
        )
        await _drain(_scraper(browser, detail_fetch_enabled=True, detail_fetch_budget_s=0.0))
        assert browser.fetch_calls == []  # no budget -> no detail page opened

    async def test_paging_time_does_not_use_up_the_detail_budget(self) -> None:
        # The clock reads 500 s by the time the phone-less card arrives (a slow
        # feed), but no time was spent on detail pages yet, so it is still fetched.
        browser = FakeBrowser(
            [[_fixture("results_feed.html")]], detail_html=_fixture("detail_page.html")
        )
        ticks = iter([500.0, 501.0, 502.0, 503.0])
        await _drain(
            _scraper(
                browser,
                detail_fetch_enabled=True,
                detail_fetch_budget_s=10.0,
                monotonic=lambda: next(ticks),
            )
        )
        assert len(browser.fetch_calls) == 1

    async def test_a_detail_fetch_failure_keeps_the_list_data(self) -> None:
        browser = FakeBrowser(
            [[_fixture("results_feed.html")]], detail_html=OperationTimeoutError("detail timeout")
        )
        businesses = await _drain(_scraper(browser, detail_fetch_enabled=True))
        # The scrape still completes; the phone-less lead just keeps no phone.
        assert len(businesses) == 3
        assert len(browser.fetch_calls) == 1
        city = next(b for b in businesses if b.name == "City Dental Care")
        assert city.raw_phone is None
