"""P8: the OSM throttle limits requests in flight, not only their start times."""

from __future__ import annotations

import asyncio

import pytest

from app.core.config import Settings
from app.core.container import build_container
from app.modules.scraping.providers.openstreetmap import _transport
from app.modules.scraping.providers.openstreetmap._transport import RequestThrottle

pytestmark = pytest.mark.unit


async def _peak_in_flight(throttle: RequestThrottle, calls: int) -> int:
    in_flight = peak = 0

    async def call() -> None:
        nonlocal in_flight, peak
        async with throttle.slot():
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.02)  # a slow Overpass query
            in_flight -= 1

    await asyncio.gather(*(call() for _ in range(calls)))
    return peak


async def test_no_more_than_two_requests_are_in_flight_by_default() -> None:
    assert await _peak_in_flight(RequestThrottle(min_interval_s=0.0), calls=6) == 2


async def test_the_limit_is_configurable() -> None:
    throttle = RequestThrottle(min_interval_s=0.0)
    throttle.configure(max_concurrent=1)
    assert await _peak_in_flight(throttle, calls=4) == 1


def test_a_limit_below_one_is_refused() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        RequestThrottle(min_interval_s=0.0).configure(max_concurrent=0)


def test_the_container_applies_the_configured_limit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    nominatim, overpass = RequestThrottle(0.0), RequestThrottle(0.0)
    monkeypatch.setattr(_transport, "NOMINATIM_THROTTLE", nominatim)
    monkeypatch.setattr(_transport, "OVERPASS_THROTTLE", overpass)
    import app.core.container as container_module

    monkeypatch.setattr(container_module, "NOMINATIM_THROTTLE", nominatim)
    monkeypatch.setattr(container_module, "OVERPASS_THROTTLE", overpass)
    osm = settings.openstreetmap.model_copy(update={"enabled": True, "max_concurrent_requests": 3})
    _ = build_container(settings.model_copy(update={"openstreetmap": osm})).scraper_registry

    assert (nominatim.max_concurrent, overpass.max_concurrent) == (3, 3)
