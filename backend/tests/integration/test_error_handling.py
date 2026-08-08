"""Tests for the error envelope.

The Chrome extension has exactly one error-parsing path, which only works if
*every* failure -- ours, FastAPI's, or an outright crash -- comes back in the
same shape. That invariant is what these tests defend.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.core.constants import API_V1_PREFIX, REQUEST_ID_HEADER
from app.core.exceptions import CaptchaDetectedError, ValidationError
from tests._client import lifespan_client

pytestmark = pytest.mark.integration


@pytest.fixture
def app_with_failing_routes(app: FastAPI) -> FastAPI:
    """Mount routes that fail in each of the ways the handlers must cover."""

    @app.get(f"{API_V1_PREFIX}/_test/domain-error")
    async def domain_error() -> None:
        raise ValidationError(
            "Category must not be empty.",
            details={"field": "category"},
        )

    @app.get(f"{API_V1_PREFIX}/_test/scraper-error")
    async def scraper_error() -> None:
        raise CaptchaDetectedError(details={"provider": "google_maps", "scraped": 46})

    @app.get(f"{API_V1_PREFIX}/_test/crash")
    async def crash() -> None:
        raise RuntimeError("an unexpected bug with a secret in it: hunter2")

    return app


@pytest.fixture
async def failing_client(app_with_failing_routes: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with lifespan_client(app_with_failing_routes) as client:
        yield client


class TestDomainErrors:
    async def test_an_app_error_uses_its_own_status_and_code(
        self, failing_client: httpx.AsyncClient
    ) -> None:
        response = await failing_client.get(f"{API_V1_PREFIX}/_test/domain-error")

        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert error["message"] == "Category must not be empty."
        assert error["details"] == {"field": "category"}
        assert error["retryable"] is False

    async def test_the_error_carries_the_request_id(
        self, failing_client: httpx.AsyncClient
    ) -> None:
        response = await failing_client.get(f"{API_V1_PREFIX}/_test/domain-error")

        assert response.json()["error"]["request_id"] == response.headers[REQUEST_ID_HEADER]

    async def test_a_captcha_is_reported_as_503_and_not_retryable(
        self, failing_client: httpx.AsyncClient
    ) -> None:
        response = await failing_client.get(f"{API_V1_PREFIX}/_test/scraper-error")

        assert response.status_code == 503
        error = response.json()["error"]
        assert error["code"] == "CAPTCHA_DETECTED"
        assert error["retryable"] is False
        assert error["details"]["scraped"] == 46


class TestUnexpectedErrors:
    async def test_a_crash_becomes_a_generic_500(self, failing_client: httpx.AsyncClient) -> None:
        response = await failing_client.get(f"{API_V1_PREFIX}/_test/crash")

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "INTERNAL_ERROR"

    async def test_a_crash_never_leaks_internals_to_the_client(
        self, failing_client: httpx.AsyncClient
    ) -> None:
        # A traceback in the response body is how a local tool becomes an
        # information-disclosure vector.
        body = (await failing_client.get(f"{API_V1_PREFIX}/_test/crash")).text

        assert "hunter2" not in body
        assert "RuntimeError" not in body
        assert "Traceback" not in body

    async def test_a_crash_still_returns_a_request_id_to_quote(
        self, failing_client: httpx.AsyncClient
    ) -> None:
        # This is the whole point: the user cannot see the traceback, but they can
        # give us the id that finds it in the log.
        response = await failing_client.get(f"{API_V1_PREFIX}/_test/crash")

        assert len(response.json()["error"]["request_id"]) > 0


class TestHttpErrors:
    async def test_an_unknown_route_uses_the_same_envelope(self, client: httpx.AsyncClient) -> None:
        response = await client.get(f"{API_V1_PREFIX}/does-not-exist")

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"

    async def test_a_wrong_method_uses_the_same_envelope(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{API_V1_PREFIX}/health")

        assert response.status_code == 405
        assert "error" in response.json()


class TestEnvelopeShape:
    @pytest.mark.parametrize(
        "path",
        ["/_test/domain-error", "/_test/scraper-error", "/_test/crash", "/does-not-exist"],
    )
    async def test_every_failure_has_the_same_top_level_shape(
        self, failing_client: httpx.AsyncClient, path: str
    ) -> None:
        error = (await failing_client.get(f"{API_V1_PREFIX}{path}")).json()["error"]

        assert set(error) <= {"code", "message", "retryable", "details", "request_id"}
        assert {"code", "message", "request_id"} <= set(error)
