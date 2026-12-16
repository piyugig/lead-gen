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
