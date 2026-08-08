"""Integration tests for GET /api/v1/categories (Milestone 2, F1).

Driven through the real app. The catalogue is bundled (no seeding needed), so
these just assert the endpoint's contract: matches, the blank-query page, the
limit, and validation.
"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.integration


class TestCategories:
    async def test_a_prefix_returns_matching_categories(self, client: httpx.AsyncClient) -> None:
        body = (await client.get("/api/v1/categories", params={"q": "den"})).json()
        assert "dentist" in body["categories"]
        assert body["count"] == len(body["categories"])

    async def test_a_blank_query_returns_a_page(self, client: httpx.AsyncClient) -> None:
        body = (await client.get("/api/v1/categories")).json()
        assert body["count"] > 0

    async def test_the_limit_is_respected(self, client: httpx.AsyncClient) -> None:
        body = (await client.get("/api/v1/categories", params={"limit": 3})).json()
        assert body["count"] == 3

    async def test_a_limit_over_the_maximum_is_422(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/categories", params={"limit": 999})
        assert response.status_code == 422
