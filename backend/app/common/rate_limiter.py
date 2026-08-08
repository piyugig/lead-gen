"""A per-key in-memory token-bucket rate limiter (Milestone 6, P4.2).

Used to cap how often one user may submit searches, so a single tenant cannot
flood the shared (serial) job runner or hammer a provider from the server's one IP.
It keeps a token bucket per key (the user id): each `allow` refills the bucket by
the elapsed time, then spends one token if any remain.

In-memory and per-process: fine for a single self-hosted container, which is the
current deployment. A multi-instance deployment would move this to a shared store
(e.g. Redis); the call site depends only on `allow`, so that swap is contained.
The limiter runs entirely on the event loop (no threads), so it needs no lock.
"""

from __future__ import annotations

import time
from collections.abc import Callable


class RateLimiter:
    """A token bucket per key: `capacity` burst, refilled at `refill_per_second`."""

    def __init__(
        self,
        *,
        capacity: float,
        refill_per_second: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._capacity = capacity
        self._refill = refill_per_second
        self._clock = clock
        # key -> (tokens remaining, last refill timestamp)
        self._state: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> bool:
        """Spend a token for `key`; return False when the bucket is empty."""
        now = self._clock()
        tokens, last = self._state.get(key, (self._capacity, now))
        tokens = min(self._capacity, tokens + (now - last) * self._refill)
        if tokens < 1.0:
            self._state[key] = (tokens, now)
            return False
        self._state[key] = (tokens - 1.0, now)
        return True
