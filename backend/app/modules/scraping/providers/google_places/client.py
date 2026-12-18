"""The Places API (New) Text Search call: request, field mask, errors, budget.

`POST https://places.googleapis.com/v1/places:searchText` with the key in
``X-Goog-Api-Key`` and the wanted fields in ``X-Goog-FieldMask`` (the API has no
default field list). A response carries up to 20 ``places`` and, when more exist,
a ``nextPageToken``; Google stops after 60 places per query. A follow-up page must
repeat the first request exactly, changing only ``pageToken`` (and ``pageSize``).

Billing is per request at the highest SKU any requested field belongs to; phone,
website, rating and review count are *Enterprise* fields, so every call here is an
Enterprise call. `DailyRequestBudget` is the brake on that. A request is charged
to it once it may have reached Google: one that was provably never sent (DNS,
connect, connect timeout, proxy, pool timeout) or that Google turned away with
429/5xx is refunded, so a short outage plus retries cannot use the day up. A
request that failed after it was sent (read timeout, dropped connection, the
total deadline) stays charged: Google may have served and billed it.

Status mapping (Google's JSON error body is ``{"error": {"code", "message",
"status"}}``):

* 2xx -> parsed page.
* 401/403, or any error whose ErrorInfo reason is a key problem (Google answers
  an invalid key with ``400 INVALID_ARGUMENT`` + reason ``API_KEY_INVALID``) ->
  `BlockedByTargetError` (bad key, API not enabled, billing off): every further
  request would fail identically, so a sweep benches the provider.
* 429 for a per-day quota (an ErrorInfo/QuotaFailure naming a ``1/d`` unit or a
  ``...PerDay...`` limit) -> `BlockedByTargetError`: nothing more can be served
  until tomorrow, so a sweep benches the provider.
* 429 otherwise -> `RateLimitError` (retryable): per-minute rate limit or quota.
* 5xx / unreachable -> `ExternalServiceError` (retryable).
* any other 4xx -> a non-retryable `ScraperError` (a request we built wrong).

User-facing messages are fixed per case. Google's own error text can carry the
egress IP or the project number, so it is only logged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx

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
# Failures raised before a single request byte left the process: Google never
# saw the request, so it cannot have been billed.
_NEVER_SENT = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ProxyError,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
    httpx.InvalidURL,
    # The request could not even be written: h11 refused a header (a newline in
    # the key), or a non-ASCII key failed to encode (UnicodeEncodeError, a
    # ValueError). `post_json` only wraps the send itself, so a ValueError there
    # never comes from reading an answer.
    httpx.LocalProtocolError,
    ValueError,
)
# Of those, the ones no retry can fix: the request itself cannot be written.
_UNSENDABLE: tuple[type[BaseException], ...] = (httpx.LocalProtocolError, ValueError)
# A quota unit of "1/d/{project}" (per day) or a limit name like
# "SearchTextRequestsPerDayPerProject".
_PER_DAY_QUOTA = re.compile(r"(?:^|/)d(?:/|$)|PerDay", re.IGNORECASE)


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

    def take(self) -> date:
        """Spend one request, or raise `BlockedByTargetError` if the day is used up.

        Returns the UTC day it was charged to; pass it to `refund`.
        """
        self._roll_over()
        if self._max and self._used >= self._max:
            raise BlockedByTargetError(
                f"The daily Google Places request limit ({self._max}) is used up; "
                "raise google_places.max_requests_per_day to search more today.",
                details={"service": _SERVICE, "limit": self._max},
            )
        self._used += 1
        return self._day

    def refund(self, day: date) -> None:
        """Give back a request taken on `day` but never billed.

        Does nothing once the day has rolled over: the count now belongs to the
        new day, and yesterday's request must not credit it.
        """
        self._roll_over()
        if day == self._day and self._used > 0:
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
        charged_on = self._budget.take()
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
            if _never_sent(exc):
                self._budget.refund(charged_on)
            if _cause_of_type(exc, _UNSENDABLE) is not None:
                # The request could not be written at all -- in practice a key with
                # a character no header can carry. Every retry fails the same way,
                # so this is a wall: bench the provider instead of retrying it for
                # the rest of a sweep.
                raise BlockedByTargetError(
                    "The request to Google Places could not be sent; check "
                    "google_places.api_key for spaces or non-ASCII characters.",
                    details={"service": _SERVICE, "key_problem": ["KEY_UNSENDABLE"]},
                    cause=exc,
                ) from exc
            raise ExternalServiceError(
                "Could not reach the Google Places API.", details={"service": _SERVICE}, cause=exc
            ) from exc
        except BaseException:
            self._budget.refund(charged_on)  # cancelled, or failed before an answer
            raise

        payload = _json(response.text)
        status = response.status_code
        if not response.ok:
            if status == _TOO_MANY_REQUESTS or status >= _SERVER_ERROR_FLOOR:
                self._budget.refund(charged_on)  # turned away, not served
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


def _never_sent(exc: BaseException) -> bool:
    """Whether the cause chain shows the request never left the process."""
    return _cause_of_type(exc, _NEVER_SENT) is not None


def _cause_of_type(
    exc: BaseException, types: tuple[type[BaseException], ...]
) -> BaseException | None:
    """The first exception in `exc`'s cause chain that is one of `types`."""
    seen: set[int] = set()
    current: BaseException | None = exc.__cause__
    while current is not None and id(current) not in seen:
        if isinstance(current, types):
            return current
        seen.add(id(current))
        current = current.__cause__
    return None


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
    details: dict[str, Any] = {"service": _SERVICE, "status": status, "reason": reason}
    if message:
        # Google's text may name the egress IP or the project: logs only.
        logger.warning(
            "Google Places error answer.",
            extra={"status": status, "reason": reason, "google_message": message[:500]},
        )
    key_reasons = _error_info_reasons(error) & _KEY_REASONS
    if status in _AUTH_STATUSES or key_reasons:
        details["key_problem"] = sorted(key_reasons) or [reason or str(status)]
        return BlockedByTargetError(
            f"Google Places refused the API key ({status} {reason}).", details=details
        )
    if status == _TOO_MANY_REQUESTS:
        if _is_per_day_quota(error):
            return BlockedByTargetError(
                "The Google Places daily quota for this project is used up; "
                "searches resume tomorrow (or raise the quota in Google Cloud).",
                details={**details, "quota": "per_day"},
            )
        return RateLimitError("Google Places rate-limited the request.", details=details)
    if status >= _SERVER_ERROR_FLOOR:
        return ExternalServiceError(f"Google Places returned {status}.", details=details)
    bad_request = ScraperError(
        f"Google Places rejected the request ({status} {reason}).", details=details
    )
    bad_request.retryable = False
    return bad_request


def _is_per_day_quota(error: Any) -> bool:
    """Whether a 429 names a per-day quota (ErrorInfo metadata or QuotaFailure)."""
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return False
    names: list[str] = []
    for item in details:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata")
        if isinstance(metadata, dict):
            names += [str(metadata.get("quota_unit", "")), str(metadata.get("quota_limit", ""))]
        violations = item.get("violations")
        if isinstance(violations, list):
            names += [
                str(v.get(key, ""))
                for v in violations
                if isinstance(v, dict)
                for key in ("quotaId", "quotaMetric")
            ]
    return any(name and _PER_DAY_QUOTA.search(name) for name in names)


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
