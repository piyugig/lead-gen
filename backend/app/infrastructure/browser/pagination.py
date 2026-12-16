"""The pagination engine -- provider-agnostic, and browser-free by design.

This module drives a search across multiple pages of results and yields one
`PageSnapshot` per step. It is the single place the three pagination strategies
live, so a new provider gets paging by *choosing* a strategy in its plan, never
by writing browser code -- and the engine never branches on which provider it is
serving, only on `NavigationPlan.strategy`.

Two properties matter most:

* **It never assumes infinite scrolling.** Every loop is bounded by hard caps
  (`max_steps`, `max_time_s`) *and* by content-progress detection: it stops once
  the page's content signature stops changing for `max_no_progress_steps`, once
  a previously-seen signature reappears (a cycle -- classic next-button
  wrap-around), once an end sentinel appears, or once the strategy can advance no
  further. Termination is guaranteed regardless of strategy.
* **It owns no Playwright.** All page interaction is behind the `PageController`
  protocol, so the whole loop -- signatures, stop conditions, cycle detection,
  strategy dispatch -- is unit-tested with a fake controller and no browser. The
  Playwright-backed controller lives in the adapter and reuses Module 3's
  deterministic waiting/consent primitives.

Every step and every stop is emitted as a structured log line, so a scrape's
paging behaviour is observable rather than a black box.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, assert_never

from app.core.logging_config import get_logger
from app.domain.navigation import NavigationPlan, PageSnapshot, PaginationStrategy

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class StepObservation:
    """What the engine reads off the page at one step.

    `signature` is an opaque content fingerprint (the controller computes it from
    the URL, the item count, and a sample of item text); the engine only ever
    compares signatures for equality, so how it is computed is the controller's
    concern.
    """

    html: str
    url: str
    count: int
    signature: str


class PageController(Protocol):
    """The narrow page interface the pagination engine drives.

    Implemented for real by a Playwright-backed controller in the adapter, and by
    a fake in tests. Deliberately tiny and browser-type-free: it is the seam that
    keeps this engine unit-testable.
    """

    async def dismiss_consent(self, selectors: Sequence[str]) -> None:
        """Dismiss a consent/cookie overlay using the given selectors (once)."""
        ...

    async def wait_ready(self, selector: str | None) -> None:
        """Wait until the page is ready to read (e.g. the results container)."""
        ...

    async def stabilize(self, item_selector: str) -> None:
        """Wait, deterministically, for the item list to stop changing."""
        ...

    async def observe(self, item_selector: str) -> StepObservation:
        """Read the current HTML, URL, item count and content signature."""
        ...

    async def is_present(self, selector: str) -> bool:
        """Whether an element matching `selector` currently exists."""
        ...

    async def scroll(self, selector: str) -> bool:
        """Scroll the container to its bottom; False if the container is gone."""
        ...

    async def click(self, selector: str) -> bool:
        """Click the control if present and clickable; False otherwise."""
        ...


@dataclass(frozen=True, slots=True)
class PaginationLimits:
    """The hard guardrails that make every strategy terminate.

    Sourced from configuration, so they are the same for every provider -- the
    engine's termination policy is not something a provider can weaken.
    """

    max_steps: int
    max_no_progress_steps: int
    max_time_s: float

    def __post_init__(self) -> None:
        if self.max_steps < 1:
            raise ValueError("max_steps must be at least 1.")
        if self.max_no_progress_steps < 1:
            raise ValueError("max_no_progress_steps must be at least 1.")
        if self.max_time_s <= 0:
            raise ValueError("max_time_s must be positive.")


async def paginate(
    controller: PageController,
    plan: NavigationPlan,
    *,
    limits: PaginationLimits,
    now: Callable[[], float] = time.monotonic,
) -> AsyncGenerator[PageSnapshot]:
    """Stream one `PageSnapshot` per pagination step, until a stop condition.

    Args:
        controller: The page interface to drive (real browser, or a fake).
        plan: The strategy and structural selectors to page with.
        limits: The hard termination guardrails.
        now: Monotonic clock, injected so the time cap is testable.

    Yields:
        A `PageSnapshot` after each step, starting with the initial load (step 0).
        Always yields at least one snapshot, even for an empty result set.
    """
    await controller.dismiss_consent(plan.consent_selectors)
    await controller.wait_ready(plan.wait_for_selector)

    start = now()
    step = 0
    no_progress = 0
    seen_signatures: set[str] = set()
    previous_signature: str | None = None

    while True:
        await controller.stabilize(plan.item_selector)
        observation = await controller.observe(plan.item_selector)
        yield PageSnapshot(html=observation.html, url=observation.url, step=step)

        changed = observation.signature != previous_signature
        elapsed_s = now() - start
        logger.debug(
            "Pagination step.",
            extra={
                "strategy": plan.strategy.value,
                "step": step,
                "items": observation.count,
                "signature_changed": changed,
                "elapsed_ms": round(elapsed_s * 1000, 1),
            },
        )

        stop = _stop_reason(
            sentinel_present=await _sentinel_present(controller, plan),
            changed=changed,
            signature=observation.signature,
            seen=seen_signatures,
            no_progress=no_progress + (0 if changed else 1),
            limits=limits,
            step=step,
            elapsed_s=elapsed_s,
        )
        no_progress = 0 if changed else no_progress + 1
        seen_signatures.add(observation.signature)
        previous_signature = observation.signature

        if stop is not None:
            _log_stop(plan, stop, step=step, elapsed_s=elapsed_s)
            return

        advanced = await _advance(controller, plan)
        logger.debug(
            "Pagination advanced.",
            extra={"strategy": plan.strategy.value, "step": step, "advanced": advanced},
        )
        if not advanced:
            _log_stop(plan, "no_more_pages", step=step, elapsed_s=elapsed_s)
            return
        step += 1


def _stop_reason(
    *,
    sentinel_present: bool,
    changed: bool,
    signature: str,
    seen: set[str],
    no_progress: int,
    limits: PaginationLimits,
    step: int,
    elapsed_s: float,
) -> str | None:
    """Decide whether to stop *after* the current snapshot, and why.

    Order matters: an explicit end sentinel or a detected cycle is a cleaner
    signal than the no-progress heuristic, and the hard caps are the last line of
    defence.
    """
    if sentinel_present:
        return "end_sentinel"
    if changed and signature in seen:
        return "cycle_detected"
    if not changed and no_progress >= limits.max_no_progress_steps:
        return "no_new_content"
    if step + 1 >= limits.max_steps:
        return "max_steps"
    if elapsed_s >= limits.max_time_s:
        return "max_time"
    return None


async def _sentinel_present(controller: PageController, plan: NavigationPlan) -> bool:
    if plan.end_sentinel_selector is None:
        return False
    return await controller.is_present(plan.end_sentinel_selector)


async def _advance(controller: PageController, plan: NavigationPlan) -> bool:
    """Perform the strategy's advancing action; return whether it did anything.

    Dispatch is purely on `plan.strategy`. `assert_never` makes adding a strategy
    without handling it here a type error, not a silent no-op.
    """
    match plan.strategy:
        case PaginationStrategy.SCROLL_FEED:
            return await controller.scroll(_required(plan.scroll_selector, "scroll_selector"))
        case PaginationStrategy.CLICK_NEXT:
            return await controller.click(_required(plan.next_selector, "next_selector"))
        case PaginationStrategy.CLICK_LOAD_MORE:
            if await controller.click(_required(plan.load_more_selector, "load_more_selector")):
                return True
            # Hybrid fallback: the button vanished, but a feed may keep growing
            # on scroll (JustDial / IndiaMART behave this way).
            if plan.scroll_selector is not None:
                return await controller.scroll(plan.scroll_selector)
            return False
        case _ as unreachable:  # pragma: no cover - exhaustiveness guard
            assert_never(unreachable)


def _required(value: str | None, name: str) -> str:
    """Narrow a plan selector to non-None. `NavigationPlan` already guarantees the
    strategy's driving selector is present, so this only guards the invariant."""
    if value is None:  # pragma: no cover - unreachable given plan validation
        raise ValueError(f"NavigationPlan is missing required selector {name!r}.")
    return value


def _log_stop(plan: NavigationPlan, reason: str, *, step: int, elapsed_s: float) -> None:
    logger.info(
        "Pagination stopped.",
        extra={
            "strategy": plan.strategy.value,
            "reason": reason,
            "steps": step + 1,
            "elapsed_ms": round(elapsed_s * 1000, 1),
        },
    )
