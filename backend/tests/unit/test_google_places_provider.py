"""The Google Places API (New) provider: parser, client errors, paging, budget.

Driven by a fake `HttpClientPort` that answers POSTs from a script, so no request
leaves the process and no key is needed.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from datetime import date
from functools import partial
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.common.retry import RetryPolicy
from app.core.config import GooglePlacesSection, Settings
from app.core.container import build_container
from app.core.exceptions import (
    BlockedByTargetError,
    ExternalServiceError,
    NoResultsError,
    RateLimitError,
    ScraperError,
    WebsiteUnreachableError,
)
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.modules.scraping.deduplicator import fingerprint_for
from app.modules.scraping.providers.google_places import (
    DailyRequestBudget,
    GooglePlacesScraper,
    PlacesTextSearchClient,
    parse_place,
)
from app.modules.scraping.providers.google_places.client import FIELD_MASK

pytestmark = pytest.mark.unit


def _place(ref: str, **overrides: Any) -> dict[str, Any]:
    place: dict[str, Any] = {
        "id": ref,
        "displayName": {"text": f"Clinic {ref}", "languageCode": "en"},
        "formattedAddress": "12 MI Road, Jaipur, Rajasthan 302001, India",
        "addressComponents": [
            {"longText": "Jaipur", "shortText": "Jaipur", "types": ["locality", "political"]},
            {"longText": "Rajasthan", "shortText": "RJ", "types": ["administrative_area_level_1"]},
            {"longText": "302001", "shortText": "302001", "types": ["postal_code"]},
            {"longText": "India", "shortText": "IN", "types": ["country", "political"]},
        ],
        "internationalPhoneNumber": "+91 141 234 5678",
        "nationalPhoneNumber": "0141 234 5678",
        "websiteUri": f"https://{ref}.example.in/",
        "rating": 4.6,
        "userRatingCount": 120,
        "googleMapsUri": f"https://maps.google.com/?cid={ref}",
        "location": {"latitude": 26.91, "longitude": 75.79},
        "primaryTypeDisplayName": {"text": "Dentist"},
        "businessStatus": "OPERATIONAL",
    }
    place.update(overrides)
    return place


class _FakeHttp(HttpClientPort):
    """Answers each POST with the next scripted (status, body)."""

    def __init__(self, *answers: tuple[int, Any]) -> None:
        self._answers = list(answers)
        self.requests: list[tuple[str, Any, dict[str, str]]] = []

    async def get(self, url: str) -> HttpResponse:  # pragma: no cover - unused
        raise AssertionError("GET is not used by the Places client")

    async def post_json(
        self, url: str, body: object, *, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        self.requests.append((url, body, dict(headers or {})))
        status, payload = self._answers.pop(0)
        return HttpResponse(
            url=url, status_code=status, content_type="application/json", text=json.dumps(payload)
        )

    async def aclose(self) -> None:
        return None


def _client(http: _FakeHttp, *, budget: DailyRequestBudget | None = None) -> PlacesTextSearchClient:
    return PlacesTextSearchClient(
        http,
        endpoint="https://places.test/v1/places:searchText",
        api_key="test-key",
        language_code="en",
        budget=budget or DailyRequestBudget(0),
    )


def _scraper(http: _FakeHttp, *, max_pages: int = 3) -> GooglePlacesScraper:
    async def no_sleep(_: float) -> None:
        return None

    return GooglePlacesScraper(
        _client(http),
        fingerprint=partial(fingerprint_for, default_country_code="91"),
        retry_policy=RetryPolicy(
            max_attempts=2, base_delay_seconds=0, max_delay_seconds=0, multiplier=1.0, jitter=0
        ),
        max_pages=max_pages,
    )


def _query(max_results: int = 50, country_code: str = "91") -> SearchQuery:
    return SearchQuery(
        category="dentist",
        location="Jaipur",
        max_results=max_results,
        providers=(SourceType.GOOGLE_PLACES,),
        country_code=country_code,
    )


async def _drain(stream: AsyncIterator[RawBusiness]) -> list[RawBusiness]:
    return [business async for business in stream]


class TestParser:
    def test_a_place_becomes_a_raw_business(self) -> None:
        business = parse_place(_place("p1"), category="dentist")

        assert business is not None
        assert business.source is SourceType.GOOGLE_PLACES
        assert business.source_ref == "p1"
        assert business.name == "Clinic p1"
        assert business.category == "Dentist"
        assert business.raw_phone == "+91 141 234 5678"  # international preferred
        assert business.raw_website == "https://p1.example.in/"
        assert (business.city, business.state, business.postal_code, business.country) == (
            "Jaipur",
            "Rajasthan",
            "302001",
            "India",
        )
        assert (business.latitude, business.longitude) == (26.91, 75.79)
        assert (business.rating, business.reviews_count) == (4.6, 120)
        assert business.extra["place_url"] == "https://maps.google.com/?cid=p1"

    def test_the_national_number_is_the_fallback(self) -> None:
        business = parse_place(_place("p1", internationalPhoneNumber=None))
        assert business is not None
        assert business.raw_phone == "0141 234 5678"

    def test_a_nameless_or_closed_place_is_not_a_lead(self) -> None:
        assert parse_place(_place("p1", displayName={})) is None
        assert parse_place(_place("p2", businessStatus="CLOSED_PERMANENTLY")) is None

    def test_missing_optional_fields_stay_empty(self) -> None:
        business = parse_place({"id": "p1", "displayName": {"text": "Bare"}}, category="dentist")
        assert business is not None
        assert business.raw_phone is None
        assert business.raw_website is None
        assert business.category == "dentist"
        assert business.city is None


class TestClient:
    async def test_the_request_carries_key_mask_and_query(self) -> None:
        http = _FakeHttp((200, {"places": [_place("p1")]}))
        page = await _client(http).search("dentist in Jaipur", page_size=20, region_code="IN")

        url, body, headers = http.requests[0]
        assert url == "https://places.test/v1/places:searchText"
        assert body == {
            "textQuery": "dentist in Jaipur",
            "pageSize": 20,
            "languageCode": "en",
            "regionCode": "IN",
        }
        assert headers["X-Goog-Api-Key"] == "test-key"
        assert headers["X-Goog-FieldMask"] == FIELD_MASK
        assert "nextPageToken" in FIELD_MASK.split(",")
        assert len(page.places) == 1
        assert page.next_page_token is None

    @pytest.mark.parametrize(
        ("status", "error"),
        [
            (403, BlockedByTargetError),
            (401, BlockedByTargetError),
            (429, RateLimitError),
            (503, ExternalServiceError),
        ],
    )
    async def test_statuses_map_to_typed_errors(self, status: int, error: type[Exception]) -> None:
        body = {"error": {"code": status, "message": "nope", "status": "X"}}
        with pytest.raises(error) as caught:
            await _client(_FakeHttp((status, body))).search("q", page_size=20)
        assert "nope" not in str(caught.value)  # Google's text is logged, not shown

    async def test_an_invalid_key_sent_as_400_is_still_a_key_wall(self) -> None:
        # What Google really answers for a bad key (verified against the live API).
        body = {
            "error": {
                "code": 400,
                "message": "API key not valid. Please pass a valid API key.",
                "status": "INVALID_ARGUMENT",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "API_KEY_INVALID",
                        "domain": "googleapis.com",
                    }
                ],
            }
        }
        with pytest.raises(BlockedByTargetError, match="refused the API key") as caught:
            await _client(_FakeHttp((400, body))).search("q", page_size=20)
        assert caught.value.details["key_problem"] == ["API_KEY_INVALID"]

    async def test_a_bad_request_is_not_retryable(self) -> None:
        body = {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT"}}
        with pytest.raises(ScraperError) as caught:
            await _client(_FakeHttp((400, body))).search("q", page_size=20)
        assert caught.value.retryable is False


class TestDailyBudget:
    def test_the_cap_refuses_past_the_limit_and_resets_next_day(self) -> None:
        today = [date(2026, 12, 16)]
        budget = DailyRequestBudget(2, today=lambda: today[0])
        budget.take()
        budget.take()
        with pytest.raises(BlockedByTargetError):
            budget.take()
        today[0] = date(2026, 12, 17)
        budget.take()  # a new UTC day
        assert budget.used == 1

    async def test_an_exhausted_budget_sends_no_request(self) -> None:
        http = _FakeHttp()
        budget = DailyRequestBudget(1)
        budget.take()
        with pytest.raises(BlockedByTargetError):
            await _client(http, budget=budget).search("q", page_size=20)
        assert http.requests == []


class TestScraper:
    async def test_it_follows_pages_with_the_same_request(self) -> None:
        http = _FakeHttp(
            (200, {"places": [_place(f"a{i}") for i in range(20)], "nextPageToken": "T2"}),
            (200, {"places": [_place(f"b{i}") for i in range(5)]}),
        )
        businesses = await _drain(_scraper(http).scrape(_query(), job_id="j"))

        assert len(businesses) == 25
        first, second = http.requests[0][1], http.requests[1][1]
        assert second == {**first, "pageToken": "T2"}  # only the token differs
        assert first["regionCode"] == "IN"

    async def test_it_stops_at_max_results_without_another_request(self) -> None:
        http = _FakeHttp(
            (200, {"places": [_place(f"a{i}") for i in range(20)], "nextPageToken": "T2"})
        )
        businesses = await _drain(_scraper(http).scrape(_query(max_results=7), job_id="j"))
        assert len(businesses) == 7
        assert len(http.requests) == 1

    async def test_max_pages_bounds_the_requests(self) -> None:
        page = {"places": [_place("a")], "nextPageToken": "again"}
        http = _FakeHttp((200, page), (200, {**page, "places": [_place("b")]}))
        businesses = await _drain(_scraper(http, max_pages=2).scrape(_query(), job_id="j"))
        assert len(businesses) == 2
        assert len(http.requests) == 2

    async def test_a_transient_error_is_retried(self) -> None:
        http = _FakeHttp((503, {}), (200, {"places": [_place("a")]}))
        businesses = await _drain(_scraper(http).scrape(_query(), job_id="j"))
        assert len(businesses) == 1
        assert len(http.requests) == 2

    async def test_no_places_is_no_results(self) -> None:
        with pytest.raises(NoResultsError):
            await _drain(_scraper(_FakeHttp((200, {}))).scrape(_query(), job_id="j"))

    async def test_the_us_country_code_sets_the_us_region(self) -> None:
        http = _FakeHttp((200, {"places": [_place("a")]}))
        await _drain(_scraper(http).scrape(_query(country_code="1"), job_id="j"))
        assert http.requests[0][1]["regionCode"] == "US"


class TestWiring:
    def test_enabled_without_a_key_fails_at_startup(self) -> None:
        with pytest.raises(ValidationError, match="api_key"):
            GooglePlacesSection(enabled=True, api_key="  ")

    def test_it_is_off_by_default(self, settings: Settings) -> None:
        registry = build_container(settings).scraper_registry
        assert SourceType.GOOGLE_PLACES not in registry

    def test_enabled_registers_a_browser_free_provider(self, settings: Settings) -> None:
        enabled = settings.model_copy(
            update={"google_places": GooglePlacesSection(enabled=True, api_key="k")}
        )
        registry = build_container(enabled).scraper_registry
        scraper = registry.get(SourceType.GOOGLE_PLACES)
        assert isinstance(scraper, GooglePlacesScraper)
        assert scraper.requires_browser is False


class _DownHttp(_FakeHttp):
    """Never reaches Google: every POST fails before an answer (DNS, connect)."""

    async def post_json(
        self, url: str, body: object, *, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        self.requests.append((url, body, dict(headers or {})))
        raise WebsiteUnreachableError(
            "Could not reach places.test.", cause=httpx.ConnectError("DNS lookup failed")
        )


class TestBudgetChargesOnlyAnsweredRequests:
    async def test_a_request_that_never_reached_google_is_refunded(self) -> None:
        budget = DailyRequestBudget(2)
        with pytest.raises(ExternalServiceError):
            await _client(_DownHttp(), budget=budget).search("q", page_size=20)
        assert budget.used == 0

    @pytest.mark.parametrize("status", [429, 500, 503])
    async def test_a_turned_away_request_is_refunded(self, status: int) -> None:
        budget = DailyRequestBudget(2)
        with pytest.raises((RateLimitError, ExternalServiceError)):
            await _client(_FakeHttp((status, {})), budget=budget).search("q", page_size=20)
        assert budget.used == 0

    @pytest.mark.parametrize(("status", "body"), [(200, {"places": []}), (400, {})])
    async def test_an_answered_request_is_charged(self, status: int, body: Any) -> None:
        budget = DailyRequestBudget(2)
        with contextlib.suppress(ScraperError):
            await _client(_FakeHttp((status, body)), budget=budget).search("q", page_size=20)
        assert budget.used == 1

    async def test_an_outage_with_retries_does_not_use_the_day_up(self) -> None:
        # Before: three failed attempts spent three units of the daily cap.
        budget = DailyRequestBudget(3)
        client = _client(_DownHttp(), budget=budget)
        for _ in range(5):
            with pytest.raises(ExternalServiceError):
                await client.search("q", page_size=20)
        assert budget.used == 0

    def test_a_refund_never_goes_below_zero_or_crosses_a_day(self) -> None:
        today = [date(2026, 12, 16)]
        budget = DailyRequestBudget(5, today=lambda: today[0])
        budget.refund(today[0])
        assert budget.used == 0
        yesterday = budget.take()
        today[0] = date(2026, 12, 17)
        budget.take()
        budget.refund(yesterday)  # yesterday's request does not credit today
        assert budget.used == 1


class TestApiKeyHygiene:
    def test_surrounding_whitespace_is_stripped(self) -> None:
        section = GooglePlacesSection(enabled=True, api_key="  AIzaKey123\n")
        assert section.api_key == "AIzaKey123"

    def test_whitespace_inside_the_key_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="whitespace"):
            GooglePlacesSection(enabled=True, api_key="AIza Key")

    @pytest.mark.parametrize(
        "key",
        ["AIzaK\u00e9y", "AIza\u200bKey", "AIza\x00Key", "AIza\x7fKey"],
        ids=["non-ascii", "zero-width-space", "nul", "del"],
    )
    def test_a_key_a_header_cannot_carry_is_refused(self, key: str) -> None:
        # Round 3 R8: such a key used to pass and then fail every request at send
        # time, as a retryable error a sweep kept retrying.
        with pytest.raises(ValidationError, match="printable ASCII"):
            GooglePlacesSection(enabled=True, api_key=key)

    def test_the_default_daily_cap_fits_a_31_day_month_in_the_free_tier(self) -> None:
        assert GooglePlacesSection().max_requests_per_day * 31 <= 1000
