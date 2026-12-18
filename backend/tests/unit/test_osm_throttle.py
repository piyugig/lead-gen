"""The OSM request throttle spaces calls to one upstream (Nominatim: 1 req/s)."""

from __future__ import annotations

import asyncio
import itertools
import time

import pytest

from app.modules.scraping.providers.openstreetmap._transport import RequestThrottle

pytestmark = pytest.mark.unit


async def test_concurrent_requests_are_spaced_apart() -> None:
    throttle = RequestThrottle(min_interval_s=0.2)
    starts: list[float] = []

    async def call() -> None:
        async with throttle.slot():
            starts.append(time.monotonic())

    await asyncio.gather(call(), call(), call())

    gaps = [later - earlier for earlier, later in itertools.pairwise(starts)]
    assert len(starts) == 3
    assert all(gap >= 0.19 for gap in gaps)


async def test_a_slow_request_does_not_hold_up_the_next_one() -> None:
    # Only request *starts* are spaced: one slow response must not stall every
    # other job queued behind the throttle.
    throttle = RequestThrottle(min_interval_s=0.05)
    release = asyncio.Event()
    second_started = asyncio.Event()

    async def slow() -> None:
        async with throttle.slot():
            await release.wait()

    async def fast() -> None:
        async with throttle.slot():
            second_started.set()

    slow_task = asyncio.create_task(slow())
    await asyncio.sleep(0)
    await asyncio.wait_for(fast(), timeout=1.0)  # would hang if the lock were held
    assert second_started.is_set()
    release.set()
    await slow_task
