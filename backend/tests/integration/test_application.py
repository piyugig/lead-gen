"""Tests for application startup, the container lifecycle, and CORS.

Step 1's real deliverable is "the backend starts, wires itself correctly, and
shuts down cleanly". These tests assert exactly that, so Step 2 begins from a
foundation that is proven rather than assumed.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.core.constants import API_V1_PREFIX
from app.core.container import Container, build_container
from app.main import create_app
from tests._client import lifespan_client

pytestmark = pytest.mark.integration


class TestLifespan:
    async def test_the_container_is_built_on_startup(self, app: FastAPI) -> None:
        async with app.router.lifespan_context(app):
            container = app.state.container
            assert isinstance(container, Container)
            assert container.uptime_seconds >= 0

    async def test_the_health_service_is_wired_with_every_check(self, app: FastAPI) -> None:
        async with app.router.lifespan_context(app):
            container: Container = app.state.container
            names = [check.name for check in container.health_checks]

            assert names == [
                "configuration",
                "filesystem",
                "database",
                "browser",
                "export_storage",
            ]

    def test_startup_creates_the_runtime_directories(self, settings: Settings) -> None:
        # create_app calls ensure_directories, so simply building the app must
        # leave a usable data/, logs/ and exports/ behind.
        assert not settings.paths.data_dir.exists()

        create_app(settings)

        for directory in settings.paths.all_dirs():
            assert directory.is_dir()


class TestShutdownHooks:
    async def test_hooks_run_in_reverse_order(self, settings: Settings) -> None:
        # LIFO teardown: a resource is always released before whatever it depends
        # on. The browser must close before the container that owns its config.
        container = build_container(settings)
        order: list[str] = []

        async def first() -> None:
            order.append("first")

        async def second() -> None:
            order.append("second")

        container.register_shutdown_hook("first", first)
        container.register_shutdown_hook("second", second)

        await container.shutdown()

        assert order == ["second", "first"]

    async def test_a_failing_hook_does_not_abort_the_others(self, settings: Settings) -> None:
        # A browser that fails to close must not leak the database pool too.
        container = build_container(settings)
        survived: list[str] = []

        async def explodes() -> None:
            raise RuntimeError("teardown failed")

        async def must_still_run() -> None:
            survived.append("ran")

        container.register_shutdown_hook("must_still_run", must_still_run)
        container.register_shutdown_hook("explodes", explodes)

        await container.shutdown()  # must not raise

        assert survived == ["ran"]

    async def test_shutdown_is_idempotent(self, settings: Settings) -> None:
        container = build_container(settings)
        calls: list[str] = []

        async def hook() -> None:
            calls.append("called")

        container.register_shutdown_hook("hook", hook)

        await container.shutdown()
        await container.shutdown()

        assert calls == ["called"]


class TestCors:
    async def test_a_chrome_extension_origin_is_allowed(self, client: httpx.AsyncClient) -> None:
        origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"

        response = await client.options(
            f"{API_V1_PREFIX}/health",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
            },
        )

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin

    async def test_an_arbitrary_website_is_not_allowed(self, client: httpx.AsyncClient) -> None:
        # Without this, any page the user visits could drive their local scraper.
        response = await client.get(
            f"{API_V1_PREFIX}/health",
            headers={"Origin": "https://evil.example.com"},
        )

        assert "access-control-allow-origin" not in response.headers

    async def test_the_request_id_header_is_readable_by_the_extension(
        self, client: httpx.AsyncClient
    ) -> None:
        # Access-Control-Expose-Headers rides on the *actual* response, not the
        # preflight. Without it the extension's JavaScript can see the header on
        # the wire but not read it, and users cannot report the id of a failure.
        response = await client.get(
            f"{API_V1_PREFIX}/health",
            headers={"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop"},
        )

        exposed = response.headers.get("access-control-expose-headers", "")
        assert "X-Request-ID" in exposed


class TestOpenApi:
    async def test_the_docs_are_served_outside_production(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/docs")).status_code == 200

    async def test_the_schema_describes_the_health_endpoint(
        self, client: httpx.AsyncClient
    ) -> None:
        schema = (await client.get("/openapi.json")).json()

        assert f"{API_V1_PREFIX}/health" in schema["paths"]

    async def test_the_docs_are_disabled_in_production(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        # An interactive description of the attack surface is a development
        # convenience, not something to ship.
        monkeypatch.setenv("LG_APP__ENVIRONMENT", "production")
        # The database URL resolves against the project root regardless of the
        # temp path overrides, so pin it to an in-memory database: this test is
        # about the docs, and it must not migrate (or lock) the real data/ file.
        monkeypatch.setenv("LG_DATABASE__URL", "sqlite+aiosqlite:///:memory:")
        from app.core.config import reset_settings_cache

        reset_settings_cache()
        production_settings = Settings()  # type: ignore[call-arg]

        async with lifespan_client(create_app(production_settings)) as production_client:
            assert (await production_client.get("/docs")).status_code == 404
            assert (await production_client.get("/openapi.json")).status_code == 404
