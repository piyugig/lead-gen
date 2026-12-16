"""The Places API (New) Text Search call: request, field mask, errors, budget.

`POST https://places.googleapis.com/v1/places:searchText` with the key in
``X-Goog-Api-Key`` and the wanted fields in ``X-Goog-FieldMask`` (the API has no
default field list). A response carries up to 20 ``places`` and, when more exist,
a ``nextPageToken``; Google stops after 60 places per query. A follow-up page must
repeat the first request exactly, changing only ``pageToken`` (and ``pageSize``).

Billing is per request at the highest SKU any requested field belongs to; phone,
website, rating and review count are *Enterprise* fields, so every call here is an
Enterprise call. `DailyRequestBudget` is the brake on that. A request is charged
to it only once Google has answered it: one that never reached Google (DNS,
connect, timeout) or that Google turned away with 429/5xx is refunded, so a short
outage plus retries cannot use the day up.

Status mapping (Google's JSON error body is ``{"error": {"code", "message",
"status"}}``):

* 2xx -> parsed page.
* 401/403, or any error whose ErrorInfo reason is a key problem (Google answers
  an invalid key with ``400 INVALID_ARGUMENT`` + reason ``API_KEY_INVALID``) ->
  `BlockedByTargetError` (bad key, API not enabled, billing off): every further
  request would fail identically, so a sweep benches the provider.
* 429 -> `RateLimitError` (retryable): per-minute rate limit or quota.
* 5xx / unreachable -> `ExternalServiceError` (retryable).
* any other 4xx -> a non-retryable `ScraperError` (a request we built wrong).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from app.core.exceptions import (
    BlockedByTargetError,
    ExternalServiceError,
    ParseError,
    RateLimitError,
    ScraperError,
    WebsiteUnreachableError,
)
from app.core.logging_config import get_logger
from app.domain.ports.http_client import HttpClientPort

logger = get_logger(__name__)

# The most places one Text Search page returns.
PAGE_SIZE_MAX = 20

# Every field the parser reads, plus nextPageToken for pagination. Kept minimal:
# each extra field can only raise the SKU, never lower it.
FIELD_MASK = ",".join(
    (
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.addressComponents",
        "places.internationalPhoneNumber",
        "places.nationalPhoneNumber",
        "places.websiteUri",
        "places.rating",
        "places.userRatingCount",
        "places.googleMapsUri",
        "places.location",
        "places.primaryTypeDisplayName",
        "places.businessStatus",
        "nextPageToken",
    )
)

_SERVICE = "google_places"
_TOO_MANY_REQUESTS = 429
_SERVER_ERROR_FLOOR = 500
_AUTH_STATUSES = frozenset({401, 403})
# google.rpc.ErrorInfo reasons that mean "this key cannot be used", whatever the
# HTTP status Google chose to send them with.
_KEY_REASONS = frozenset(
    {
        "API_KEY_INVALID",
        "API_KEY_EXPIRED",
        "API_KEY_SERVICE_BLOCKED",
        "API_KEY_HTTP_REFERRER_BLOCKED",
        "API_KEY_IP_ADDRESS_BLOCKED",
        "SERVICE_DISABLED",
        "BILLING_DISABLED",
    }
)


@dataclass(frozen=True, slots=True)
class PlacesPage:
    """One page of Text Search results."""

    places: Sequence[dict[str, Any]]
    next_page_token: str | None


class DailyRequestBudget:
    """Counts API requests per UTC day, process-wide, and refuses past the cap.

    In memory, so a restart resets it: it keeps a runaway sweep from running up a
    bill, it is not an accounting system. A cap of 0 means unlimited.
    """

    def __init__(self, max_per_day: int, *, today: Callable[[], date] | None = None) -> None:
        self._max = max_per_day
        self._today = today or (lambda: datetime.now(UTC).date())
        self._day = self._today()
        self._used = 0

    @property
    def used(self) -> int:
        return self._used

    def take(self) -> None:
        """Spend one request, or raise `BlockedByTargetError` if the day is used up."""
        self._roll_over()
        if self._max and self._used >= self._max:
            raise BlockedByTargetError(
                f"The daily Google Places request limit ({self._max}) is used up; "
                "raise google_places.max_requests_per_day to search more today.",
                details={"service": _SERVICE, "limit": self._max},
            )
        self._used += 1

    def refund(self) -> None:
        """Give back a request that was taken but never billed (same day only)."""
        self._roll_over()
        if self._used > 0:
            self._used -= 1

    def _roll_over(self) -> None:
        day = self._today()
        if day != self._day:
            self._day, self._used = day, 0


class PlacesTextSearchClient:
    """Calls Text Search (New) through the `HttpClientPort`."""

    def __init__(
        self,
        http_client: HttpClientPort,
        *,
        endpoint: str,
        api_key: str,
        language_code: str,
        budget: DailyRequestBudget,
    ) -> None:
        self._http_client = http_client
        self._endpoint = endpoint
        self._api_key = api_key
        self._language_code = language_code
        self._budget = budget

    async def search(
        self,
        text_query: str,
        *,
        page_size: int,
        region_code: str | None = None,
        page_token: str | None = None,
    ) -> PlacesPage:
        """Fetch one page of places for `text_query`."""
        body: dict[str, Any] = {
            "textQuery": text_query,
            "pageSize": max(1, min(page_size, PAGE_SIZE_MAX)),
            "languageCode": self._language_code,
        }
        if region_code:
            body["regionCode"] = region_code
        if page_token:
            body["pageToken"] = page_token
        self._budget.take()
        headers = {
            "Content-Type": "application/json",
            # The key is a header, never in the URL, so it cannot land in an
            # access log line that records URLs.
            "X-Goog-Api-Key": self._api_key,
            "X-Goog-FieldMask": FIELD_MASK,
        }
        try:
            response = await self._http_client.post_json(self._endpoint, body, headers=headers)
        except WebsiteUnreachableError as exc:
            self._budget.refund()  # never reached Google
            raise ExternalServiceError(
                "Could not reach the Google Places API.", details={"service": _SERVICE}, cause=exc
            ) from exc
        except BaseException:
            self._budget.refund()  # cancelled, or failed before an answer
            raise

        payload = _json(response.text)
        status = response.status_code
        if not response.ok:
            if status == _TOO_MANY_REQUESTS or status >= _SERVER_ERROR_FLOOR:
                self._budget.refund()  # turned away, not served
            raise _error_for(status, payload)
        if not isinstance(payload, dict):
            raise ParseError(
                "Google Places returned a malformed body.", details={"service": _SERVICE}
            )
        places = payload.get("places") or []
        token = payload.get("nextPageToken") or None
        return PlacesPage(
            places=[place for place in places if isinstance(place, dict)],
            next_page_token=token if isinstance(token, str) else None,
        )


def _json(text: str) -> Any:
    try:
        return json.loads(text) if text else None
    except (json.JSONDecodeError, ValueError):
        return None


def _error_for(status: int, payload: Any) -> Exception:
    """Map a non-2xx answer to the application's error vocabulary."""
    error = payload.get("error") if isinstance(payload, dict) else None
    message = str(error.get("message", "")) if isinstance(error, dict) else ""
    reason = str(error.get("status", "")) if isinstance(error, dict) else ""
    details = {"service": _SERVICE, "status": status, "reason": reason}
    suffix = f": {message}" if message else ""
    if status in _AUTH_STATUSES or _error_info_reasons(error) & _KEY_REASONS:
        return BlockedByTargetError(
            f"Google Places refused the API key ({status} {reason}){suffix}", details=details
        )
    if status == _TOO_MANY_REQUESTS:
        return RateLimitError(f"Google Places rate-limited the request{suffix}", details=details)
    if status >= _SERVER_ERROR_FLOOR:
        return ExternalServiceError(f"Google Places returned {status}{suffix}", details=details)
    bad_request = ScraperError(
        f"Google Places rejected the request ({status} {reason}){suffix}", details=details
    )
    bad_request.retryable = False
    return bad_request


def _error_info_reasons(error: Any) -> set[str]:
    """The ``reason`` of every google.rpc.ErrorInfo entry in an error's details."""
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return set()
    return {
        str(item["reason"])
        for item in details
        if isinstance(item, dict) and item.get("reason") and "ErrorInfo" in str(item.get("@type"))
    }
