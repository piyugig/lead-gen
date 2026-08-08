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

import json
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
