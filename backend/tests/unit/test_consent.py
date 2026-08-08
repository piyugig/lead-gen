"""Tests for consent-overlay dismissal.

Consent mechanics are provider-agnostic: given a list of selectors, press Escape
then click the first present, clickable one. A lightweight fake page (just the
handful of Playwright calls the module uses) lets these assert the ordering,
short-circuit, and forgiveness of a missing or unclickable control, with no
browser.
"""

from __future__ import annotations

import pytest
from playwright.async_api import Error as PlaywrightError

from app.infrastructure.browser.consent import dismiss

pytestmark = pytest.mark.unit


class FakeKeyboard:
    def __init__(self) -> None:
        self.presses: list[str] = []

    async def press(self, key: str) -> None:
        self.presses.append(key)


class FakeFirst:
    def __init__(self, on_click: object) -> None:
        self._on_click = on_click

    async def click(self, *, timeout: int) -> None:  # noqa: ASYNC109 - mirrors Playwright's API
        if isinstance(self._on_click, Exception):
            raise self._on_click
        assert callable(self._on_click)
        self._on_click(timeout)


class FakeLocator:
    def __init__(self, count: int, *, click_error: Exception | None = None) -> None:
        self._count = count
        self.clicks: list[int] = []
        error_or_recorder: object = click_error if click_error is not None else self.clicks.append
        self.first = FakeFirst(error_or_recorder)

    async def count(self) -> int:
        return self._count


class FakePage:
    def __init__(self, locators: dict[str, FakeLocator]) -> None:
        self.keyboard = FakeKeyboard()
        self._locators = locators
        self.requested: list[str] = []

    def locator(self, selector: str) -> FakeLocator:
        self.requested.append(selector)
        return self._locators[selector]


class TestDismiss:
    async def test_presses_escape_and_returns_false_when_no_selectors(self) -> None:
        page = FakePage({})
        assert await dismiss(page, [], timeout_ms=500) is False  # type: ignore[arg-type]
        assert page.keyboard.presses == ["Escape"]

    async def test_clicks_the_first_present_control_and_stops(self) -> None:
        first = FakeLocator(count=1)
        second = FakeLocator(count=1)
        page = FakePage({"#accept": first, "#reject": second})

        assert await dismiss(page, ["#accept", "#reject"], timeout_ms=500) is True  # type: ignore[arg-type]
        assert first.clicks == [500]
        assert second.clicks == []
        assert page.requested == ["#accept"]  # short-circuits after the first click

    async def test_skips_an_absent_control_and_clicks_the_next(self) -> None:
        absent = FakeLocator(count=0)
        present = FakeLocator(count=1)
        page = FakePage({"#absent": absent, "#present": present})

        assert await dismiss(page, ["#absent", "#present"], timeout_ms=250) is True  # type: ignore[arg-type]
        assert present.clicks == [250]
        assert page.requested == ["#absent", "#present"]

    async def test_skips_an_unclickable_control_and_tries_the_next(self) -> None:
        stubborn = FakeLocator(count=1, click_error=PlaywrightError("not clickable"))
        present = FakeLocator(count=1)
        page = FakePage({"#stubborn": stubborn, "#present": present})

        assert await dismiss(page, ["#stubborn", "#present"], timeout_ms=500) is True  # type: ignore[arg-type]
        assert present.clicks == [500]

    async def test_returns_false_when_no_control_is_present(self) -> None:
        page = FakePage({"#a": FakeLocator(count=0), "#b": FakeLocator(count=0)})
        assert await dismiss(page, ["#a", "#b"], timeout_ms=500) is False  # type: ignore[arg-type]
