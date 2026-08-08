"""Request blocking for the browser engine.

Aborting the requests a scrape does not need -- images, fonts, media, analytics
beacons -- makes a scrape 2-5x faster, lighter on memory, and politer to the
target. This module installs that filter on a page.

Two rules keep it reusable and honest:

* **By category, never by hostname.** What to block is expressed as Playwright
  request *categories* (`image`, `media`, `font`, ...) plus a configurable list
  of URL *keywords* for the analytics/trackers category. There is no hardcoded
  domain anywhere -- an operator adds ``"doubleclick"`` in config, not here -- so
  the filter is provider-agnostic and cannot silently rot as a site's ad vendors
  change.
* **Config-driven and reversible.** A provider whose layout depends on CSS can
  simply not list ``stylesheet``; blocking off entirely is one flag.

`should_block` is a pure predicate, unit-tested exhaustively; `install` wires it
to Playwright's routing. Neither knows which provider it is serving.
"""

from __future__ import annotations

from collections.abc import Collection

from playwright.async_api import Page, Route

from app.core.logging_config import get_logger

logger = get_logger(__name__)


def should_block(
    resource_type: str,
    url: str,
    *,
    blocked_types: Collection[str],
    blocked_keywords: Collection[str],
) -> bool:
    """Whether a request should be aborted.

    A request is blocked if its Playwright category is in `blocked_types`, or if
    its URL contains any of `blocked_keywords` (matched case-insensitively) --
    the latter being the configurable analytics/trackers category.
    """
    if resource_type in blocked_types:
        return True
    lowered = url.lower()
    return any(keyword.lower() in lowered for keyword in blocked_keywords)


async def install(
    page: Page,
    *,
    enabled: bool,
    blocked_types: Collection[str],
    blocked_keywords: Collection[str],
) -> None:
    """Install the blocking route filter on `page`, unless there is nothing to do.

    A no-op when blocking is disabled or no category/keyword is configured, so
    the common "block nothing" path adds no routing overhead at all.
    """
    if not enabled or (not blocked_types and not blocked_keywords):
        return

    async def _route(route: Route) -> None:
        request = route.request
        if should_block(
            request.resource_type,
            request.url,
            blocked_types=blocked_types,
            blocked_keywords=blocked_keywords,
        ):
            await route.abort()
        else:
            await route.continue_()

    await page.route("**/*", _route)
    logger.debug(
        "Resource blocking installed.",
        extra={"types": sorted(blocked_types), "keywords": sorted(blocked_keywords)},
    )
