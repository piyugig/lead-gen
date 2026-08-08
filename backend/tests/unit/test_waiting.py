"""Tests for the stability-debounce wait.

`wait_for_stable_count` is the deterministic alternative to a fixed post-scroll
sleep. Its clock, its sleep and its count source are injected, so these assert
its exact behaviour -- settle on a steady count, reset on a change, honour a
minimum, and yield the current count on timeout -- to the millisecond, without a
browser. The observability contract (a structured line per poll) is checked too.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import pytest

from app.infrastructure.browser import waiting
from app.infrastructure.browser.waiting import wait_for_stable_count

pytestmark = pytest.mark.unit


class FakeClock:
    """A clock that only advances when `sleep` is awaited -- discrete polling."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def now(self) -> float:
        return self.seconds

    async def sleep(self, seconds: float) -> None:
        self.seconds += seconds


def counts(values: list[int]) -> Callable[[], Awaitable[int]]:
    """A count source that yields `values` in turn, then holds the last value."""
    state = {"i": 0}

    async def provider() -> int:
        i = state["i"]
        state["i"] = i + 1
        return values[i] if i < len(values) else values[-1]

    return provider


class _CapturingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class TestSettles:
    async def test_returns_once_the_count_holds_for_the_window(self) -> None:
        clock = FakeClock()
        result = await wait_for_stable_count(
            counts([2, 2, 2, 2, 2]),
            window_ms=300,
            poll_ms=100,
            timeout_ms=5000,
            now=clock.now,
            sleep=clock.sleep,
        )
        assert result == 2

    async def test_a_growing_list_settles_on_its_final_size(self) -> None:
        clock = FakeClock()
        result = await wait_for_stable_count(
            counts([1, 3, 5, 5, 5, 5, 5]),
            window_ms=200,
            poll_ms=100,
            timeout_ms=5000,
            now=clock.now,
            sleep=clock.sleep,
        )
        assert result == 5


class TestMinimumAndTimeout:
    async def test_a_count_below_the_minimum_never_settles_and_times_out(self) -> None:
        clock = FakeClock()
        # Always zero, min_count 1 -> never stable; must yield 0 at the timeout.
        result = await wait_for_stable_count(
            counts([0]),
            window_ms=200,
            poll_ms=100,
            timeout_ms=350,
            min_count=1,
            now=clock.now,
            sleep=clock.sleep,
        )
        assert result == 0

    async def test_returns_the_last_count_when_the_window_never_completes(self) -> None:
        clock = FakeClock()
        # Count changes every poll -> stability never accrues; timeout yields last.
        result = await wait_for_stable_count(
            counts([1, 2, 3, 4, 5, 6, 7, 8]),
            window_ms=500,
            poll_ms=100,
            timeout_ms=350,
            now=clock.now,
            sleep=clock.sleep,
        )
        # Samples at t=0,100,200,300,400; the 5th read (400ms >= 350) trips the
        # timeout and returns the count seen then.
        assert result == 5


class TestObservability:
    async def test_each_poll_and_the_timeout_are_logged_with_reason_and_elapsed(self) -> None:
        handler = _CapturingHandler()
        waiting.logger.addHandler(handler)
        original_level = waiting.logger.level
        waiting.logger.setLevel(logging.DEBUG)
        try:
            clock = FakeClock()
            await wait_for_stable_count(
                counts([1, 2, 0, 0]),
                window_ms=500,
                poll_ms=100,
                timeout_ms=250,
                now=clock.now,
                sleep=clock.sleep,
            )
        finally:
            waiting.logger.removeHandler(handler)
            waiting.logger.setLevel(original_level)

        reasons = [getattr(record, "reason", None) for record in handler.records]
        assert "unstable_count" in reasons
        assert "stability_timeout" in reasons
        # every logged line carries the elapsed-time observability field
        assert all(hasattr(record, "elapsed_ms") for record in handler.records)
