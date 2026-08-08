"""End-to-end test of the OpenStreetMap provider (Milestone 3, Module A3).

Wires the real geocoder, Overpass client, parser and provider together and drives
them through a routing fake `HttpClientPort` that returns canned Nominatim and
Overpass JSON -- so the whole A2+A3 stack is exercised (geocode -> query -> parse
-> dedup -> stream) with no network.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from functools import partial
from urllib.parse import parse_qs, urlparse

import pytest

from app.common.retry import RetryPolicy
from app.core.exceptions import NoResultsError, WebsiteUnreachableError
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.modules.scraping.deduplicator import fingerprint_for
from app.modules.scraping.providers.openstreetmap.geocode import NominatimGeocoder
from app.modules.scraping.providers.openstreetmap.overpass import OverpassClient
from app.modules.scraping.providers.openstreetmap.provider import OpenStreetMapScraper

pytestmark = pytest.mark.integration

_NOMINATIM = "https://nominatim.test"
_OVERPASS = "https://overpass.test/api"

_GEOCODE_HIT = json.dumps(
    [
        {
            "lat": "26.85",
            "lon": "75.80",
            "boundingbox": ["26.8", "26.9", "75.7", "75.9"],
            "display_name": "Jaipur, Rajasthan, India",
        }
    ]
)

_TWO_DENTISTS = json.dumps(
    {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 26.85,
                "lon": 75.80,
                "tags": {
                    "name": "Smile Dental",
                    "phone": "+91 141 234 5678",
                    "website": "https://smile.test",
                    "addr:city": "Jaipur",
                },
            },
            {"type": "node", "id": 2, "lat": 26.86, "lon": 75.81, "tags": {"name": "City Dental"}},
        ]
    }
)


class _RoutingHttp(HttpClientPort):
    """Routes by host: Nominatim vs Overpass, each returning canned JSON.

    `geocode_failures` makes the first N geocode calls raise a transport error, so
    the provider's retry can be exercised end to end.
    """

    def __init__(self, *, geocode_body: str, overpass_body: str, geocode_failures: int = 0) -> None:
        self._geocode_body = geocode_body
        self._overpass_body = overpass_body
        self._geocode_failures = geocode_failures
        self.overpass_queries: list[str] = []

    async def get(self, url: str) -> HttpResponse:
        if url.startswith(_NOMINATIM):
            if self._geocode_failures > 0:
                self._geocode_failures -= 1
                raise WebsiteUnreachableError("transient blip")
            return _json_response(url, self._geocode_body)
        if url.startswith(_OVERPASS):
            self.overpass_queries.append(parse_qs(urlparse(url).query)["data"][0])
            return _json_response(url, self._overpass_body)
        raise AssertionError(f"unexpected URL: {url}")

    async def aclose(self) -> None:
        return None


def _json_response(url: str, text: str) -> HttpResponse:
    return HttpResponse(url=url, status_code=200, content_type="application/json", text=text)


def _provider(http: HttpClientPort, *, policy: RetryPolicy | None = None) -> OpenStreetMapScraper:
    return OpenStreetMapScraper(
        NominatimGeocoder(http, base_url=_NOMINATIM),
        OverpassClient(http, base_url=_OVERPASS),
        fingerprint=partial(fingerprint_for, default_country_code="91"),
        retry_policy=policy or RetryPolicy(max_attempts=1),
        max_elements=500,
        query_timeout_s=25,
    )


def _query(category: str = "dentist", *, max_results: int = 50) -> SearchQuery:
    return SearchQuery(category=category, location="Jaipur 302017", max_results=max_results)


async def _collect(scraper: OpenStreetMapScraper, query: SearchQuery) -> list[RawBusiness]:
    stream: AsyncIterator[RawBusiness] = scraper.scrape(query, job_id="test-job")
    return [business async for business in stream]


class TestResourceDeclaration:
    def test_it_declares_that_it_needs_no_browser(self) -> None:
        # Nominatim and Overpass are plain HTTP, so this provider goes in the runner's
        # wider browser-free pool (M6, P4.2a) -- an OSM search never waits for Chromium.
        http = _RoutingHttp(geocode_body=_GEOCODE_HIT, overpass_body=_TWO_DENTISTS)

        assert _provider(http).requires_browser is False


class TestHappyPath:
    async def test_it_streams_the_parsed_businesses(self) -> None:
        http = _RoutingHttp(geocode_body=_GEOCODE_HIT, overpass_body=_TWO_DENTISTS)
        results = await _collect(_provider(http), _query())

        assert [b.name for b in results] == ["Smile Dental", "City Dental"]
        first = results[0]
        assert first.source is SourceType.OPEN_STREET_MAP
        assert first.raw_phone == "+91 141 234 5678"
        assert first.raw_website == "https://smile.test"
        assert first.source_ref == "node/1"

    async def test_a_mapped_category_becomes_a_tag_filter(self) -> None:
        http = _RoutingHttp(geocode_body=_GEOCODE_HIT, overpass_body=_TWO_DENTISTS)
        await _collect(_provider(http), _query("dentist"))

        assert '["amenity"="dentist"]' in http.overpass_queries[0]

    async def test_an_unmapped_category_falls_back_to_a_name_search(self) -> None:
        http = _RoutingHttp(geocode_body=_GEOCODE_HIT, overpass_body=_TWO_DENTISTS)
        await _collect(_provider(http), _query("astrologer"))

        assert '["name"~"astrologer",i]' in http.overpass_queries[0]

    async def test_it_caps_at_max_results(self) -> None:
        http = _RoutingHttp(geocode_body=_GEOCODE_HIT, overpass_body=_TWO_DENTISTS)
        results = await _collect(_provider(http), _query(max_results=1))

        assert [b.name for b in results] == ["Smile Dental"]


class TestNoResults:
    async def test_an_ungeocodable_location_raises_no_results(self) -> None:
        http = _RoutingHttp(geocode_body="[]", overpass_body=_TWO_DENTISTS)
        with pytest.raises(NoResultsError):
            await _collect(_provider(http), _query())

    async def test_an_empty_overpass_response_raises_no_results(self) -> None:
        http = _RoutingHttp(geocode_body=_GEOCODE_HIT, overpass_body='{"elements": []}')
        with pytest.raises(NoResultsError):
            await _collect(_provider(http), _query())


class TestRetry:
    async def test_a_transient_geocode_failure_is_retried(self) -> None:
        # First geocode call fails; the retry (delay 0) succeeds and the run completes.
        http = _RoutingHttp(
            geocode_body=_GEOCODE_HIT, overpass_body=_TWO_DENTISTS, geocode_failures=1
        )
        policy = RetryPolicy(max_attempts=2, base_delay_seconds=0.0)
        results = await _collect(_provider(http, policy=policy), _query())

        assert [b.name for b in results] == ["Smile Dental", "City Dental"]
