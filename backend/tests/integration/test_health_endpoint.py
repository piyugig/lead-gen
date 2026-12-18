"""End-to-end tests for GET /api/v1/health.

These drive the real application through the real lifespan hook, with a real
container and real filesystem probes. If this file passes, the backend genuinely
starts and genuinely answers.
"""

from __future__ import annotations

import httpx
import pytest

from app.core.config import Settings
from app.core.constants import API_V1_PREFIX, REQUEST_ID_HEADER, RESPONSE_TIME_HEADER

pytestmark = pytest.mark.integration

HEALTH_URL = f"{API_V1_PREFIX}/health"


class TestHealthEndpoint:
    async def test_it_returns_200_when_healthy(self, client: httpx.AsyncClient) -> None:
        response = await client.get(HEALTH_URL)

        assert response.status_code == 200
        assert response.json()["status"] == "healthy"

    async def test_the_payload_matches_the_contract(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        body = (await client.get(HEALTH_URL)).json()

        assert body["version"] == settings.app.version
        assert body["environment"] == "test"
        assert body["uptime_seconds"] >= 0
        assert body["checked_at"].endswith(("Z", "+00:00"))
        assert isinstance(body["components"], list)

    async def test_every_registered_component_is_reported(self, client: httpx.AsyncClient) -> None:
        body = (await client.get(HEALTH_URL)).json()
        names = {component["name"] for component in body["components"]}

        assert names == {"configuration", "filesystem", "database", "browser", "export_storage"}

    async def test_the_browser_probe_reports_idle(self, client: httpx.AsyncClient) -> None:
        # Non-critical and lazy: the browser has not been launched (no scrape has
        # run), so it must report healthy-idle without ever spawning Chromium.
        body = (await client.get(HEALTH_URL)).json()
        browser = next(c for c in body["components"] if c["name"] == "browser")

        assert browser["status"] == "healthy"
        assert browser["metadata"]["state"] == "idle"

    async def test_the_database_probe_reports_healthy(self, client: httpx.AsyncClient) -> None:
        # The in-memory test database is created during startup, so the probe
        # must find it reachable -- proof the engine was wired and opened.
        body = (await client.get(HEALTH_URL)).json()
        database = next(c for c in body["components"] if c["name"] == "database")

        assert database["status"] == "healthy"
        assert database["metadata"]["backend"] == "sqlite+aiosqlite"

    async def test_each_component_carries_a_status_a_detail_and_a_latency(
        self, client: httpx.AsyncClient
    ) -> None:
        for component in (await client.get(HEALTH_URL)).json()["components"]:
            assert component["status"] in {"healthy", "degraded", "unhealthy"}
            assert component["detail"]
            assert component["latency_ms"] >= 0

    async def test_the_filesystem_probe_actually_ran(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        # It reports the paths it probed, which must be the temporary ones -- proof
        # the check read the injected settings rather than a global.
        body = (await client.get(HEALTH_URL)).json()
        filesystem = next(c for c in body["components"] if c["name"] == "filesystem")

        assert filesystem["metadata"]["data_dir"] == str(settings.paths.data_dir)
        assert filesystem["status"] == "healthy"

    async def test_the_probe_leaves_no_files_behind(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        await client.get(HEALTH_URL)

        leftovers = list(settings.paths.data_dir.glob(".healthcheck-*"))
        assert leftovers == []

    async def test_health_is_never_cached(self, client: httpx.AsyncClient) -> None:
        assert (await client.get(HEALTH_URL)).headers["cache-control"] == "no-store"


class TestUnhealthyReporting:
    async def test_a_broken_export_directory_degrades_but_does_not_kill(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        # Replace the export directory with a file, so it exists but cannot be
        # written into. Scraping still works; only export is impaired.
        export_dir = settings.paths.export_dir
        for child in export_dir.iterdir():
            child.unlink()
        export_dir.rmdir()
        export_dir.write_text("not a directory", encoding="utf-8")

        response = await client.get(HEALTH_URL)
        body = response.json()

        # Degraded, not unhealthy: 200, so the extension still lets the user scrape.
        assert response.status_code == 200
        assert body["status"] == "degraded"

        export = next(c for c in body["components"] if c["name"] == "export_storage")
        assert export["status"] == "degraded"
        assert "not a directory" in export["detail"]

    async def test_a_broken_data_directory_reports_unhealthy_with_503(
        self, client: httpx.AsyncClient, settings: Settings
    ) -> None:
        # The data directory is critical: without it there is nowhere to write a
        # lead, so the service cannot do its job and must say so.
        data_dir = settings.paths.data_dir
        for child in sorted(data_dir.rglob("*"), reverse=True):
            if child.is_file():
                child.unlink()
            else:
                child.rmdir()
        data_dir.rmdir()

        response = await client.get(HEALTH_URL)
        body = response.json()

        assert response.status_code == 503
        assert body["status"] == "unhealthy"

        filesystem = next(c for c in body["components"] if c["name"] == "filesystem")
        assert filesystem["status"] == "unhealthy"
        assert "does not exist" in filesystem["detail"]


class TestCorrelation:
    async def test_a_request_id_is_generated_and_returned(self, client: httpx.AsyncClient) -> None:
        response = await client.get(HEALTH_URL)

        request_id = response.headers[REQUEST_ID_HEADER]
        assert len(request_id) == 32

    async def test_a_client_supplied_request_id_is_honoured(
        self, client: httpx.AsyncClient
    ) -> None:
        # Lets a trace be followed from the extension into the backend.
        response = await client.get(HEALTH_URL, headers={REQUEST_ID_HEADER: "trace-me-123"})

        assert response.headers[REQUEST_ID_HEADER] == "trace-me-123"

    async def test_each_request_gets_its_own_id(self, client: httpx.AsyncClient) -> None:
        first = (await client.get(HEALTH_URL)).headers[REQUEST_ID_HEADER]
        second = (await client.get(HEALTH_URL)).headers[REQUEST_ID_HEADER]

        assert first != second

    async def test_the_response_time_is_reported(self, client: httpx.AsyncClient) -> None:
        assert float((await client.get(HEALTH_URL)).headers[RESPONSE_TIME_HEADER]) >= 0.0


class TestLivenessEndpoint:
    async def test_it_answers_200_without_probing_components(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.get(HEALTH_URL + "/live")

        assert response.status_code == 200
        assert response.json() == {"status": "alive"}
        assert response.headers["cache-control"] == "no-store"
