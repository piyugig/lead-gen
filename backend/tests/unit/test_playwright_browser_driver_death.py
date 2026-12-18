"""I5: the Playwright driver dying mid-page becomes a retryable `BrowserError`.

After the driver process dies, Playwright rejects every pending call with a plain
`Exception`, not its own error type. That must not escape as an unknown error
(INTERNAL_ERROR, later providers skipped), and /health must stop saying the
browser is running.
"""

from __future__ import annotations

import asyncio

import pytest
from playwright._impl._errors import TargetClosedError

from app.core.config import Settings
from app.core.exceptions import BrowserError, ParseError
from app.infrastructure.browser import PlaywrightBrowser, playwright_browser

pytestmark = pytest.mark.unit

_DRIVER_GONE = "Connection closed while reading from the driver"


class _Page:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def set_default_timeout(self, _ms: float) -> None:
        return None

    def set_default_navigation_timeout(self, _ms: float) -> None:
        return None

    async def route(self, *_args: object, **_kwargs: object) -> None:
        return None

    async def goto(self, _url: str, **_kwargs: object) -> None:
        raise self._error


class _Context:
    def __init__(self, page: _Page) -> None:
        self._page = page
        self.close_attempted = False

    async def add_init_script(self, _script: str) -> None:
        return None

    async def new_page(self) -> _Page:
        return self._page

    async def close(self) -> None:
        self.close_attempted = True
        raise Exception(_DRIVER_GONE)  # closing on a dead driver fails the same way


class _Browser:
    def __init__(self, context: _Context) -> None:
        self._context = context
        self.closed = False

    def is_connected(self) -> bool:
        return True  # still claims to be connected after the driver died

    async def new_context(self, **_kwargs: object) -> _Context:
        return self._context

    async def close(self) -> None:
        self.closed = True


class _Driver:
    async def stop(self) -> None:
        return None


def _browser_with(settings: Settings, error: BaseException) -> tuple[PlaywrightBrowser, _Context]:
    browser = PlaywrightBrowser(settings)
    context = _Context(_Page(error))
    browser._browser = _Browser(context)  # type: ignore[assignment]
    browser._playwright = _Driver()  # type: ignore[assignment]
    return browser, context


async def test_a_driver_dying_mid_page_is_a_retryable_browser_error(settings: Settings) -> None:
    browser, context = _browser_with(settings, Exception(_DRIVER_GONE))
    assert browser.health_snapshot()["state"] == "running"

    with pytest.raises(BrowserError) as caught:
        await browser.fetch("https://maps.example/")

    assert caught.value.retryable is True
    assert context.close_attempted is True  # its failure did not mask the error
    assert browser._browser is None  # the next fetch relaunches
    assert browser.health_snapshot()["state"] == "crashed"


async def test_an_application_error_inside_the_page_does_not_kill_the_browser(
    settings: Settings,
) -> None:
    browser, _ = _browser_with(settings, ParseError("bad page"))

    with pytest.raises(ParseError):
        await browser.fetch("https://maps.example/")

    assert browser._browser is not None
    assert browser.health_snapshot()["state"] == "running"


class _BrowserThatDropsMidPage(_Browser):
    """Connected when the page opens, disconnected once navigation fails."""

    def __init__(self, context: _Context) -> None:
        super().__init__(context)
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected


class _PageThatDisconnects(_Page):
    def __init__(self, error: BaseException, owner: _BrowserThatDropsMidPage) -> None:
        super().__init__(error)
        self._owner = owner

    async def goto(self, _url: str, **_kwargs: object) -> None:
        self._owner.connected = False
        raise self._error


async def test_a_bug_in_the_page_code_keeps_chromium_and_is_not_retryable(
    settings: Settings,
) -> None:
    # Round 2 #6: a caller's own error (here a UnicodeEncodeError, as `_signature`
    # can raise) used to be read as a dead driver and kill Chromium.
    error = UnicodeEncodeError("ascii", "\u00e9", 0, 1, "ordinal not in range")
    browser, _ = _browser_with(settings, error)

    with pytest.raises(ParseError) as caught:
        await browser.fetch("https://maps.example/")

    assert caught.value.retryable is False
    assert caught.value.__cause__ is error
    assert browser._browser is not None
    assert browser.health_snapshot()["state"] == "running"


async def test_any_error_from_a_disconnected_browser_marks_it_dead(settings: Settings) -> None:
    # A subclass error normally means our own code, but a browser that reports
    # itself disconnected is dead whatever was raised.
    browser = PlaywrightBrowser(settings)
    context = _Context(_Page(KeyError("unused")))
    fake = _BrowserThatDropsMidPage(context)
    context._page = _PageThatDisconnects(KeyError("gone"), fake)
    browser._browser = fake  # type: ignore[assignment]
    browser._playwright = _Driver()  # type: ignore[assignment]

    with pytest.raises(BrowserError):
        await browser.fetch("https://maps.example/")

    assert browser._browser is None
    assert browser.health_snapshot()["state"] == "crashed"


async def test_a_target_closed_error_while_still_connected_marks_the_browser_dead(
    settings: Settings,
) -> None:
    # Round 3 R2: newer Playwright raises TargetClosedError (a Playwright Error)
    # for a dead driver while `is_connected()` stays True. It used to be read as
    # an ordinary navigation failure, so the dead engine was kept for good.
    # Round 4: the browser is now probed first; a dead driver fails the probe.
    browser = PlaywrightBrowser(settings)
    fake = _ProbedBrowser(_Context(_Page(TargetClosedError())), probe_works=False)
    browser._browser = fake  # type: ignore[assignment]
    browser._playwright = _Driver()  # type: ignore[assignment]

    with pytest.raises(BrowserError) as caught:
        await browser.fetch("https://maps.example/")

    assert caught.value.retryable is True
    assert fake.probes == 1
    assert fake.closed is True
    assert browser._browser is None
    assert browser.health_snapshot()["state"] == "crashed"


class _HealthyContext:
    async def close(self) -> None:
        return None


class _ProbedBrowser(_Browser):
    """Serves the scrape's context; the bare `new_context()` probe works or fails."""

    def __init__(self, context: _Context, *, probe_works: bool) -> None:
        super().__init__(context)
        self._probe_works = probe_works
        self.probes = 0

    async def new_context(self, **kwargs: object) -> _Context:
        if kwargs:  # the scrape's own context is opened with options
            return self._context
        self.probes += 1
        if not self._probe_works:
            raise Exception(_DRIVER_GONE)
        return _HealthyContext()  # type: ignore[return-value]


async def test_a_crashed_tab_keeps_the_browser(settings: Settings) -> None:
    # Round 4 F1: one tab crashing raised TargetClosedError("Page crashed") and
    # shut the whole Chromium down, cutting other scrapes' pages short (a Maps
    # list page dropped from 9/9 to 3/9). Chromium itself is fine: keep it.
    browser = PlaywrightBrowser(settings)
    fake = _ProbedBrowser(_Context(_Page(TargetClosedError("Page crashed"))), probe_works=True)
    browser._browser = fake  # type: ignore[assignment]
    browser._playwright = _Driver()  # type: ignore[assignment]

    with pytest.raises(BrowserError) as caught:
        await browser.fetch("https://maps.example/")

    assert "restarted" not in caught.value.message
    assert fake.probes == 1
    assert fake.closed is False
    assert browser._browser is fake
    assert browser.health_snapshot()["state"] == "running"


class _PageOfAReplacedBrowser(_Page):
    """While this page loads, its browser dies and another scrape relaunches one."""

    def __init__(
        self,
        error: BaseException,
        *,
        owner: _BrowserThatDropsMidPage,
        engine: PlaywrightBrowser,
        successor: _Browser,
    ) -> None:
        super().__init__(error)
        self._owner = owner
        self._engine = engine
        self._successor = successor

    async def goto(self, _url: str, **_kwargs: object) -> None:
        self._owner.connected = False
        self._engine._browser = self._successor  # type: ignore[assignment]
        raise self._error


@pytest.mark.parametrize(
    "error",
    [TargetClosedError(), Exception(_DRIVER_GONE)],
    ids=["target-closed", "driver-gone"],
)
async def test_a_leftover_page_never_discards_the_current_browser(
    settings: Settings, error: BaseException
) -> None:
    # Round 4 F2: `_mark_dead()` closed whatever `self._browser` held by then, so a
    # page left over from an old browser killed the freshly relaunched healthy one.
    browser = PlaywrightBrowser(settings)
    old = _BrowserThatDropsMidPage(_Context(_Page(error)))
    new = _Browser(_Context(_Page(error)))
    old._context._page = _PageOfAReplacedBrowser(error, owner=old, engine=browser, successor=new)
    browser._browser = old  # type: ignore[assignment]
    browser._playwright = _Driver()  # type: ignore[assignment]

    with pytest.raises(BrowserError):
        await browser.fetch("https://maps.example/")

    assert new.closed is False
    assert browser._browser is new
    assert browser.health_snapshot()["state"] == "running"


class _HungBrowser(_Browser):
    """A browser whose driver has hung: closing it never returns."""

    async def close(self) -> None:
        self.closed = True
        await asyncio.Event().wait()


class _HungDriver(_Driver):
    async def stop(self) -> None:
        await asyncio.Event().wait()


async def test_a_hung_driver_never_holds_the_launch_lock(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round 4 review: `_retire` holds the launch lock while it closes the dead
    # browser. On a hung driver an unbounded close kept that lock forever, so every
    # other scrape blocked in `_ensure_browser` until the process restarted.
    monkeypatch.setattr(playwright_browser, "_DISCARD_TIMEOUT_S", 0.05)
    browser = PlaywrightBrowser(settings)
    hung = _HungBrowser(_Context(_Page(Exception(_DRIVER_GONE))))
    browser._browser = hung  # type: ignore[assignment]
    browser._playwright = _HungDriver()  # type: ignore[assignment]

    with pytest.raises(BrowserError):
        await asyncio.wait_for(browser.fetch("https://maps.example/"), timeout=5)

    assert hung.closed is True  # the close was attempted
    assert browser._launch_lock.locked() is False
    assert browser._browser is None
    assert browser.health_snapshot()["state"] == "crashed"
