"""I5: the Playwright driver dying mid-page becomes a retryable `BrowserError`.

After the driver process dies, Playwright rejects every pending call with a plain
`Exception`, not its own error type. That must not escape as an unknown error
(INTERNAL_ERROR, later providers skipped), and /health must stop saying the
browser is running.
"""

from __future__ import annotations

import pytest
from playwright._impl._errors import TargetClosedError

from app.core.config import Settings
from app.core.exceptions import BrowserError, ParseError
from app.infrastructure.browser import PlaywrightBrowser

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
    browser, _ = _browser_with(settings, TargetClosedError())

    with pytest.raises(BrowserError) as caught:
        await browser.fetch("https://maps.example/")

    assert caught.value.retryable is True
    assert browser._browser is None
    assert browser.health_snapshot()["state"] == "crashed"
