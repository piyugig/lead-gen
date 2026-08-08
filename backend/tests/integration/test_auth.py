"""Integration tests for API authentication enforcement (Milestone 6, P2.2).

Drives the real ASGI app with auth switched on (mock validator) to prove the
`Authorization: Bearer` gate: a protected route needs a valid token, `/health`
stays open, and with auth off every route is open (the local-only default).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi import FastAPI

from app.core.config import Settings, reset_settings_cache
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.scraper import ScraperPort
from app.main import create_app
from tests._client import lifespan_client

pytestmark = pytest.mark.integration

# >= 32 bytes so PyJWT does not warn about a short HMAC key.
_SECRET = "integration-auth-mock-secret-32-bytes!"


@pytest.fixture
def authed_settings(temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings with authentication enabled in mock mode against a known secret."""
    monkeypatch.setenv("LG_AUTH__ENABLED", "true")
    monkeypatch.setenv("LG_AUTH__MODE", "mock")
    monkeypatch.setenv("LG_AUTH__MOCK_SECRET", _SECRET)
    reset_settings_cache()
    return Settings()  # type: ignore[call-arg]


@pytest.fixture
def authed_app(authed_settings: Settings) -> FastAPI:
    return create_app(authed_settings)


@pytest.fixture
async def authed_client(authed_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with lifespan_client(authed_app) as client:
        yield client


def _bearer(*, email: str = "user@nqd.ai", ttl_hours: float = 1.0) -> dict[str, str]:
    now = dt.datetime.now(tz=dt.UTC)
    token = jwt.encode(
        {
            "sub": email,
            "email": email,
            "iat": int(now.timestamp()),
            "exp": int((now + dt.timedelta(hours=ttl_hours)).timestamp()),
        },
        _SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


class TestAuthEnforced:
    async def test_a_protected_route_without_a_token_is_401(
        self, authed_client: httpx.AsyncClient
    ) -> None:
        response = await authed_client.get("/api/v1/providers")
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHENTICATED"

    async def test_a_valid_token_is_accepted(self, authed_client: httpx.AsyncClient) -> None:
        response = await authed_client.get("/api/v1/providers", headers=_bearer())
        assert response.status_code == 200
        assert "providers" in response.json()

    async def test_an_invalid_token_is_401(self, authed_client: httpx.AsyncClient) -> None:
        response = await authed_client.get(
            "/api/v1/providers", headers={"Authorization": "Bearer not-a-real-token"}
        )
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHENTICATED"

    async def test_an_expired_token_is_401(self, authed_client: httpx.AsyncClient) -> None:
        response = await authed_client.get("/api/v1/providers", headers=_bearer(ttl_hours=-1.0))
        assert response.status_code == 401

    async def test_a_non_bearer_scheme_is_401(self, authed_client: httpx.AsyncClient) -> None:
        response = await authed_client.get(
            "/api/v1/providers", headers={"Authorization": "Basic dXNlcjpwYXNz"}
        )
        assert response.status_code == 401

    async def test_health_stays_open_without_a_token(
        self, authed_client: httpx.AsyncClient
    ) -> None:
        response = await authed_client.get("/api/v1/health")
        assert response.status_code == 200


class TestAuthDisabled:
    async def test_routes_are_open_when_auth_is_disabled(self, client: httpx.AsyncClient) -> None:
        # The default `client` fixture runs with auth.enabled=false (the local default).
        response = await client.get("/api/v1/providers")
        assert response.status_code == 200


def _build_settings(monkeypatch: pytest.MonkeyPatch, **extra: str) -> Settings:
    """Auth-enabled mock settings, plus any extra LG_* overrides."""
    monkeypatch.setenv("LG_AUTH__ENABLED", "true")
    monkeypatch.setenv("LG_AUTH__MODE", "mock")
    monkeypatch.setenv("LG_AUTH__MOCK_SECRET", _SECRET)
    for key, value in extra.items():
        monkeypatch.setenv(key, value)
    reset_settings_cache()
    return Settings()  # type: ignore[call-arg]


@pytest.fixture
async def unsubscribed_client(
    temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    settings = _build_settings(monkeypatch, LG_AUTH__MOCK_SUBSCRIPTION_ACTIVE="false")
    async with lifespan_client(create_app(settings)) as client:
        yield client


@pytest.fixture
async def expired_client(
    temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    settings = _build_settings(
        monkeypatch, LG_AUTH__MOCK_SUBSCRIPTION_EXPIRES_AT="2020-01-01T00:00:00Z"
    )
    async with lifespan_client(create_app(settings)) as client:
        yield client


class TestSubscriptionGate:
    async def test_an_authenticated_user_without_a_subscription_is_402(
        self, unsubscribed_client: httpx.AsyncClient
    ) -> None:
        response = await unsubscribed_client.get("/api/v1/providers", headers=_bearer())
        assert response.status_code == 402
        body = response.json()
        assert body["error"]["code"] == "SUBSCRIPTION_REQUIRED"
        assert body["error"]["details"]["reason"] == "inactive"

    async def test_a_lapsed_subscription_is_402_expired(
        self, expired_client: httpx.AsyncClient
    ) -> None:
        response = await expired_client.get("/api/v1/providers", headers=_bearer())
        assert response.status_code == 402
        body = response.json()
        assert body["error"]["code"] == "SUBSCRIPTION_REQUIRED"
        assert body["error"]["details"]["reason"] == "expired"

    async def test_a_missing_token_is_still_401_before_the_subscription_check(
        self, unsubscribed_client: httpx.AsyncClient
    ) -> None:
        response = await unsubscribed_client.get("/api/v1/providers")
        assert response.status_code == 401


class _NoopScraper(ScraperPort):
    """A registered scraper that yields nothing, so a submitted job completes fast."""

    @property
    def source(self) -> SourceType:
        return SourceType.MANUAL

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        return
        yield  # pragma: no cover - makes this an (empty) async generator


async def _submit_and_wait(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    response = await client.post(
        "/api/v1/search",
        headers=headers,
        json={"category": "x", "location": "y", "providers": ["manual"]},
    )
    assert response.status_code == 202, response.text
    job_id = str(response.json()["job_id"])
    for _ in range(80):
        state = (await client.get(f"/api/v1/search/{job_id}", headers=headers)).json()
        if state["status"] in {"completed", "partial", "failed", "cancelled"}:
            break
        await asyncio.sleep(0.05)
    return job_id


class TestTenantIsolation:
    async def test_a_job_is_private_to_its_owner(
        self, authed_app: FastAPI, authed_client: httpx.AsyncClient
    ) -> None:
        authed_app.state.container.scraper_registry.register(_NoopScraper())
        alice = _bearer(email="alice@nqd.ai")
        bob = _bearer(email="bob@nqd.ai")

        job_id = await _submit_and_wait(authed_client, alice)

        # Owner sees it; a different user gets 404 (not 403 -- existence is hidden).
        assert (
            await authed_client.get(f"/api/v1/search/{job_id}", headers=alice)
        ).status_code == 200
        assert (await authed_client.get(f"/api/v1/search/{job_id}", headers=bob)).status_code == 404
        assert (
            await authed_client.get(f"/api/v1/search/{job_id}/results", headers=bob)
        ).status_code == 404

        # The recent-jobs list is scoped per user.
        alice_jobs = (await authed_client.get("/api/v1/search", headers=alice)).json()["jobs"]
        bob_jobs = (await authed_client.get("/api/v1/search", headers=bob)).json()["jobs"]
        assert any(j["job_id"] == job_id for j in alice_jobs)
        assert all(j["job_id"] != job_id for j in bob_jobs)


@pytest.fixture
async def rate_limited_client(
    temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    settings = _build_settings(
        monkeypatch,
        LG_RATE_LIMIT__ENABLED="true",
        LG_RATE_LIMIT__SUBMIT_BURST="2",
        LG_RATE_LIMIT__SUBMIT_PER_MINUTE="1",
    )
    app = create_app(settings)
    async with lifespan_client(app) as client:
        app.state.container.scraper_registry.register(_NoopScraper())
        yield client


class TestSubmitRateLimit:
    async def test_submissions_are_capped_per_user(
        self, rate_limited_client: httpx.AsyncClient
    ) -> None:
        body = {"category": "x", "location": "y", "providers": ["manual"]}
        headers = _bearer(email="rate@nqd.ai")
        codes: list[int] = []
        for _ in range(3):
            response = await rate_limited_client.post("/api/v1/search", headers=headers, json=body)
            codes.append(response.status_code)
        assert codes[0] == 202
        assert codes[1] == 202
        assert codes[2] == 429  # burst of 2 exhausted
