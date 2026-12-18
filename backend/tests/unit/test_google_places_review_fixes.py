"""Places client review fixes: billed-request refunds, per-day quota, error text.

I4: a request that failed after it was sent stays charged to the daily cap.
N5: a 429 for a per-day quota benches the provider; a per-minute 429 stays a
retryable `RateLimitError`.
N3: Google's raw error text (egress IP, project number) never reaches the user.
N9: a refund after the UTC day rolled over does not credit the new day.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any

import httpx
import pytest

from app.core.exceptions import (
    BlockedByTargetError,
    ExternalServiceError,
    RateLimitError,
    WebsiteUnreachableError,
)
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.modules.scraping.providers.google_places import (
    DailyRequestBudget,
    PlacesTextSearchClient,
)

pytestmark = pytest.mark.unit


class _FailingHttp(HttpClientPort):
    """Every POST fails with a `WebsiteUnreachableError` caused by `cause`."""

    def __init__(self, cause: BaseException | None) -> None:
        self._cause = cause

    async def get(self, url: str) -> HttpResponse:  # pragma: no cover - unused
        raise AssertionError("unused")

    async def post_json(
        self, url: str, body: object, *, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        raise WebsiteUnreachableError("Could not reach places.test.", cause=self._cause)

    async def aclose(self) -> None:
        return None


class _AnsweringHttp(HttpClientPort):
    def __init__(self, status: int, payload: Any) -> None:
        self._status, self._payload = status, payload

    async def get(self, url: str) -> HttpResponse:  # pragma: no cover - unused
        raise AssertionError("unused")

    async def post_json(
        self, url: str, body: object, *, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        return HttpResponse(
            url=url,
            status_code=self._status,
            content_type="application/json",
            text=json.dumps(self._payload),
        )

    async def aclose(self) -> None:
        return None


def _client(http: HttpClientPort, budget: DailyRequestBudget) -> PlacesTextSearchClient:
    return PlacesTextSearchClient(
        http, endpoint="https://places.test/v1", api_key="k", language_code="en", budget=budget
    )


_REQUEST = httpx.Request("POST", "https://places.test/v1")


class TestOnlyUnsentRequestsAreRefunded:
    @pytest.mark.parametrize(
        "cause",
        [
            httpx.ConnectError("DNS lookup failed", request=_REQUEST),
            httpx.ConnectTimeout("connect timed out", request=_REQUEST),
            httpx.ProxyError("proxy refused", request=_REQUEST),
            httpx.PoolTimeout("pool exhausted", request=_REQUEST),
        ],
    )
    async def test_a_request_that_never_left_is_refunded(self, cause: BaseException) -> None:
        budget = DailyRequestBudget(5)
        with pytest.raises(ExternalServiceError):
            await _client(_FailingHttp(cause), budget).search("q", page_size=20)
        assert budget.used == 0

    @pytest.mark.parametrize(
        "cause",
        [
            # Round 2 #9 / round 3 R8: a bad character in the key fails before
            # anything is sent -- refunded, and a wall, since no retry can succeed.
            UnicodeEncodeError("ascii", "k\u00e9y", 1, 2, "ordinal not in range(128)"),
            httpx.LocalProtocolError("Illegal header value b'k\\ney'"),
            ValueError("bad header"),
        ],
    )
    async def test_an_unsendable_request_is_a_refunded_wall(self, cause: BaseException) -> None:
        budget = DailyRequestBudget(5)
        with pytest.raises(BlockedByTargetError) as caught:
            await _client(_FailingHttp(cause), budget).search("q", page_size=20)
        assert caught.value.retryable is False
        assert caught.value.details["key_problem"] == ["KEY_UNSENDABLE"]
        assert budget.used == 0

    @pytest.mark.parametrize(
        "cause",
        [
            httpx.ReadTimeout("read timed out", request=_REQUEST),
            httpx.ReadError("connection reset", request=_REQUEST),
            httpx.RemoteProtocolError("server disconnected", request=_REQUEST),
            TimeoutError(),  # the total deadline
            None,  # no cause chain: cannot prove it was never sent
        ],
    )
    async def test_a_request_that_failed_after_sending_stays_charged(
        self, cause: BaseException | None
    ) -> None:
        budget = DailyRequestBudget(5)
        with pytest.raises(ExternalServiceError):
            await _client(_FailingHttp(cause), budget).search("q", page_size=20)
        assert budget.used == 1

    async def test_a_slow_uplink_sweep_counts_every_billed_request(self) -> None:
        budget = DailyRequestBudget(3)
        client = _client(_FailingHttp(httpx.ReadTimeout("slow", request=_REQUEST)), budget)
        for _ in range(3):
            with pytest.raises(ExternalServiceError):
                await client.search("q", page_size=20)
        with pytest.raises(BlockedByTargetError):  # the cap holds
            await client.search("q", page_size=20)


def _quota_429(unit: str, limit: str) -> dict[str, Any]:
    return {
        "error": {
            "code": 429,
            "message": "Quota exceeded for quota metric 'SearchText requests' of service "
            "'places.googleapis.com' for consumer 'project_number:123456789'.",
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "RATE_LIMIT_EXCEEDED",
                    "domain": "googleapis.com",
                    "metadata": {"quota_unit": unit, "quota_limit": limit},
                }
            ],
        }
    }


class TestPerDayQuota:
    async def test_a_per_day_quota_429_benches_the_provider(self) -> None:
        body = _quota_429("1/d/{project}", "SearchTextRequestsPerDayPerProject")
        with pytest.raises(BlockedByTargetError) as caught:
            await _client(_AnsweringHttp(429, body), DailyRequestBudget(0)).search(
                "q", page_size=20
            )
        assert caught.value.details["quota"] == "per_day"

    async def test_a_quota_failure_violation_naming_a_day_benches_too(self) -> None:
        body = {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [{"quotaId": "SearchTextRequestsPerDayPerProject"}],
                    }
                ],
            }
        }
        with pytest.raises(BlockedByTargetError):
            await _client(_AnsweringHttp(429, body), DailyRequestBudget(0)).search(
                "q", page_size=20
            )

    async def test_a_per_minute_429_stays_retryable_and_refunded(self) -> None:
        budget = DailyRequestBudget(5)
        body = _quota_429("1/min/{project}", "SearchTextRequestsPerMinutePerProject")
        with pytest.raises(RateLimitError) as caught:
            await _client(_AnsweringHttp(429, body), budget).search("q", page_size=20)
        assert caught.value.retryable is True
        assert budget.used == 0


class TestGoogleTextIsNotShown:
    @pytest.mark.parametrize("status", [400, 403, 429, 500])
    async def test_the_message_is_fixed_and_google_text_is_logged(
        self, status: int, caplog: pytest.LogCaptureFixture
    ) -> None:
        secret_text = "Requests from IP 203.0.113.7 for project 123456789 are blocked."
        body = {"error": {"code": status, "message": secret_text, "status": "X"}}
        with caplog.at_level(logging.WARNING), pytest.raises(Exception) as caught:
            await _client(_AnsweringHttp(status, body), DailyRequestBudget(0)).search(
                "q", page_size=20
            )
        assert "203.0.113.7" not in str(caught.value)
        assert "123456789" not in str(caught.value)
        assert any(
            getattr(record, "google_message", "") == secret_text for record in caplog.records
        )


class TestRefundAcrossMidnight:
    async def test_a_refund_after_rollover_does_not_credit_the_new_day(self) -> None:
        today = [date(2026, 12, 16)]
        budget = DailyRequestBudget(5, today=lambda: today[0])

        class _MidnightHttp(_AnsweringHttp):
            async def post_json(
                self, url: str, body: object, *, headers: dict[str, str] | None = None
            ) -> HttpResponse:
                today[0] = date(2026, 12, 17)  # midnight passes while in flight
                budget.take()  # another job's request, charged to the new day
                return await super().post_json(url, body, headers=headers)

        with pytest.raises(RateLimitError):
            await _client(_MidnightHttp(429, {}), budget).search("q", page_size=20)
        assert budget.used == 1  # the new day's request is still counted
