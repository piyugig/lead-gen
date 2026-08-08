"""A real-Chromium smoke test for the Playwright browser adapter.

Unlike the rest of the suite, this launches an actual headless browser. It is
the only thing that proves the adapter genuinely renders JavaScript, waits for
dynamic content, and scrolls a feed to load more -- behaviour no fake can vouch
for. It drives local ``file://`` pages, so it needs Chromium but no network, and
it is skipped cleanly where Chromium is not installed.

Launching Chromium costs ~1-2s, so the assertions are grouped into a few tests
rather than spread across many, to keep the number of launches (and the suite's
wall-clock) down.
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.config import Settings, reset_settings_cache
from app.core.exceptions import OperationTimeoutError
from app.domain.navigation import NavigationPlan, PaginationStrategy
from app.infrastructure.browser import PlaywrightBrowser

pytestmark = pytest.mark.integration

# A valid 1x1 transparent PNG, so that -- absent blocking -- the browser would
# load it successfully. Under image blocking the request is aborted and the
# element's onerror fires instead, which is what the blocking test asserts.
_PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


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
async def browser(
    chromium_available: None,
    temp_paths: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[PlaywrightBrowser]:
    # A short settle keeps the scroll test brisk; a short navigation timeout
    # keeps the deliberate-timeout assertion from waiting the full 30s default;
    # short stability windows keep the pagination test brisk.
    monkeypatch.setenv("LG_SCRAPING__SCROLL_SETTLE_MS", "60")
    monkeypatch.setenv("LG_SCRAPING__NAVIGATION_TIMEOUT_MS", "2500")
    monkeypatch.setenv("LG_SCRAPING__HEADLESS", "true")
    monkeypatch.setenv("LG_SCRAPING__STABILITY_WINDOW_MS", "120")
    monkeypatch.setenv("LG_SCRAPING__STABILITY_POLL_MS", "40")
    monkeypatch.setenv("LG_SCRAPING__STABILITY_TIMEOUT_MS", "2000")
    reset_settings_cache()
    instance = PlaywrightBrowser(Settings())  # type: ignore[call-arg]
    try:
        yield instance
    finally:
        await instance.stop()


def write_page(tmp_path: Path, name: str, html: str) -> str:
    path = tmp_path / name
    path.write_text(html, encoding="utf-8")
    return path.as_uri()


class TestRenderingAndWaiting:
    async def test_it_renders_and_waits_for_dynamic_content(
        self, browser: PlaywrightBrowser, tmp_path: Path
    ) -> None:
        # Not launched until the first fetch.
        assert browser.health_snapshot()["state"] == "idle"

        static_url = write_page(
            tmp_path, "static.html", "<html><body><h1>Hello Leads</h1></body></html>"
        )
        assert "Hello Leads" in await browser.fetch(static_url)

        # After a fetch the browser is up.
        assert browser.health_snapshot()["state"] == "running"

        # The element the scraper wants appears only after a script runs; the
        # wait is what makes reading the page reliable instead of racy.
        dynamic_url = write_page(
            tmp_path,
            "dynamic.html",
            """
            <html><body><script>
              setTimeout(() => {
                const node = document.createElement('div');
                node.id = 'ready';
                node.textContent = 'ready-content';
                document.body.appendChild(node);
              }, 100);
            </script></body></html>
            """,
        )
        assert "ready-content" in await browser.fetch(dynamic_url, wait_for_selector="#ready")


class TestScrolling:
    async def test_scrolling_loads_lazy_content_and_tolerates_a_missing_feed(
        self, browser: PlaywrightBrowser, tmp_path: Path
    ) -> None:
        # #feed appends an item each time it is scrolled, up to five -- a
        # miniature of a results feed that loads more as you scroll.
        feed_url = write_page(
            tmp_path,
            "feed.html",
            """
            <html><head><style>
              #feed { height: 150px; overflow: auto; }
              .spacer { height: 1000px; }
              .item { height: 400px; }
            </style></head><body>
            <div id="feed"><div class="spacer"></div></div>
            <script>
              let count = 0;
              const feed = document.getElementById('feed');
              feed.addEventListener('scroll', () => {
                if (count < 5) {
                  count++;
                  const item = document.createElement('div');
                  item.className = 'item';
                  item.textContent = 'item ' + count;
                  feed.appendChild(item);
                }
              });
            </script>
            </body></html>
            """,
        )
        html = await browser.fetch(feed_url, scroll_selector="#feed", max_scrolls=10)
        assert html.count('class="item"') >= 3

        # Scrolling a container that is not there must not raise.
        plain_url = write_page(tmp_path, "plain.html", "<html><body><p>no feed</p></body></html>")
        assert "no feed" in await browser.fetch(
            plain_url, scroll_selector="#missing", max_scrolls=5
        )


class TestStealthAndResourceBlocking:
    async def test_stealth_hides_webdriver_and_blocking_aborts_images(
        self, browser: PlaywrightBrowser, tmp_path: Path
    ) -> None:
        # Both assertions share one browser launch (stealth + blocking are on by
        # default via config), to keep Chromium starts down.

        # 1) The navigator.webdriver init-script patch: a real headless browser
        #    reports `true`; with stealth on the script forces `undefined`.
        wd_url = write_page(
            tmp_path,
            "webdriver.html",
            """
            <html><body><div id="out"></div><script>
              document.getElementById('out').textContent = 'wd:' + String(navigator.webdriver);
            </script></body></html>
            """,
        )
        wd_html = await browser.fetch(wd_url, wait_for_selector="#out")
        assert "wd:undefined" in wd_html

        # 2) Resource blocking by category: the image request is aborted, so the
        #    element's onerror fires and stamps the body -- even though the PNG
        #    itself is valid and would otherwise load.
        (tmp_path / "pixel.png").write_bytes(_PNG_1x1)
        img_url = write_page(
            tmp_path,
            "image.html",
            """
            <html><body>
              <img src="pixel.png"
                   onload="document.body.setAttribute('data-img', 'load')"
                   onerror="document.body.setAttribute('data-img', 'error')">
            </body></html>
            """,
        )
        img_html = await browser.fetch(img_url, wait_for_selector="body[data-img]")
        assert 'data-img="error"' in img_html


class TestPagination:
    async def test_it_scrolls_a_feed_dismisses_consent_and_stops_on_the_sentinel(
        self, browser: PlaywrightBrowser, tmp_path: Path
    ) -> None:
        # A miniature results feed: a consent overlay to dismiss, cards that
        # lazy-append on scroll up to four, then an end sentinel (#end).
        feed_url = write_page(
            tmp_path,
            "paginate.html",
            """
            <html><head><style>
              #feed { height: 120px; overflow: auto; }
              .spacer { height: 800px; }
              .card { height: 200px; }
            </style></head><body>
            <div id="consent">
              <button id="accept" onclick="document.getElementById('consent').remove()">OK</button>
            </div>
            <div id="feed"><div class="spacer"></div></div>
            <script>
              let count = 0;
              const feed = document.getElementById('feed');
              function addCard() {
                count++;
                const card = document.createElement('div');
                card.className = 'card';
                card.textContent = 'card ' + count;
                feed.appendChild(card);
                if (count >= 4) {
                  const end = document.createElement('div');
                  end.id = 'end';
                  end.textContent = 'no more results';
                  feed.appendChild(end);
                }
              }
              feed.addEventListener('scroll', () => { if (count < 4) addCard(); });
              addCard();
            </script>
            </body></html>
            """,
        )
        plan = NavigationPlan(
            strategy=PaginationStrategy.SCROLL_FEED,
            item_selector="div.card",
            scroll_selector="div#feed",
            wait_for_selector="div#feed",
            end_sentinel_selector="div#end",
            consent_selectors=("#accept",),
        )

        snapshots = [snapshot async for snapshot in browser.paginate(feed_url, plan)]

        # Several pagination steps, in order from step 0.
        assert len(snapshots) >= 2
        assert [s.step for s in snapshots] == list(range(len(snapshots)))
        # Consent was dismissed before the first snapshot was taken.
        assert 'id="accept"' not in snapshots[0].html
        # The feed grew as it scrolled, and the fourth card did load.
        assert snapshots[-1].html.count('class="card"') > snapshots[0].html.count('class="card"')
        assert "card 4" in snapshots[-1].html


class TestErrorTranslation:
    async def test_a_navigation_timeout_becomes_a_retryable_error(
        self, browser: PlaywrightBrowser, tmp_path: Path
    ) -> None:
        # A selector that never appears must surface as a retryable
        # OperationTimeoutError, not a raw Playwright exception.
        url = write_page(tmp_path, "empty.html", "<html><body></body></html>")

        with pytest.raises(OperationTimeoutError) as excinfo:
            await browser.fetch(url, wait_for_selector="#never-appears")

        assert excinfo.value.retryable is True
