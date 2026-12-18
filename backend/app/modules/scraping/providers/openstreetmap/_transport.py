"""Fetching JSON from an OpenStreetMap service, with a single error contract.

Both the Nominatim geocoder and the Overpass client (Module A2) speak JSON over
the shared `HttpClientPort`, and both need the same translation of an HTTP outcome
into the application's typed, retry-aware errors. Centralising it here keeps that
mapping in one place and out of the two callers:

* a transport failure or a 5xx -> `ExternalServiceError` (retryable);
* a 429 -> `RateLimitError` (retryable, so the policy backs off);
* any other non-2xx -> `ScraperError` (not retryable -- a bad query will not fix
  itself by being sent again);
* a 2xx with an undecodable body -> `ParseError`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from collections.abc import AsyncIterator
from typing import Any

from app.core.exceptions import (
    ExternalServiceError,
    ParseError,
    RateLimitError,
    ScraperError,
    WebsiteUnreachableError,
)
from app.domain.ports.http_client import HttpClientPort

_SERVER_ERROR_FLOOR = 500
_TOO_MANY_REQUESTS = 429


async def fetch_json(http_client: HttpClientPort, url: str, *, service: str) -> Any:
    """GET `url` and return its parsed JSON, mapping failures to typed errors.

    `service` names the upstream ("nominatim"/"overpass") for the error context and
    logs. See the module docstring for the status-to-error contract.
    """
    try:
        response = await http_client.get(url)
    except WebsiteUnreachableError as exc:
        raise ExternalServiceError(
            f"Could not reach {service}.", details={"service": service}, cause=exc
        ) from exc

    status = response.status_code
    if status == _TOO_MANY_REQUESTS:
        raise RateLimitError(f"{service} rate-limited the request.", details={"service": service})
    if status >= _SERVER_ERROR_FLOOR:
        raise ExternalServiceError(
            f"{service} returned {status}.", details={"service": service, "status": status}
        )
    if not response.ok:
        # A 4xx is a bad request (a query we built wrong), not a transient blip:
        # retrying the identical call cannot fix it, so mark this one non-retryable
        # even though the ScraperError family is retryable by default.
        error = ScraperError(
            f"{service} rejected the request ({status}).",
            details={"service": service, "status": status},
        )
        error.retryable = False
        raise error

    try:
        return json.loads(response.text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ParseError(
            f"{service} returned a malformed JSON body.", details={"service": service}, cause=exc
        ) from exc


class RequestThrottle:
    """Limits and spaces requests to one upstream, process-wide.

    Nominatim's usage policy allows at most one request per second, and Overpass
    rate-limits by IP (it also counts *concurrent* queries per IP). Parallel jobs
    and an expanding sweep otherwise fire bursts that earn 429s or an IP ban, after
    which every area comes back empty. Callers hold `slot()` around the whole
    request, which does two things:

    * at most `max_concurrent` requests are in flight at once (a semaphore held
      for the whole request), so slow Overpass queries cannot pile up;
    * request *starts* are spaced at least `min_interval_s` apart. That lock is
      held only while waiting for the start time, never for the request itself,
      so one slow response does not stall the other permitted slot.
    """

    def __init__(self, min_interval_s: float, *, max_concurrent: int = 2) -> None:
        self._min_interval_s = min_interval_s
        self._lock = asyncio.Lock()
        self._last_start = -math.inf
        self._max_concurrent = max_concurrent
        self._in_flight = asyncio.Semaphore(max_concurrent)

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    def configure(self, *, max_concurrent: int) -> None:
        """Set the concurrency limit from configuration (at container build time).

        A no-op when unchanged; otherwise only call it while no request is in
        flight, as the container does before any provider runs.
        """
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if max_concurrent != self._max_concurrent:
            self._max_concurrent = max_concurrent
            self._in_flight = asyncio.Semaphore(max_concurrent)

    @contextlib.asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._in_flight:
            async with self._lock:
                wait = self._last_start + self._min_interval_s - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last_start = time.monotonic()
            yield


# Shared by every geocoder/client instance in the process (one IP, one budget).
NOMINATIM_THROTTLE = RequestThrottle(min_interval_s=1.1)
OVERPASS_THROTTLE = RequestThrottle(min_interval_s=1.0)
