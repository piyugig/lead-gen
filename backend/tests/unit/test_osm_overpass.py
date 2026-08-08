"""Tests for the Overpass query builder and client (Milestone 3, Module A2)."""

from __future__ import annotations

import json

import pytest

from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.modules.scraping.providers.openstreetmap.categories import OsmTag
from app.modules.scraping.providers.openstreetmap.geocode import GeoArea
from app.modules.scraping.providers.openstreetmap.overpass import (
    OverpassClient,
    build_overpass_query,
)

pytestmark = pytest.mark.unit

_AREA = GeoArea(
    lat=26.85, lon=75.80, south=26.8, north=26.9, west=75.7, east=75.9, display_name="Jaipur"
)


class TestBuildQuery:
    def test_a_tag_is_searched_across_node_way_and_relation(self) -> None:
        query = build_overpass_query(
            _AREA, (OsmTag("amenity", "dentist"),), name_query=None, max_elements=500, timeout_s=25
        )
        assert 'node["amenity"="dentist"]' in query
        assert 'way["amenity"="dentist"]' in query
        assert 'relation["amenity"="dentist"]' in query

    def test_the_bounding_box_is_south_west_north_east(self) -> None:
        query = build_overpass_query(
            _AREA, (OsmTag("amenity", "cafe"),), name_query=None, max_elements=500, timeout_s=25
        )
        assert "(26.8000000,75.7000000,26.9000000,75.9000000)" in query

    def test_the_header_and_output_carry_the_caps(self) -> None:
        query = build_overpass_query(
            _AREA, (OsmTag("shop", "bakery"),), name_query=None, max_elements=300, timeout_s=40
        )
        assert query.startswith("[out:json][timeout:40];")
        assert query.rstrip().endswith("out center 300;")

    def test_several_tags_each_get_their_own_selectors(self) -> None:
        query = build_overpass_query(
            _AREA,
            (OsmTag("amenity", "clinic"), OsmTag("amenity", "doctors")),
            name_query=None,
            max_elements=500,
            timeout_s=25,
        )
        assert query.count('node["amenity"="clinic"]') == 1
        assert query.count('node["amenity"="doctors"]') == 1

    def test_the_name_fallback_builds_a_case_insensitive_regex(self) -> None:
        query = build_overpass_query(_AREA, (), name_query="cafe", max_elements=500, timeout_s=25)
        assert '["name"~"cafe",i]' in query

    def test_neither_tags_nor_name_is_an_error(self) -> None:
        with pytest.raises(ValueError):
            build_overpass_query(_AREA, (), name_query=None, max_elements=500, timeout_s=25)


class _FakeHttp(HttpClientPort):
    def __init__(self, text: str) -> None:
        self._text = text
        self.requested_urls: list[str] = []

    async def get(self, url: str) -> HttpResponse:
        self.requested_urls.append(url)
        return HttpResponse(
            url=url, status_code=200, content_type="application/json", text=self._text
        )

    async def aclose(self) -> None:
        return None


class TestOverpassClient:
    async def test_it_returns_the_elements_list(self) -> None:
        payload = json.dumps({"elements": [{"type": "node", "id": 1}, {"type": "way", "id": 2}]})
        http = _FakeHttp(payload)
        elements = await OverpassClient(http, base_url="https://overpass.test/api").fetch_elements(
            "[out:json];"
        )
        assert [e["id"] for e in elements] == [1, 2]

    async def test_it_posts_the_query_as_the_data_parameter(self) -> None:
        http = _FakeHttp('{"elements": []}')
        await OverpassClient(http, base_url="https://overpass.test/api").fetch_elements("QUERY")
        assert http.requested_urls[0].startswith("https://overpass.test/api?data=")

    async def test_a_response_without_elements_is_empty(self) -> None:
        http = _FakeHttp('{"version": 0.6}')
        elements = await OverpassClient(http, base_url="https://overpass.test/api").fetch_elements(
            "Q"
        )
        assert elements == []
