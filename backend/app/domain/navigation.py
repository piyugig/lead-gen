"""The provider ↔ browser-engine data contract (Step 3b-ii).

Two plain-data value objects define the whole seam between a provider and the
shared browser engine, and together they keep both sides free of Playwright:

* `NavigationPlan` (+ `PaginationStrategy`) flows **in** -- a provider's
  declarative description of how the engine should drive a page: which strategy
  to page with, and the handful of structural selectors the engine treats as
  opaque strings (the feed to scroll, the button to click, the item to count,
  the end sentinel, the consent controls).
* `PageSnapshot` flows **out** -- one rendered view of the page after a
  pagination step, which the `ResultCollector` parses.

They live in the domain because they are port DTOs -- they cross `BrowserPort` --
and they are standard library only, with no browser type leaking through. That
is the same rule every value object in this layer obeys. Crucially, the plan
carries *selectors and a strategy*, never a provider identity: the engine
dispatches on the strategy, so it stays provider-agnostic.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    """One rendered snapshot of a target page, flowing engine -> collector.

    Attributes:
        html: The page's rendered HTML at the moment of capture. This is the
            only thing a parser needs; everything else here is context for
            logging and audit.
        url: The page URL the snapshot was taken from. Kept for the log trail
            and for the engine's own content-signature progress detection.
        step: Which pagination step produced this snapshot, counting from zero
            (the initial load). A monotonically increasing marker, useful for
            correlating a snapshot with the scroll/click that created it.
    """

    html: str
    url: str
    step: int = 0

    def __post_init__(self) -> None:
        if not self.url.strip():
            raise ValueError("PageSnapshot.url must not be blank.")
        if self.step < 0:
            raise ValueError(f"PageSnapshot.step must be >= 0, got {self.step}.")


class PaginationStrategy(StrEnum):
    """How the engine advances from one page of results to the next.

    Three strategies cover the directory/listing web. The engine implements each
    once and picks between them by this value -- never by which provider asked --
    so a new source reuses them by choosing one, not by adding browser code.

    * `SCROLL_FEED`     -- scroll a container to load more (an infinite feed,
                           e.g. Google Maps). Bounded by the stop guardrails; it
                           is never assumed to scroll forever.
    * `CLICK_NEXT`      -- follow a numbered / next-page button (classic paging,
                           e.g. Yellow Pages), naturally finite.
    * `CLICK_LOAD_MORE` -- click a "load more" button, falling back to scrolling
                           if the button disappears while content keeps growing.
    """

    SCROLL_FEED = "scroll_feed"
    CLICK_NEXT = "click_next"
    CLICK_LOAD_MORE = "click_load_more"


@dataclass(frozen=True, slots=True)
class NavigationPlan:
    """A provider's declarative plan for driving one search through the engine.

    Pure data: a strategy plus the structural selectors the engine needs, which
    it treats as opaque strings. The *meaning* of any selector, the URL, and the
    parsing all stay in the provider -- this is only the "how to navigate" the
    engine executes, so the engine never learns which site it is on.

    Attributes:
        strategy: Which pagination strategy to drive.
        item_selector: The repeating result element. The engine counts these to
            know when a page has settled and to fingerprint page content; it does
            not interpret them.
        wait_for_selector: The element whose appearance means the page is ready
            to read (usually the results container). ``None`` skips the wait.
        scroll_selector: The container to scroll for `SCROLL_FEED` (and the
            `CLICK_LOAD_MORE` scroll fallback).
        next_selector: The next-page control for `CLICK_NEXT`.
        load_more_selector: The "load more" control for `CLICK_LOAD_MORE`.
        end_sentinel_selector: An element that means "end of results reached"
            (e.g. a "you've seen it all" marker). Presence stops pagination.
        consent_selectors: Consent/cookie accept-or-reject controls to dismiss
            once, most-preferred first. Empty means the site has no consent step.
        block_resources: Per-plan override of resource blocking. ``None`` uses
            the global config default; set ``False`` for a provider whose layout
            depends on blocked assets.
    """

    strategy: PaginationStrategy
    item_selector: str
    wait_for_selector: str | None = None
    scroll_selector: str | None = None
    next_selector: str | None = None
    load_more_selector: str | None = None
    end_sentinel_selector: str | None = None
    consent_selectors: tuple[str, ...] = ()
    block_resources: bool | None = None

    def __post_init__(self) -> None:
        if not self.item_selector.strip():
            raise ValueError("NavigationPlan.item_selector must not be blank.")
        if any(not selector.strip() for selector in self.consent_selectors):
            raise ValueError("NavigationPlan.consent_selectors must not contain a blank selector.")
        self._require_strategy_selector()

    def _require_strategy_selector(self) -> None:
        """Each strategy needs its own driving selector; reject a plan without it."""
        required: dict[PaginationStrategy, tuple[str, str | None]] = {
            PaginationStrategy.SCROLL_FEED: ("scroll_selector", self.scroll_selector),
            PaginationStrategy.CLICK_NEXT: ("next_selector", self.next_selector),
            PaginationStrategy.CLICK_LOAD_MORE: ("load_more_selector", self.load_more_selector),
        }
        name, value = required[self.strategy]
        if value is None or not value.strip():
            raise ValueError(
                f"NavigationPlan with strategy {self.strategy.value!r} requires {name!r}."
            )
