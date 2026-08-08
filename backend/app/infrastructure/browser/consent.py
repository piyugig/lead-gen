"""Consent / cookie-overlay dismissal for the browser engine.

Many targets greet a first visit with a consent or cookie wall that sits on top
of the content a scraper needs. This module dismisses it. It owns the *how* --
press Escape, then click the first matching accept/reject control that is present
-- while the *which* (the selectors) is supplied by the caller from a provider's
navigation plan. That split is what keeps this provider-agnostic: the mechanics
here never name a site, and a new provider contributes only a list of selectors.

Dismissal is deliberately best-effort and forgiving. A missing overlay is the
normal case, not an error; a selector that does not match, or a control that will
not click, is skipped rather than raised. The engine decides separately (by
whether the feed is reachable afterwards) if a wall is genuinely blocking.
"""

from __future__ import annotations

from collections.abc import Sequence

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from app.core.logging_config import get_logger

logger = get_logger(__name__)


async def dismiss(page: Page, selectors: Sequence[str], *, timeout_ms: int) -> bool:
    """Best-effort dismissal of a consent overlay.

    Presses Escape first (which closes many lightweight overlays for free), then
    clicks the first present, clickable control among `selectors`, in order.

    Args:
        page: The live page to act on.
        selectors: Candidate accept/reject controls, most-preferred first. Empty
            is fine -- the provider simply has no consent step.
        timeout_ms: Per-click budget; a control that does not become clickable in
            time is skipped, not fatal.

    Returns:
        True if a control was clicked, False if nothing needed dismissing.
    """
    await _press_escape(page)

    for selector in selectors:
        locator = page.locator(selector)
        try:
            if await locator.count() == 0:
                continue
            await locator.first.click(timeout=timeout_ms)
        except PlaywrightError:
            # Not present-and-clickable in time; try the next candidate.
            continue
        logger.info("Dismissed a consent overlay.", extra={"selector": selector})
        return True

    return False


async def _press_escape(page: Page) -> None:
    try:
        await page.keyboard.press("Escape")
    except PlaywrightError:
        # Keyboard input can fail if the page is mid-navigation; harmless here.
        logger.debug("Escape key press was not delivered; continuing.")
