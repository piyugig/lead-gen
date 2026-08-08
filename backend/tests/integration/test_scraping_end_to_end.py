"""Full-stack scraping integration tests (Step 3b-ii, Module 7).

Everything else in the suite tests a layer in isolation: the parser against
fixture HTML, the collector against a fake snapshot iterator, the provider
against a fake `BrowserPort`, the engine against a synthetic feed. This module
tests them *composed* -- the exact object graph the container wires -- driven by
a **real** headless Chromium.

It resolves the Google Maps scraper the way the Step-5 job runner will (through
`container.scraper_registry`), then points its target URL at a local ``file://``
page and drives a real scrape end to end: browser -> pagination -> block
detection -> collector (dedup + cap) -> the provider's real parser -> a
`RawBusiness` stream. The pages are the same contract fixtures the parser's unit
tests use, so a change to Google's markup surfaces here too.

Only the target URL is redirected (the one thing that must not hit the network);
every layer under it is the real, wired implementation. Chromium is required, so
the module skips cleanly where it is not installed, mirroring
``test_playwright_browser``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.config import Settings, reset_settings_cache
from app.core.container import build_container
from app.core.exceptions import CaptchaDetectedError, NoResultsError
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.infrastructure.browser import PlaywrightBrowser
from app.modules.scraping.providers.google_maps.provider import GoogleMapsScraper

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).parent.parent / "fixtures" / "google_maps"


@pytest.fixture(scope="session")
def chromium_available() -> None:
    """Skip this module unless Playwright's Chromium is actually installed."""
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
    except Exception as exc:
        pytest.skip(f"Playwright is unavailable: {exc}")
    if not executable.exists():
        pytest.skip("Chromium is not installed; run 'playwright install chromium'.")


@pytest.fixture
async def wired_scraper(
    chromium_available: None,
    temp_paths: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[GoogleMapsScraper]:
    """The Google Maps scraper exactly as the container assembles it.

    Brisk timing keeps the real-browser scrolls fast; the scraper is pulled from
    the registry (not built by hand) so the test exercises the Module 6 wiring.
    The browser it holds is stopped on teardown.
    """
    monkeypatch.setenv("LG_SCRAPING__HEADLESS", "true")
    monkeypatch.setenv("LG_SCRAPING__NAVIGATION_TIMEOUT_MS", "3000")
    monkeypatch.setenv("LG_SCRAPING__SCROLL_SETTLE_MS", "60")
    monkeypatch.setenv("LG_SCRAPING__STABILITY_WINDOW_MS", "120")
    monkeypatch.setenv("LG_SCRAPING__STABILITY_POLL_MS", "40")
    monkeypatch.setenv("LG_SCRAPING__STABILITY_TIMEOUT_MS", "2500")
    monkeypatch.setenv("LG_SCRAPING__MAX_NO_PROGRESS_STEPS", "2")
    reset_settings_cache()

    container = build_container(Settings())  # type: ignore[call-arg]
    scraper = container.scraper_registry.get(SourceType.GOOGLE_MAPS)
    assert isinstance(scraper, GoogleMapsScraper)
    try:
        yield scraper
    finally:
        browser = container.browser
        if isinstance(browser, PlaywrightBrowser):
            await browser.stop()


def _aim_at(scraper: GoogleMapsScraper, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Redirect the provider's target URL to a local page.

    The one seam a real-browser test must not leave open is the live Google URL;
    everything else -- navigation, pagination, detection, parsing -- stays real.
    """
    monkeypatch.setattr(scraper, "_build_url", lambda _query: url)


def _fixture_url(name: str) -> str:
    return (_FIXTURES / name).as_uri()


async def _drain(scraper: GoogleMapsScraper, query: SearchQuery) -> list[RawBusiness]:
    return [business async for business in scraper.scrape(query, job_id="test-job")]


_QUERY = SearchQuery(category="dentist", location="Jaipur", max_results=50)


class TestHappyPathThroughRealChromium:
    async def test_the_wired_scraper_streams_real_businesses(
        self, wired_scraper: GoogleMapsScraper, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _aim_at(wired_scraper, monkeypatch, _fixture_url("results_feed.html"))

        businesses = await _drain(wired_scraper, _QUERY)

        # The full pipeline reproduces the parser's contract, but through a real
        # browser render rather than a fixture string.
        assert [b.name for b in businesses] == [
            "Acme Dental Clinic",
            "Bright Smile Dental",
            "City Dental Care",
        ]
        first = businesses[0]
        assert first.source is SourceType.GOOGLE_MAPS
        assert first.source_ref == "0x396c4b1234567890:0xabcdef1234567890"
        assert first.rating == 4.6
        assert first.reviews_count == 128
        # `clean_url` stripped the tracking params off the website link.
        assert first.raw_website == "https://acmedental.example.com/"


class TestDeduplicationThroughRealChromium:
    async def test_duplicate_cards_collapse_to_one_business(
        self, wired_scraper: GoogleMapsScraper, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _aim_at(wired_scraper, monkeypatch, _fixture_url("duplicates.html"))

        businesses = await _drain(wired_scraper, _QUERY)

        # Three cards on the page, two share a feature id -> two unique leads.
        assert [b.name for b in businesses] == ["Dup Dental", "Unique Dental"]


class TestResultCapThroughRealChromium:
    async def test_it_caps_at_max_results_and_the_browser_survives_teardown(
        self, wired_scraper: GoogleMapsScraper, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _aim_at(wired_scraper, monkeypatch, _fixture_url("results_feed.html"))
        capped = SearchQuery(category="dentist", location="Jaipur", max_results=2)

        first_run = await _drain(wired_scraper, capped)
        assert len(first_run) == 2

        # Capping tears the snapshot source down early. The Module-5 fix makes
        # that teardown prompt and clean, so the shared browser is still up and a
        # second scrape reuses it without a leaked/closed context.
        second_run = await _drain(wired_scraper, capped)
        assert len(second_run) == 2


class TestEmptyResultThroughRealChromium:
    async def test_an_empty_feed_becomes_no_results(
        self, wired_scraper: GoogleMapsScraper, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _aim_at(wired_scraper, monkeypatch, _fixture_url("no_results.html"))

        with pytest.raises(NoResultsError) as excinfo:
            await _drain(wired_scraper, _QUERY)

        assert excinfo.value.details["provider"] == "google_maps"


class TestPartialResultsThroughRealChromium:
    async def test_a_captcha_mid_scroll_keeps_the_leads_found_before_it(
        self,
        wired_scraper: GoogleMapsScraper,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        # A real feed with two cards that, on the first scroll, grows an anti-bot
        # wall. The first snapshot is clean (two leads collected); the next one
        # trips detection -> CaptchaDetectedError raised *after* the partials, the
        # PARTIAL-results guarantee proven end to end through a real browser.
        page = tmp_path / "captcha_mid_scroll.html"
        page.write_text(
            """
            <html><head><style>
              div[role="feed"] { height: 120px; overflow: auto; }
              .spacer { height: 800px; }
              .Nv2PK { height: 300px; }
            </style></head><body>
            <div role="feed" aria-label="Results">
              <div><div class="Nv2PK">
                <a class="hfpxzc"
                   href="https://www.google.com/maps/place/Alpha/data=!4m5!3m4!1s0x1111111111111111:0x2222222222222222!8m2!3d26!4d75"
                   aria-label="E2E Alpha Dental"></a>
                <div class="qBF1Pd fontHeadlineSmall">E2E Alpha Dental</div>
                <div class="W4Efsd">Dentist &middot; Somewhere</div>
              </div></div>
              <div><div class="Nv2PK">
                <a class="hfpxzc"
                   href="https://www.google.com/maps/place/Beta/data=!4m5!3m4!1s0x3333333333333333:0x4444444444444444!8m2!3d26!4d75"
                   aria-label="E2E Beta Dental"></a>
                <div class="qBF1Pd fontHeadlineSmall">E2E Beta Dental</div>
                <div class="W4Efsd">Dentist &middot; Elsewhere</div>
              </div></div>
              <div class="spacer"></div>
            </div>
            <script>
              // Build the wall's text from fragments so the block signature is
              // NOT present verbatim in the page source -- only in the DOM after
              // the scroll injects it. Otherwise detect_block would match the
              // string literal on the very first (clean) snapshot.
              const feed = document.querySelector('div[role="feed"]');
              let tripped = false;
              feed.addEventListener('scroll', () => {
                if (!tripped) {
                  tripped = true;
                  const wall = document.createElement('div');
                  wall.id = 'wall';
                  const parts = ['unusual', 'traffic', 'from', 'your', 'computer', 'network'];
                  wall.textContent = 'Our systems have detected ' + parts.join(' ') + '.';
                  document.body.appendChild(wall);
                }
              });
            </script>
            </body></html>
            """,
            encoding="utf-8",
        )
        _aim_at(wired_scraper, monkeypatch, page.as_uri())

        collected: list[RawBusiness] = []
        with pytest.raises(CaptchaDetectedError) as excinfo:
            async for business in wired_scraper.scrape(_QUERY, job_id="test-job"):
                collected.append(business)

        assert [b.name for b in collected] == ["E2E Alpha Dental", "E2E Beta Dental"]
        assert excinfo.value.details["provider"] == "google_maps"
