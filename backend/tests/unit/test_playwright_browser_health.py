"""The browser's health snapshot after a failed launch (no Chromium is started)."""

from __future__ import annotations

import pytest
from playwright.async_api import Error as PlaywrightError

from app.core.config import Settings
from app.core.exceptions import BrowserError
from app.infrastructure.browser import PlaywrightBrowser
from app.infrastructure.browser import playwright_browser as module

pytestmark = pytest.mark.unit


class _FailingDriver:
    async def start(self) -> object:
        raise PlaywrightError("Executable doesn't exist")


async def test_a_failed_launch_reports_crashed_not_idle(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "async_playwright", _FailingDriver)
    browser = PlaywrightBrowser(settings)
    assert browser.health_snapshot()["state"] == "idle"  # never launched yet

    with pytest.raises(BrowserError):
        await browser._ensure_browser()

    # The broken engine is dropped so the next fetch retries cleanly, but the
    # health check must still say it is not usable.
    assert browser.health_snapshot()["state"] == "crashed"


class _ConnectedBrowser:
    """A browser object that still says it is connected after its driver died."""

    def __init__(self) -> None:
        self.closed = False

    def is_connected(self) -> bool:
        return True

    async def new_context(self, **_kwargs: object) -> object:
        # What a dead driver pipe raises: not a Playwright error type.
        raise ConnectionResetError("Connection closed while reading from the driver")

    async def close(self) -> None:
        self.closed = True


class _Driver:
    def __init__(self) -> None:
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


async def test_a_dead_driver_is_dropped_and_reported(settings: Settings) -> None:
    browser = PlaywrightBrowser(settings)
    dead, driver = _ConnectedBrowser(), _Driver()
    browser._browser = dead  # type: ignore[assignment]
    browser._playwright = driver  # type: ignore[assignment]
    assert browser.health_snapshot()["state"] == "running"  # what it claimed before

    with pytest.raises(BrowserError) as caught:
        await browser.fetch("https://maps.example/")

    assert caught.value.retryable is True
    assert browser._browser is None  # the next fetch relaunches
    assert dead.closed is True
    assert driver.stopped is True
    assert browser.health_snapshot()["state"] == "crashed"


class _BrokenDriver:
    async def start(self) -> object:
        raise ConnectionResetError("driver exited")


async def test_a_launch_failing_with_a_non_playwright_error_is_a_browser_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "async_playwright", _BrokenDriver)
    browser = PlaywrightBrowser(settings)
    with pytest.raises(BrowserError):
        await browser._ensure_browser()
    assert browser.health_snapshot()["state"] == "crashed"
