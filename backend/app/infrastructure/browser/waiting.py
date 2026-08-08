"""Waiting strategies for the browser engine.

"Is the content I need really there yet?" is the question that decides whether a
scrape is reliable or racy. The wrong answer is a fixed ``sleep(2)`` -- too short
and you read a half-loaded list, too long and every scrape crawls. This module
answers it with **deterministic browser signals** instead:

* `wait_for_selector` -- block on Playwright's own event that an element exists,
  translating a timeout into our retryable `OperationTimeoutError`.
* `wait_for_stable_count` -- watch a real DOM signal, the item count, and return
  once it has held steady for a debounce window. It *samples* that signal on a
  short interval rather than sleeping a guessed settle time, so it adapts to a
  fast or slow feed. Each sample is logged (reason, poll number, elapsed) so a
  slow-settling page is observable rather than a mystery hang.
* `settle_network` -- a capped, best-effort `networkidle` wait for pages that do
  reach idle, that simply gives up (without failing) on the ad-heavy pages that
  never do.

The stability algorithm takes its clock, its sleep, and its count source as
injected callables, so it is unit-tested to the millisecond with no browser at
all; the adapter supplies the Playwright-backed versions.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.core.exceptions import OperationTimeoutError
from app.core.logging_config import get_logger

logger = get_logger(__name__)

# Returns the current number of matching items -- the deterministic signal the
# stability wait debounces on. Injected so the algorithm is browser-free in tests.
CountProvider = Callable[[], Awaitable[int]]


async def wait_for_selector(page: Page, selector: str, *, timeout_ms: int) -> None:
    """Wait until `selector` is present, or raise a retryable timeout.

    This is the fast-path signal that the dynamic content has arrived; it fails
    loudly (as `OperationTimeoutError`) rather than letting a later read return
    an empty page.
    """
    try:
        await page.wait_for_selector(selector, timeout=timeout_ms)
    except PlaywrightTimeoutError as exc:
        raise OperationTimeoutError(
            f"Timed out waiting for selector {selector!r}.",
            details={"selector": selector, "timeout_ms": timeout_ms},
            cause=exc,
        ) from exc


async def settle_network(page: Page, *, timeout_ms: int) -> None:
    """Best-effort wait for network idle, capped and non-fatal.

    Many pages with ads or open sockets never reach `networkidle`; waiting for it
    unconditionally would hang. So the wait is capped, and a timeout is swallowed
    (logged at debug) rather than raised -- it is an optimisation, not a gate.
    """
    if timeout_ms <= 0:
        return
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except PlaywrightTimeoutError:
        logger.debug(
            "networkidle not reached within the cap; continuing.", extra={"timeout_ms": timeout_ms}
        )


async def wait_for_stable_count(
    count_provider: CountProvider,
    *,
    window_ms: int,
    poll_ms: int,
    timeout_ms: int,
    min_count: int = 1,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    description: str = "list",
) -> int:
    """Return once the item count is >= `min_count` and unchanged for `window_ms`.

    Args:
        count_provider: Reads the current item count (the DOM signal).
        window_ms: How long the count must hold steady to count as settled.
        poll_ms: How often to sample the count.
        timeout_ms: Overall ceiling; on hitting it, the last observed count is
            returned (a slow page yields what it has, it does not fail the scrape).
        min_count: The count must reach at least this before stability counts, so
            an empty-then-filling list is not mistaken for a settled empty one.
        now: Monotonic clock, injected for deterministic tests.
        sleep: Async wait between samples, injected for deterministic tests.
        description: Names the list in the log lines.

    Returns:
        The last observed item count.

    This prefers a deterministic signal (the count settling) to an arbitrary
    sleep; `poll_ms` only bounds the sampling rate, it is not a guessed settle
    time. Every sample emits a debug line so a slow settle is observable.
    """
    start = now()
    last_count = -1
    stable_since: float | None = None
    poll = 0

    while True:
        count = await count_provider()
        poll += 1
        elapsed_ms = (now() - start) * 1000

        if count >= min_count and count == last_count:
            if stable_since is None:
                stable_since = now()
            elif (now() - stable_since) * 1000 >= window_ms:
                logger.debug(
                    "List settled.",
                    extra={
                        "target": description,
                        "count": count,
                        "polls": poll,
                        "elapsed_ms": round(elapsed_ms, 1),
                    },
                )
                return count
        else:
            stable_since = None
        last_count = count

        if elapsed_ms >= timeout_ms:
            logger.warning(
                "Gave up waiting for the list to settle; using the current count.",
                extra={
                    "reason": "stability_timeout",
                    "target": description,
                    "count": count,
                    "polls": poll,
                    "elapsed_ms": round(elapsed_ms, 1),
                },
            )
            return count

        logger.debug(
            "Awaiting list stability.",
            extra={
                "reason": "unstable_count",
                "target": description,
                "poll": poll,
                "count": count,
                "elapsed_ms": round(elapsed_ms, 1),
            },
        )
        await sleep(poll_ms / 1000)
