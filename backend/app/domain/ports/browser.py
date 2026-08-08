"""The browser port.

A headless browser is how the scrapers see a site the way a user does -- after
its JavaScript has run. This port is the narrow slice of that capability a
scraper actually needs: `fetch` a single page's rendered HTML, or `paginate`
across a multi-page result set and stream a rendered snapshot per step. Parsing
that HTML is the scraper's job, not the browser's.

Keeping the interface this small is deliberate. It hides Playwright entirely
(the adapter lives in `app.infrastructure.browser`), so a provider can be unit
tested against a fake that returns fixture HTML, with no browser in sight.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.domain.navigation import NavigationPlan, PageSnapshot


class BrowserPort(ABC):
    """Renders pages and returns their HTML, for single pages and paginated sets."""

    @abstractmethod
    async def fetch(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_selector: str | None = None,
        max_scrolls: int = 0,
    ) -> str:
        """Load `url` in a fresh, isolated context and return the rendered HTML.

        Args:
            url: The page to load.
            wait_for_selector: If given, wait until an element matching it is
                present before reading the page -- the signal that the dynamic
                content the scraper wants has arrived.
            scroll_selector: If given together with `max_scrolls`, the container
                to scroll to the bottom to trigger lazy loading (a results feed).
            max_scrolls: How many times to scroll `scroll_selector`. Scrolling
                stops early if the element is absent.

        Returns:
            The page's HTML after navigation, waiting and scrolling.

        Raises:
            BrowserError: if the browser fails to launch or navigate.
            OperationTimeoutError: if navigation or the wait exceeds its budget.
            Both are retryable, so the scraper's retry policy can ride out a
            transient network blip.
        """

    @abstractmethod
    def paginate(self, url: str, plan: NavigationPlan) -> AsyncIterator[PageSnapshot]:
        """Drive `url` through the plan's pagination, streaming a snapshot per step.

        One live page is opened, consent is dismissed, and the plan's strategy is
        executed step by step; after each step the page's current HTML is yielded
        as a `PageSnapshot`. Streaming is what preserves partial results: a
        consumer that stops early (enough leads, or a mid-scroll block) still has
        every snapshot yielded so far.

        Args:
            url: The initial search URL to load.
            plan: The strategy and structural selectors to drive with. The engine
                treats every selector as opaque -- it never interprets meaning.

        Yields:
            One `PageSnapshot` per pagination step, in order, starting with the
            initial load (step 0).

        Raises:
            BrowserError: if the browser fails to launch or navigate.
            OperationTimeoutError: if navigation or a wait exceeds its budget.
        """
        raise NotImplementedError
