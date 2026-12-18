"""The Playwright browser adapter -- the concrete `BrowserPort`.

It owns one Chromium instance for the life of the process and opens a fresh,
isolated context per `fetch`, so one scrape's cookies and storage never bleed
into the next. The browser is launched **lazily**, on the first fetch rather than
at startup: a headless Chromium is heavy (~150 MB, a real process), and neither
the test suite nor a run that only reads stored results should pay to start one.

Playwright's own exceptions are translated into the application's error
vocabulary at this boundary -- a navigation timeout becomes a retryable
`OperationTimeoutError`, any other browser failure a retryable `BrowserError` --
so nothing above this layer imports Playwright or has to know it exists.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing, asynccontextmanager, suppress

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    ProxySettings,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

try:  # Exported publicly in newer releases; private (but present) since 1.41.
    from playwright.async_api import TargetClosedError  # type: ignore[attr-defined,unused-ignore]
except ImportError:  # pragma: no cover - depends on the installed Playwright
    from playwright._impl._errors import TargetClosedError

from app.common.proxy import ProxyConfig
from app.core.config import ScrapingSection, Settings
from app.core.exceptions import AppError, BrowserError, OperationTimeoutError, ParseError
from app.core.logging_config import get_logger
from app.domain.navigation import NavigationPlan, PageSnapshot
from app.domain.ports.browser import BrowserPort
from app.infrastructure.browser import consent, pagination, resource_blocking, stealth, waiting

logger = get_logger(__name__)

# How many item texts feed the per-step content signature -- enough to detect a
# changed page, cheap to compute. An engine detail, not a provider knob.
_SIGNATURE_SAMPLE = 5

# How long the "is the browser itself still alive?" probe may take before the
# browser is treated as dead. Opening an empty context is near-instant on a
# healthy Chromium.
_PROBE_TIMEOUT_S = 5

# How long dropping a dead browser (closing it, then stopping its driver) may
# take, per call. `_discard` runs under the launch lock, so a hung driver must
# not hold that lock -- and with it every other scrape -- forever.
_DISCARD_TIMEOUT_S = 10

# Scrolls a container to its bottom and reports the new scroll height, so the
# caller can stop once the feed stops growing. Returns null if the element is
# gone, which ends scrolling immediately.
_SCROLL_TO_BOTTOM = """
(selector) => {
    const element = document.querySelector(selector);
    if (!element) return null;
    element.scrollTop = element.scrollHeight;
    return element.scrollHeight;
}
"""


def _driver_is_gone(exc: Exception, browser: Browser | None) -> bool:
    """Whether `exc` means the Playwright driver or Chromium itself has died.

    A browser that reports itself disconnected is dead whatever was raised. While
    it still reports "connected", a dead driver shows up as Playwright's bare
    `Exception("Connection closed while reading from the driver")`: exactly
    `Exception`, never a subclass. A subclass (UnicodeEncodeError, KeyError ...)
    comes from our own code running inside the page block.
    """
    if browser is None or not browser.is_connected():
        return True
    return type(exc) is Exception


class PlaywrightBrowser(BrowserPort):
    """Renders pages with a lazily-launched, shared headless Chromium."""

    def __init__(self, settings: Settings, *, proxy: ProxyConfig | None = None) -> None:
        self._config = settings.scraping
        # The outbound proxy every page load leaves through, or None to go direct
        # (Milestone 6, P4.2). Applied at launch rather than per context: one
        # browser serves the whole process, and a browser-wide proxy is the shape
        # Chromium supports without caveats. The container decides whether browser
        # traffic is proxied at all, so this adapter never reads the switch itself.
        self._proxy = proxy
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        # Set when a launched browser was found dead, or a (re)launch failed; cleared
        # only by a successful launch. `_discard` drops the browser object, so
        # without this the health check would report a broken engine as idle.
        self._failed = False
        # Serialises launch so two concurrent fetches cannot start two browsers.
        self._launch_lock = asyncio.Lock()

    async def fetch(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_selector: str | None = None,
        max_scrolls: int = 0,
    ) -> str:
        async with self._page(url, block=self._config.block_resources, action="load") as page:
            await page.goto(url, wait_until="domcontentloaded")
            if wait_for_selector is not None:
                await page.wait_for_selector(wait_for_selector)
            if scroll_selector is not None and max_scrolls > 0:
                await self._scroll_feed(page, scroll_selector, max_scrolls)
            return await page.content()

    async def paginate(self, url: str, plan: NavigationPlan) -> AsyncIterator[PageSnapshot]:
        # A provider may keep some assets (its layout depends on them); else the
        # global config default applies.
        block = (
            self._config.block_resources if plan.block_resources is None else plan.block_resources
        )
        async with self._page(url, block=block, action="paginate") as page:
            await page.goto(url, wait_until="domcontentloaded")
            controller = _PlaywrightPageController(page, self._config)
            limits = pagination.PaginationLimits(
                max_steps=self._config.max_pagination_steps,
                max_no_progress_steps=self._config.max_no_progress_steps,
                max_time_s=self._config.max_pagination_time_s,
            )
            # aclosing: when the consumer stops early, pagination is torn down here,
            # before the page and its context close, not later under GC.
            async with aclosing(pagination.paginate(controller, plan, limits=limits)) as snapshots:
                async for snapshot in snapshots:
                    yield snapshot

    @asynccontextmanager
    async def _page(self, url: str, *, block: bool, action: str) -> AsyncGenerator[Page]:
        """A configured page in a fresh context, with Playwright errors translated.

        Context and page creation sit *inside* the translation, so a browser that
        died between scrapes surfaces as a retryable `BrowserError` rather than a
        raw Playwright exception the callers do not recognise. Closing the context
        never raises: on a dead browser it would only mask the real error.
        """
        context: BrowserContext | None = None
        # The browser this page belongs to. Every "it died" decision below is about
        # this one, never whatever `self._browser` holds by then: another scrape may
        # already have relaunched a fresh, healthy browser in the meantime.
        browser: Browser | None = None
        try:
            browser = await self._ensure_browser()
            try:
                context = await self._new_context(browser)
                page = await context.new_page()
            except PlaywrightError:
                raise
            except Exception as exc:
                # Not a Playwright error: the driver process itself is gone (its pipe
                # closed), while the browser object still reports "connected". Every
                # later scrape would fail the same way, so drop it and relaunch next time.
                await self._retire(browser)
                raise BrowserError(
                    "The browser driver stopped responding; it will be restarted.",
                    details={"url": url},
                    cause=exc,
                ) from exc
            page.set_default_timeout(self._config.navigation_timeout_ms)
            page.set_default_navigation_timeout(self._config.navigation_timeout_ms)
            await resource_blocking.install(
                page,
                enabled=block,
                blocked_types=self._config.blocked_resource_types,
                blocked_keywords=self._config.blocked_url_keywords,
            )
            yield page
        except PlaywrightTimeoutError as exc:
            raise OperationTimeoutError(
                f"Timed out ({action}) {url}.", details={"url": url}, cause=exc
            ) from exc
        except TargetClosedError as exc:
            # Newer Playwright reports a dead driver (or a crashed Chromium) as
            # TargetClosedError while `is_connected()` still says True -- but also a
            # single crashed tab ("Page crashed"), which leaves Chromium healthy and
            # every other open page (a list page mid-pagination) still working.
            # Probe the browser: only a dead one is dropped and relaunched.
            if await self._is_gone(browser):
                await self._retire(browser)
                raise BrowserError(
                    "The browser closed unexpectedly; it will be restarted.",
                    details={"url": url},
                    cause=exc,
                ) from exc
            raise BrowserError(
                f"Failed to {action} {url}.", details={"url": url}, cause=exc
            ) from exc
        except PlaywrightError as exc:
            raise BrowserError(
                f"Failed to {action} {url}.", details={"url": url}, cause=exc
            ) from exc
        except AppError:
            # Already in the application's vocabulary (raised by our own page code).
            raise
        except Exception as exc:
            if not _driver_is_gone(exc, browser):
                # A bug in the caller's own page code (e.g. a UnicodeEncodeError
                # while building a signature). Chromium is fine: keep it, and fail
                # this page without a retry, since the same input fails the same way.
                raise ParseError(
                    f"Processing the page failed ({action}) {url}.",
                    details={"url": url, "error": type(exc).__name__},
                    cause=exc,
                ) from exc
            # The driver died mid-page (e.g. Chromium OOM-killed): Playwright then
            # raises a plain Exception ("Connection closed while reading from the
            # driver"), not its own type. Drop the dead engine so health reports
            # it and the next fetch relaunches, and keep the error retryable so the
            # runner's provider isolation handles it.
            await self._retire(browser)
            raise BrowserError(
                "The browser driver stopped responding; it will be restarted.",
                details={"url": url},
                cause=exc,
            ) from exc
        finally:
            if context is not None:
                # Never raises: on a dead driver it would only mask the real error.
                try:
                    await context.close()
                except Exception:
                    logger.debug("Closing a browser context failed.", exc_info=True)

    async def _new_context(self, browser: Browser) -> BrowserContext:
        """Open a fresh, isolated context with the stealth layer applied.

        Shared by `fetch` and `paginate` so a scrape's identity, timezone and
        init-script patches are configured in exactly one place.
        """
        context = await browser.new_context(
            user_agent=self._config.user_agent,
            locale=self._config.locale,
            viewport={
                "width": self._config.viewport_width,
                "height": self._config.viewport_height,
            },
            **stealth.context_options(
                timezone_id=self._config.timezone_id,
                enabled=self._config.stealth_enabled,
            ),
        )
        for script in stealth.init_scripts(enabled=self._config.stealth_enabled):
            await context.add_init_script(script)
        return context

    async def _ensure_browser(self) -> Browser:
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        async with self._launch_lock:
            # Re-check inside the lock: another coroutine may have launched it
            # while we waited.
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            if self._browser is not None:
                # It was launched and is now disconnected: Chromium crashed or was
                # OOM-killed, and the Playwright driver may have died with it
                # ("handler is closed"). Reusing that driver would fail every launch
                # from here on, so tear both down and start clean.
                logger.warning("The headless browser is gone; restarting it.")
                self._failed = True
                await self._discard()
            try:
                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=self._config.headless,
                    args=stealth.launch_args(
                        enabled=self._config.stealth_enabled,
                        args=self._config.launch_args,
                    ),
                    proxy=self._launch_proxy(),
                )
            except Exception as exc:
                # Never keep a half-dead driver: the next fetch retries from scratch.
                # (Any exception: a dead driver does not raise Playwright's own type.)
                await self._mark_dead()
                raise BrowserError(
                    "The browser failed to launch. If Chromium is not installed, "
                    "run 'playwright install chromium'.",
                    cause=exc,
                ) from exc
            self._failed = False
            logger.info(
                "Headless browser launched.",
                extra={
                    "headless": self._config.headless,
                    # describe() redacts the credentials; the password never lands
                    # in a log file.
                    "proxy": self._proxy.describe() if self._proxy is not None else "none",
                },
            )
            return self._browser

    async def _is_gone(self, browser: Browser | None) -> bool:
        """Whether `browser` is really dead, rather than one of its tabs.

        `is_connected()` alone cannot tell: a dead driver can leave it True. So a
        connected browser is probed by opening (and closing) a throwaway context,
        bounded so a hung driver cannot stall the scrape.
        """
        if browser is None or not browser.is_connected():
            return True
        try:
            async with asyncio.timeout(_PROBE_TIMEOUT_S):
                probe = await browser.new_context()
                await probe.close()
        except Exception:
            return True
        return False

    async def _retire(self, browser: Browser | None) -> None:
        """Drop `browser` as dead -- but only if it is still the current one.

        A page left over from an older browser must never close the one another
        scrape has since relaunched. Taken under the launch lock, so a retirement
        and a relaunch cannot interleave.
        """
        async with self._launch_lock:
            if browser is not None and self._browser is not browser:
                return
            await self._mark_dead()

    async def _mark_dead(self) -> None:
        """Record a dead browser or driver and drop both, so health says `crashed`.

        Callers outside `_ensure_browser` go through `_retire`, which holds the lock.
        """
        self._failed = True
        await self._discard()

    async def _discard(self) -> None:
        """Drop the browser and driver without raising, so the next launch is fresh.

        Each close is bounded by `_DISCARD_TIMEOUT_S`: the browser being dropped is
        often one whose driver has hung, and this runs under the launch lock.
        """
        browser, driver = self._browser, self._playwright
        self._browser = None
        self._playwright = None
        if browser is not None:
            with suppress(Exception):
                async with asyncio.timeout(_DISCARD_TIMEOUT_S):
                    await browser.close()
        if driver is not None:
            with suppress(Exception):
                async with asyncio.timeout(_DISCARD_TIMEOUT_S):
                    await driver.stop()

    def _launch_proxy(self) -> ProxySettings | None:
        """The proxy in Playwright's shape, or None to launch without one.

        Credentials are only included when there are any: Chromium treats an
        empty username as a request to authenticate and would fail the handshake
        against an anonymous proxy.
        """
        if self._proxy is None:
            return None
        settings: ProxySettings = {"server": self._proxy.server}
        if self._proxy.has_credentials:
            settings["username"] = self._proxy.username
            settings["password"] = self._proxy.password
        return settings

    async def _scroll_feed(self, page: Page, selector: str, max_scrolls: int) -> None:
        """Scroll `selector` to the bottom repeatedly until it stops growing."""
        previous_height = -1
        for _ in range(max_scrolls):
            height = await page.evaluate(_SCROLL_TO_BOTTOM, selector)
            if height is None or height == previous_height:
                break  # element gone, or no new content loaded
            previous_height = height
            await page.wait_for_timeout(self._config.scroll_settle_ms)

    def health_snapshot(self) -> dict[str, str]:
        """A cheap, non-launching view of the browser's state for the health check.

        `idle` means no browser is currently held -- it has not been launched
        yet (the lazy default) or was cleanly stopped, and will start on demand;
        `running` means it is up and connected; `crashed` means a browser was
        launched but its process is gone. Never launches the browser -- so a
        health poll costs nothing and the test suite never spawns Chromium.

        `proxy` reports whether scrapes leave through the configured proxy, so an
        operator can confirm from `/health` that a deployment is not scraping from
        its own IP by accident.
        """
        if self._browser is None:
            # Nothing held: idle (lazy, starts on demand) -- unless the last browser
            # died or the last launch failed, which is not healthy.
            state = "crashed" if self._failed else "idle"
        elif self._browser.is_connected():
            state = "running"
        else:
            state = "crashed"
        return {
            "state": state,
            "headless": str(self._config.headless).lower(),
            "proxy": "on" if self._proxy is not None else "off",
        }

    async def stop(self) -> None:
        """Close the browser and the Playwright driver. Registered as a shutdown hook."""
        if self._browser is not None:
            try:
                await self._browser.close()
            except PlaywrightError:
                logger.warning("The browser did not close cleanly.", exc_info=True)
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
        logger.info("Headless browser stopped.")


class _PlaywrightPageController:
    """Backs the pagination engine's `PageController` with a live Playwright page.

    It is the only place pagination touches Playwright, and it delegates every
    wait to Module 3's deterministic `waiting`/`consent` primitives -- so the
    engine gets no arbitrary sleeps and no browser types leak into it.
    """

    def __init__(self, page: Page, config: ScrapingSection) -> None:
        self._page = page
        self._config = config

    async def dismiss_consent(self, selectors: Sequence[str]) -> None:
        if selectors:
            await consent.dismiss(
                self._page, selectors, timeout_ms=self._config.navigation_timeout_ms
            )

    async def wait_ready(self, selector: str | None) -> None:
        if selector is not None:
            await waiting.wait_for_selector(
                self._page, selector, timeout_ms=self._config.navigation_timeout_ms
            )

    async def stabilize(self, item_selector: str) -> None:
        await waiting.wait_for_stable_count(
            self._count_provider(item_selector),
            window_ms=self._config.stability_window_ms,
            poll_ms=self._config.stability_poll_ms,
            timeout_ms=self._config.stability_timeout_ms,
            min_count=0,
            description=item_selector,
        )

    def _count_provider(self, item_selector: str) -> Callable[[], Awaitable[int]]:
        async def provider() -> int:
            return await self._page.locator(item_selector).count()

        return provider

    async def observe(self, item_selector: str) -> pagination.StepObservation:
        html = await self._page.content()
        url = self._page.url
        locator = self._page.locator(item_selector)
        count = await locator.count()
        texts = await locator.all_inner_texts() if count else []
        return pagination.StepObservation(
            html=html, url=url, count=count, signature=_signature(url, count, texts)
        )

    async def is_present(self, selector: str) -> bool:
        return await self._page.locator(selector).count() > 0

    async def scroll(self, selector: str) -> bool:
        height = await self._page.evaluate(_SCROLL_TO_BOTTOM, selector)
        return height is not None

    async def click(self, selector: str) -> bool:
        locator = self._page.locator(selector)
        try:
            if await locator.count() == 0:
                return False
            await locator.first.click(timeout=self._config.navigation_timeout_ms)
        except PlaywrightError:
            return False
        return True


def _signature(url: str, count: int, texts: Sequence[str]) -> str:
    """A content fingerprint for progress detection: URL + item count + a sample
    of item text, hashed. Two identical pages hash alike; any change flips it."""
    head = "\x1f".join(texts[:_SIGNATURE_SAMPLE])
    raw = f"{url}\x1f{count}\x1f{head}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
