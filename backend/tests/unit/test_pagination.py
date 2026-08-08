"""Tests for the pagination engine.

The engine is driven through a fake `PageController` -- a scripted sequence of
observations plus per-call advance results -- so every stop condition, the cycle
detector, strategy dispatch, and the load-more scroll fallback are asserted with
no browser. The observability contract (a structured line per step and per stop)
is checked too. These are the guarantees the requirements name: provider-
agnostic, never infinite, signature-based repeat detection, and observable.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence

import pytest

from app.domain.navigation import NavigationPlan, PageSnapshot, PaginationStrategy
from app.infrastructure.browser import pagination
from app.infrastructure.browser.pagination import (
    PaginationLimits,
    StepObservation,
    paginate,
)

pytestmark = pytest.mark.unit


def _obs(signature: str, *, count: int = 3) -> StepObservation:
    return StepObservation(
        html=f"<html>{signature}</html>", url="https://x/search", count=count, signature=signature
    )


class FakeController:
    """A scripted controller: observations by step, results by advance call."""

    def __init__(
        self,
        observations: Sequence[StepObservation],
        *,
        scroll_results: Sequence[bool] | None = None,
        click_results: Sequence[bool] | None = None,
        sentinel_steps: frozenset[int] = frozenset(),
    ) -> None:
        self._obs = list(observations)
        self._i = 0
        self._scroll_results = list(scroll_results) if scroll_results is not None else []
        self._click_results = list(click_results) if click_results is not None else []
        self._scroll_ptr = 0
        self._click_ptr = 0
        self._sentinel_steps = sentinel_steps
        # Observations for the test to assert against.
        self.consent_selectors: list[str] | None = None
        self.ready_selector: str | None | object = "<<unset>>"
        self.stabilized = 0
        self.scrolls: list[str] = []
        self.clicks: list[str] = []

    async def dismiss_consent(self, selectors: Sequence[str]) -> None:
        self.consent_selectors = list(selectors)

    async def wait_ready(self, selector: str | None) -> None:
        self.ready_selector = selector

    async def stabilize(self, item_selector: str) -> None:
        self.stabilized += 1

    async def observe(self, item_selector: str) -> StepObservation:
        return self._obs[min(self._i, len(self._obs) - 1)]

    async def is_present(self, selector: str) -> bool:
        return self._i in self._sentinel_steps

    async def scroll(self, selector: str) -> bool:
        self.scrolls.append(selector)
        result = (
            self._scroll_results[self._scroll_ptr]
            if self._scroll_ptr < len(self._scroll_results)
            else True
        )
        self._scroll_ptr += 1
        if result:
            self._i += 1
        return result

    async def click(self, selector: str) -> bool:
        self.clicks.append(selector)
        result = (
            self._click_results[self._click_ptr]
            if self._click_ptr < len(self._click_results)
            else False
        )
        self._click_ptr += 1
        if result:
            self._i += 1
        return result


class _CapturingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _limits(
    *, max_steps: int = 100, max_no_progress: int = 2, max_time_s: float = 1000.0
) -> PaginationLimits:
    return PaginationLimits(
        max_steps=max_steps, max_no_progress_steps=max_no_progress, max_time_s=max_time_s
    )


def _scroll_plan() -> NavigationPlan:
    return NavigationPlan(
        strategy=PaginationStrategy.SCROLL_FEED,
        item_selector="div.card",
        scroll_selector="div.feed",
        wait_for_selector="div.feed",
        consent_selectors=("#accept",),
    )


def _next_plan() -> NavigationPlan:
    return NavigationPlan(
        strategy=PaginationStrategy.CLICK_NEXT,
        item_selector="li.result",
        next_selector="a.next",
        end_sentinel_selector="div.end",
    )


async def _drain(stream: AsyncIterator[PageSnapshot]) -> list[PageSnapshot]:
    return [snapshot async for snapshot in stream]


class TestSetup:
    async def test_consent_is_dismissed_and_readiness_awaited_first(self) -> None:
        controller = FakeController([_obs("s0")], click_results=[False])
        await _drain(paginate(controller, _next_plan(), limits=_limits()))
        assert controller.ready_selector is None  # _next_plan has no wait_for_selector

        controller2 = FakeController([_obs("s0")], scroll_results=[True, True, True])
        await _drain(paginate(controller2, _scroll_plan(), limits=_limits(max_no_progress=2)))
        assert controller2.consent_selectors == ["#accept"]
        assert controller2.ready_selector == "div.feed"

    async def test_always_yields_at_least_one_snapshot(self) -> None:
        # An immediately-terminal run (next button already gone) still yields the
        # initial page, so an empty result set is a snapshot, not nothing.
        controller = FakeController([_obs("s0", count=0)], click_results=[False])
        snapshots = await _drain(paginate(controller, _next_plan(), limits=_limits()))
        assert len(snapshots) == 1
        assert snapshots[0].step == 0


class TestScrollFeed:
    async def test_stops_when_content_stops_changing(self) -> None:
        # s0, s1, then the same signature -> the feed has stopped growing.
        controller = FakeController([_obs("s0"), _obs("s1"), _obs("s1")])
        snapshots = await _drain(
            paginate(controller, _scroll_plan(), limits=_limits(max_no_progress=2))
        )
        assert len(snapshots) == 4
        # Advanced after every step except the last (which stopped): 3 scrolls.
        assert controller.scrolls == ["div.feed"] * 3
        assert controller.clicks == []  # never clicked -- this is a scroll strategy


class TestClickNext:
    async def test_stops_when_the_next_button_is_gone(self) -> None:
        controller = FakeController(
            [_obs("s0"), _obs("s1"), _obs("s2")], click_results=[True, True, False]
        )
        snapshots = await _drain(paginate(controller, _next_plan(), limits=_limits()))
        assert len(snapshots) == 3
        assert controller.clicks == ["a.next"] * 3
        assert controller.scrolls == []

    async def test_stops_on_a_repeated_page_signature_cycle(self) -> None:
        # s0 -> s1 -> s0 again: a next-button that wrapped around. Must not loop.
        controller = FakeController(
            [_obs("s0"), _obs("s1"), _obs("s0")], click_results=[True, True, True]
        )
        snapshots = await _drain(
            paginate(controller, _next_plan(), limits=_limits(max_no_progress=9))
        )
        assert len(snapshots) == 3

    async def test_stops_when_the_end_sentinel_appears(self) -> None:
        controller = FakeController(
            [_obs("s0"), _obs("s1")], click_results=[True, True], sentinel_steps=frozenset({1})
        )
        snapshots = await _drain(
            paginate(controller, _next_plan(), limits=_limits(max_no_progress=9))
        )
        assert len(snapshots) == 2


class TestHardCaps:
    async def test_stops_at_the_step_cap(self) -> None:
        controller = FakeController([_obs(f"s{i}") for i in range(10)])
        snapshots = await _drain(paginate(controller, _scroll_plan(), limits=_limits(max_steps=2)))
        assert len(snapshots) == 2

    async def test_stops_at_the_time_cap(self) -> None:
        controller = FakeController([_obs(f"s{i}") for i in range(10)])
        ticks = iter([0.0, 1.0, 10.0])  # start, step0 (1s), step1 (10s >= 5s cap)
        snapshots = await _drain(
            paginate(
                controller,
                _scroll_plan(),
                limits=_limits(max_time_s=5.0),
                now=lambda: next(ticks),
            )
        )
        assert len(snapshots) == 2


class TestLoadMoreFallback:
    async def test_falls_back_to_scrolling_when_the_button_vanishes(self) -> None:
        plan = NavigationPlan(
            strategy=PaginationStrategy.CLICK_LOAD_MORE,
            item_selector="li.result",
            load_more_selector="button.more",
            scroll_selector="div.feed",  # enables the hybrid fallback
        )
        # The button is gone from the start (click always False); scrolling keeps
        # the feed growing (s0, s1), then it settles (s1, s1).
        controller = FakeController(
            [_obs("s0"), _obs("s1"), _obs("s1")],
            click_results=[False, False, False, False],
            scroll_results=[True, True, True, True],
        )
        snapshots = await _drain(paginate(controller, plan, limits=_limits(max_no_progress=2)))
        assert controller.clicks  # the button was tried each step
        assert controller.scrolls  # and the scroll fallback carried it forward
        assert len(snapshots) >= 2


class TestObservability:
    async def test_every_step_and_the_stop_are_logged_with_structured_fields(self) -> None:
        handler = _CapturingHandler()
        pagination.logger.addHandler(handler)
        original_level = pagination.logger.level
        pagination.logger.setLevel(logging.DEBUG)
        try:
            controller = FakeController(
                [_obs("s0"), _obs("s1"), _obs("s2")], click_results=[True, True, False]
            )
            await _drain(paginate(controller, _next_plan(), limits=_limits()))
        finally:
            pagination.logger.removeHandler(handler)
            pagination.logger.setLevel(original_level)

        steps = [r for r in handler.records if r.getMessage() == "Pagination step."]
        stops = [r for r in handler.records if r.getMessage() == "Pagination stopped."]
        advances = [r for r in handler.records if r.getMessage() == "Pagination advanced."]

        assert len(steps) == 3
        assert all(hasattr(r, "strategy") and hasattr(r, "step") for r in steps)
        assert all(hasattr(r, "signature_changed") and hasattr(r, "elapsed_ms") for r in steps)
        assert len(advances) == 3
        assert len(stops) == 1
        assert stops[0].__dict__["reason"] == "no_more_pages"
        assert stops[0].__dict__["strategy"] == "click_next"


class TestLimitsValidation:
    @pytest.mark.parametrize(
        "factory",
        [
            lambda: PaginationLimits(max_steps=0, max_no_progress_steps=2, max_time_s=1.0),
            lambda: PaginationLimits(max_steps=1, max_no_progress_steps=0, max_time_s=1.0),
            lambda: PaginationLimits(max_steps=1, max_no_progress_steps=1, max_time_s=0.0),
        ],
    )
    def test_invalid_limits_are_rejected(self, factory: object) -> None:
        with pytest.raises(ValueError):
            factory()  # type: ignore[operator]
