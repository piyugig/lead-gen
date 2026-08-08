"""Asynchronous retry with exponential backoff.

Scraping and enrichment fail transiently all the time -- a timeout, a momentary
rate limit, a flaky connection. This module retries those, and *only* those:
the decision rests on `AppError.retryable`, which each error class sets
deliberately (a timeout is retryable, a parse error never is). An error that is
not an `AppError`, or is one flagged non-retryable, is re-raised at once, because
retrying a bug just wastes time and hammers the target.

The delay grows geometrically and is capped, with optional jitter so many
concurrent retries do not resynchronise into a thundering herd. The clock
(`sleep`) and the jitter source are injectable, so the backoff schedule can be
asserted in a test without the test actually sleeping.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.exceptions import AppError
from app.core.logging_config import get_logger

logger = get_logger(__name__)


# A [0, 1) source, isolated so the ruff "not for cryptography" rule is answered
# once, here: this randomness only spreads out retry timing.
def _default_jitter() -> float:
    return random.random()  # noqa: S311 - backoff jitter, not a security primitive


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How many times to retry, and how long to wait between attempts.

    The defaults are sensible for scraping a website politely; the real values
    come from configuration through the job runner (Step 5), never hardcoded at
    a call site.

    Attributes:
        max_attempts: Total tries, including the first. `1` disables retrying.
        base_delay_seconds: The wait before the second attempt.
        max_delay_seconds: A ceiling on the wait, so backoff cannot run away.
        multiplier: Factor the delay grows by each attempt (2.0 = double).
        jitter: Fraction of the delay added as randomness, in [0, 1]. `0.2`
            means the wait is stretched by up to 20%.
    """

    max_attempts: int = 3
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 30.0
    multiplier: float = 2.0
    jitter: float = 0.2

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")
        if self.base_delay_seconds < 0 or self.max_delay_seconds < 0:
            raise ValueError("delays must not be negative.")
        if not 0.0 <= self.jitter <= 1.0:
            raise ValueError("jitter must be a fraction between 0 and 1.")

    def delay_for(self, attempt: int, jitter_fraction: float) -> float:
        """The wait before retry number `attempt` (1-based: 1 is the first retry).

        Args:
            attempt: Which retry this is, counting from 1.
            jitter_fraction: A value in [0, 1) scaling the jitter for this wait.
        """
        raw = self.base_delay_seconds * (self.multiplier ** (attempt - 1))
        capped = min(raw, self.max_delay_seconds)
        return capped + capped * self.jitter * jitter_fraction


def _is_retryable(exc: Exception) -> bool:
    """Only expected failures explicitly marked retryable are worth retrying."""
    return isinstance(exc, AppError) and exc.retryable


async def retry_async[T](
    operation: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy,
    is_retryable: Callable[[Exception], bool] = _is_retryable,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter_source: Callable[[], float] = _default_jitter,
    clock: Callable[[], float] = time.monotonic,
    description: str = "operation",
) -> T:
    """Run `operation`, retrying transient failures per `policy`.

    Args:
        operation: A zero-argument coroutine function -- the work to attempt.
            Pass a lambda or `functools.partial` to bind arguments.
        policy: The attempt count and backoff schedule.
        is_retryable: Predicate deciding whether a given exception is worth
            retrying. Defaults to "an `AppError` marked retryable".
        sleep: The wait function, injectable so tests need not really sleep.
        jitter_source: Returns a value in [0, 1) to scale each wait's jitter.
        clock: Monotonic time source, injectable so the elapsed time reported in
            the retry log can be asserted without a real wall clock.
        description: Used only in the log line, to name the work being retried.

    Returns:
        Whatever `operation` returns on its first success.

    Raises:
        The last exception raised by `operation` once attempts are exhausted or
        the failure is not retryable. `asyncio.CancelledError` propagates
        immediately -- cancellation is never a transient fault.

    Every retry emits one structured `warning` carrying the `reason` (the failure
    that triggered it), the `attempt`/`max_attempts` count, and the `elapsed_ms`
    since the first attempt -- so a flaky operation is observable, not silent.
    """
    attempt = 0
    started = clock()
    while True:
        attempt += 1
        try:
            return await operation()
        except Exception as exc:
            # Re-raised below unless it is both retryable and we have tries left.
            # `Exception` (not `BaseException`) deliberately lets CancelledError
            # propagate untouched.
            if attempt >= policy.max_attempts or not is_retryable(exc):
                raise
            delay = policy.delay_for(attempt, jitter_source())
            logger.warning(
                "Retrying after a transient failure.",
                extra={
                    "operation": description,
                    "reason": f"{type(exc).__name__}: {exc}",
                    "attempt": attempt,
                    "max_attempts": policy.max_attempts,
                    "delay_seconds": round(delay, 3),
                    "elapsed_ms": round((clock() - started) * 1000, 1),
                },
            )
            await sleep(delay)
