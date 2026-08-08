"""Tests for the `NavigationPlan` / `PaginationStrategy` contract.

The plan is the pure-data instruction the engine executes, so these pin its
self-validation: it must carry the driving selector its strategy needs, a
non-blank item selector, and no blank consent selectors.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.domain.navigation import NavigationPlan, PaginationStrategy

pytestmark = pytest.mark.unit


class TestStrategyEnum:
    def test_values(self) -> None:
        assert PaginationStrategy.SCROLL_FEED.value == "scroll_feed"
        assert PaginationStrategy.CLICK_NEXT.value == "click_next"
        assert PaginationStrategy.CLICK_LOAD_MORE.value == "click_load_more"


class TestValidPlans:
    def test_scroll_feed_needs_a_scroll_selector(self) -> None:
        plan = NavigationPlan(
            strategy=PaginationStrategy.SCROLL_FEED,
            item_selector="div.card",
            scroll_selector="div.feed",
        )
        assert plan.scroll_selector == "div.feed"
        assert plan.block_resources is None
        assert plan.consent_selectors == ()

    def test_click_next_needs_a_next_selector(self) -> None:
        plan = NavigationPlan(
            strategy=PaginationStrategy.CLICK_NEXT,
            item_selector="li.result",
            next_selector="a.next",
        )
        assert plan.next_selector == "a.next"

    def test_click_load_more_needs_a_load_more_selector(self) -> None:
        plan = NavigationPlan(
            strategy=PaginationStrategy.CLICK_LOAD_MORE,
            item_selector="li.result",
            load_more_selector="button.more",
        )
        assert plan.load_more_selector == "button.more"

    def test_optional_fields_are_carried(self) -> None:
        plan = NavigationPlan(
            strategy=PaginationStrategy.SCROLL_FEED,
            item_selector="div.card",
            scroll_selector="div.feed",
            wait_for_selector="div.feed",
            end_sentinel_selector="div.end",
            consent_selectors=("#accept", "#reject"),
            block_resources=False,
        )
        assert plan.wait_for_selector == "div.feed"
        assert plan.end_sentinel_selector == "div.end"
        assert plan.consent_selectors == ("#accept", "#reject")
        assert plan.block_resources is False


class TestValidation:
    def test_a_blank_item_selector_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="item_selector must not be blank"):
            NavigationPlan(
                strategy=PaginationStrategy.SCROLL_FEED,
                item_selector="  ",
                scroll_selector="div.feed",
            )

    @pytest.mark.parametrize(
        ("strategy", "missing"),
        [
            (PaginationStrategy.SCROLL_FEED, "scroll_selector"),
            (PaginationStrategy.CLICK_NEXT, "next_selector"),
            (PaginationStrategy.CLICK_LOAD_MORE, "load_more_selector"),
        ],
    )
    def test_a_strategy_without_its_driving_selector_is_rejected(
        self, strategy: PaginationStrategy, missing: str
    ) -> None:
        with pytest.raises(ValueError, match=missing):
            NavigationPlan(strategy=strategy, item_selector="div.card")

    def test_a_blank_consent_selector_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="consent_selectors must not contain a blank"):
            NavigationPlan(
                strategy=PaginationStrategy.SCROLL_FEED,
                item_selector="div.card",
                scroll_selector="div.feed",
                consent_selectors=("#accept", "   "),
            )


class TestValueSemantics:
    def test_is_frozen(self) -> None:
        plan = NavigationPlan(
            strategy=PaginationStrategy.CLICK_NEXT,
            item_selector="li.result",
            next_selector="a.next",
        )
        with pytest.raises(dataclasses.FrozenInstanceError):
            plan.item_selector = "changed"  # type: ignore[misc]
