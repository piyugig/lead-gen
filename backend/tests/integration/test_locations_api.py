"""Integration tests for the /api/v1/locations endpoints (Milestone 2, F2).

Driven through the real app and container: a few catalogue rows are inserted into
the running app's database, then the pincode lookup and the ranked area
autocomplete are exercised over HTTP, including the validation edges.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from app.infrastructure.db.models import LocationORM

pytestmark = pytest.mark.integration

_ROWS = [
    ("302017", "Malviya Nagar", "Jaipur", "Rajasthan"),
    ("302017", "Malviya Nagar Colony", "Jaipur", "Rajasthan"),
    ("302021", "Vaishali Nagar", "Jaipur", "Rajasthan"),
    ("302001", "Kishangarh Malviya", "Jaipur", "Rajasthan"),
    ("110001", "Connaught Place", "New Delhi", "Delhi"),
    ("110002", "Central Market", "New Delhi", "Delhi"),
    # US (five-digit ZIP) rows, so the country filter and city listing have
    # something to separate from the six-digit India rows.
    ("10001", "Chelsea", "New York", "New York"),
    ("10009", "Central Park", "New York", "New York"),
]


async def _seed(app: FastAPI) -> None:
    factory = app.state.container.database.session_factory
    async with factory() as session, session.begin():
        session.add_all(LocationORM(pincode=p, area=a, district=d, state=s) for p, a, d, s in _ROWS)


class TestPincodeLookup:
    async def test_it_returns_every_area_for_a_pincode(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await _seed(app)
        body = (await client.get("/api/v1/locations/pincode/302017")).json()
        assert body["count"] == 2
        assert {loc["area"] for loc in body["locations"]} == {
            "Malviya Nagar",
            "Malviya Nagar Colony",
        }

    async def test_a_valid_but_unknown_pincode_is_an_empty_200(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await _seed(app)
        response = await client.get("/api/v1/locations/pincode/999999")
        assert response.status_code == 200
        assert response.json() == {"count": 0, "locations": []}

    async def test_a_malformed_pincode_is_422_with_the_envelope(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.get("/api/v1/locations/pincode/abc12")
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


class TestAreaSearch:
    async def test_prefix_matches_rank_first(self, client: httpx.AsyncClient, app: FastAPI) -> None:
        await _seed(app)
        body = (await client.get("/api/v1/locations/search", params={"q": "malviya"})).json()
        assert [loc["area"] for loc in body["locations"]] == [
            "Malviya Nagar",
            "Malviya Nagar Colony",
            "Kishangarh Malviya",
        ]

    async def test_the_limit_is_respected(self, client: httpx.AsyncClient, app: FastAPI) -> None:
        await _seed(app)
        body = (await client.get("/api/v1/locations/search", params={"q": "a", "limit": 2})).json()
        assert body["count"] <= 2

    async def test_a_missing_query_is_422(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/v1/locations/search")).status_code == 422

    async def test_a_limit_over_the_maximum_is_422(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/locations/search", params={"q": "a", "limit": 999})
        assert response.status_code == 422

    async def test_country_us_filters_to_five_digit_rows(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await _seed(app)
        body = (
            await client.get("/api/v1/locations/search", params={"q": "central", "country": "US"})
        ).json()
        assert [loc["area"] for loc in body["locations"]] == ["Central Park"]

    async def test_country_in_filters_to_six_digit_rows(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await _seed(app)
        body = (
            await client.get("/api/v1/locations/search", params={"q": "central", "country": "in"})
        ).json()
        assert [loc["area"] for loc in body["locations"]] == ["Central Market"]


class TestCitySearch:
    async def test_it_returns_one_row_per_distinct_district(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await _seed(app)
        body = (await client.get("/api/v1/locations/cities", params={"q": "new york"})).json()
        assert body["count"] == 1
        assert body["locations"][0]["district"] == "New York"
        assert body["locations"][0]["state"] == "New York"

    async def test_country_filters_the_cities(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await _seed(app)
        body = (
            await client.get("/api/v1/locations/cities", params={"q": "new", "country": "US"})
        ).json()
        assert [loc["district"] for loc in body["locations"]] == ["New York"]

    async def test_a_blank_query_is_allowed(self, client: httpx.AsyncClient, app: FastAPI) -> None:
        await _seed(app)
        response = await client.get("/api/v1/locations/cities", params={"limit": 3})
        assert response.status_code == 200
        assert response.json()["count"] == 3

    async def test_a_limit_over_the_maximum_is_422(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/locations/cities", params={"q": "new", "limit": 999})
        assert response.status_code == 422

    async def test_a_malformed_limit_is_422(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/locations/cities", params={"q": "new", "limit": "abc"})
        assert response.status_code == 422
