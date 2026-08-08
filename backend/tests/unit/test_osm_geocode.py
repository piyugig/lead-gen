"""Tests for the Nominatim geocoder (Milestone 3, Module A2).

Driven with a fake `HttpClientPort` returning canned JSON, so they assert the
geocoder's real behaviour -- URL shape, result parsing, the "no match" path, and
the status-to-error contract -- with no network.
"""

from __future__ import annotations

import json

import pytest

from app.core.exceptions import (
    ExternalServiceError,
    ParseError,
    RateLimitError,
    ScraperError,
    WebsiteUnreachableError,
)
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.modules.scraping.providers.openstreetmap.geocode import GeoArea, NominatimGeocoder

pytestmark = pytest.mark.unit


class _FakeHttp(HttpClientPort):
    def __init__(
        self,
        *,
        text: str = "[]",
        status: int = 200,
        content_type: str = "application/json",
        error: Exception | None = None,
    ) -> None:
        self._text = text
        self._status = status
        self._content_type = content_type
        self._error = error
        self.requested_urls: list[str] = []

    async def get(self, url: str) -> HttpResponse:
        self.requested_urls.append(url)
        if self._error is not None:
            raise self._error
        return HttpResponse(
            url=url, status_code=self._status, content_type=self._content_type, text=self._text
        )

    async def aclose(self) -> None:
        return None


_MATCH = json.dumps(
    [
        {
            "lat": "26.8505",
            "lon": "75.8060",
            "boundingbox": ["26.8000", "26.9000", "75.7000", "75.9000"],
            "display_name": "Malviya Nagar, Jaipur, Rajasthan, India",
        }
    ]
)


def _geocoder(http: _FakeHttp) -> NominatimGeocoder:
    return NominatimGeocoder(http, base_url="https://nominatim.test/")


class TestSuccess:
    async def test_it_returns_a_geo_area_with_the_bounding_box(self) -> None:
        http = _FakeHttp(text=_MATCH)
        area = await _geocoder(http).geocode("Malviya Nagar, Jaipur 302017")

        assert area == GeoArea(
            lat=26.8505,
            lon=75.8060,
            south=26.8,
            north=26.9,
            west=75.7,
            east=75.9,
            display_name="Malviya Nagar, Jaipur, Rajasthan, India",
        )

    async def test_it_requests_the_search_endpoint_with_the_query(self) -> None:
        http = _FakeHttp(text=_MATCH)
        await _geocoder(http).geocode("Jaipur")

        url = http.requested_urls[0]
        assert url.startswith("https://nominatim.test/search?")
        assert "format=jsonv2" in url
        assert "q=Jaipur" in url
        assert "limit=1" in url


class TestNoMatch:
    async def test_an_empty_result_is_none(self) -> None:
        assert await _geocoder(_FakeHttp(text="[]")).geocode("nowhere") is None

    async def test_a_blank_location_makes_no_request(self) -> None:
        http = _FakeHttp(text=_MATCH)
        assert await _geocoder(http).geocode("   ") is None
        assert http.requested_urls == []

    async def test_a_result_without_a_bounding_box_is_none(self) -> None:
        http = _FakeHttp(text=json.dumps([{"lat": "1", "lon": "2"}]))
        assert await _geocoder(http).geocode("somewhere") is None


class TestErrorContract:
    async def test_a_transport_failure_becomes_external_service_error(self) -> None:
        http = _FakeHttp(error=WebsiteUnreachableError("down"))
        with pytest.raises(ExternalServiceError) as exc:
            await _geocoder(http).geocode("Jaipur")
        assert exc.value.retryable is True

    async def test_a_429_becomes_rate_limit_error(self) -> None:
        with pytest.raises(RateLimitError):
            await _geocoder(_FakeHttp(status=429, text="")).geocode("Jaipur")

    async def test_a_500_becomes_external_service_error(self) -> None:
        with pytest.raises(ExternalServiceError):
            await _geocoder(_FakeHttp(status=500, text="")).geocode("Jaipur")

    async def test_a_400_becomes_a_non_retryable_scraper_error(self) -> None:
        with pytest.raises(ScraperError) as exc:
            await _geocoder(_FakeHttp(status=400, text="")).geocode("Jaipur")
        assert exc.value.retryable is False

    async def test_malformed_json_becomes_parse_error(self) -> None:
        with pytest.raises(ParseError):
            await _geocoder(_FakeHttp(text="not json")).geocode("Jaipur")
