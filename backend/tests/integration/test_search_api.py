"""Integration tests for the /api/v1/search endpoints (Step 5, Module 3).

Driven through the real app (lifespan, container, runner) via the in-process test
client. A fake JustDial scraper is registered into the running container so a
submitted search executes end to end with no browser or network -- its businesses
carry no website, so the real enricher is a no-op.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from openpyxl import load_workbook

from app.core.config import Settings, reset_settings_cache
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.scraper import ScraperPort
from app.main import create_app

pytestmark = pytest.mark.integration

_TERMINAL = {"completed", "partial", "failed", "cancelled"}


@pytest.fixture
def app(temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """Build the app on a per-test SQLite *file*, not the suite-wide in-memory DB.

    Why this one integration file departs from the shared `app`/`client` fixtures
    -----------------------------------------------------------------------------
    The suite-wide test database is ``:memory:`` (config/test.yaml), which the
    engine *must* serve through a single shared connection (``StaticPool``): a
    second connection to an ``:memory:`` database would see a different, empty
    database. Coherent, but serial -- every session funnels through one
    connection. These end-to-end tests run the background ``SearchRunner`` (which
    opens its own enrichment/persist sessions) concurrently with the test's own
    polling reads, and on that one shared connection a poll could occasionally
    stall several seconds behind the runner -- long enough to time out. The
    failure was pure connection contention, not a bug in the app.

    Pointing this file at a real SQLite *file* removes the contention at its root:
    a file database uses the normal connection pool, so each concurrent session
    gets its own connection, and WAL (enabled for file databases in engine.py)
    lets the poller read while the runner writes. The file lives under the test's
    ``tmp_path`` (unique per test, cleaned up by pytest), and its schema is built
    by the same Alembic ``upgrade head`` a real install runs at startup -- so this
    also exercises the durable-database code path end to end.

    Overriding `app` (rather than `client`) is enough: the shared `client` fixture
    in conftest depends on `app`, so it binds to this file-backed app automatically.
    """
    # A relative SQLite URL resolves against the project root, so anchor the file
    # inside the test's temp data dir (which `create_app` will create) explicitly.
    db_file = temp_paths["data_dir"] / "search_api.db"
    monkeypatch.setenv("LG_DATABASE__URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    reset_settings_cache()
    return create_app(Settings())  # type: ignore[call-arg]  # every field comes from a settings source


class _FakeScraper(ScraperPort):
    def __init__(self, businesses: Sequence[RawBusiness]) -> None:
        self._businesses = list(businesses)

    @property
    def source(self) -> SourceType:
        return SourceType.JUST_DIAL

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        for business in self._businesses:
            yield business


def _register_fake(app: FastAPI, count: int = 2) -> None:
    businesses = [
        RawBusiness(source=SourceType.JUST_DIAL, name=f"Biz {i}", source_ref=f"jd-{i}")
        for i in range(count)
    ]
    app.state.container.scraper_registry.register(_FakeScraper(businesses))


# Poll cadence: the job runs on a cooperative background task sharing this test's
# event loop. Polling too tightly (the old 0.02s) starves that worker, so a job
# occasionally could not finish inside the budget -- a test artifact, not a bug
# (the real extension polls every ~2s and never starves it). A gentler 0.05s each
# yields the worker fair scheduling; the wider budget (~15s) absorbs a slow CI box.
async def _poll(client: httpx.AsyncClient, job_id: str, *, tries: int = 300) -> dict[str, Any]:
    for _ in range(tries):
        body: dict[str, Any] = (await client.get(f"/api/v1/search/{job_id}")).json()
        if body["status"] in _TERMINAL:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish in time.")


_BODY = {"category": "dentist", "location": "Jaipur", "providers": ["just_dial"]}

_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_rows(content: bytes) -> list[tuple[Any, ...]]:
    sheet = load_workbook(io.BytesIO(content)).active
    return list(sheet.iter_rows(values_only=True))


class TestSubmit:
    async def test_it_returns_202_with_a_job_id(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app)
        response = await client.post("/api/v1/search", json=_BODY)

        assert response.status_code == 202
        payload = response.json()
        assert payload["status"] == "pending"
        assert payload["job_id"]
        assert response.headers["Location"].endswith(f"/search/{payload['job_id']}")

    async def test_a_submitted_search_runs_to_completion(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app, count=2)
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]

        final = await _poll(client, job_id)

        assert final["status"] == "completed"
        assert final["leads_found"] == 2
        assert final["query"]["category"] == "dentist"
        assert final["query"]["providers"] == ["just_dial"]

    async def test_a_requested_max_results_is_honored_without_a_server_cap(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        # A value far above the configured default must pass through unclamped --
        # there is no server-side ceiling.
        _register_fake(app)
        body = {**_BODY, "max_results": 500}
        job_id = (await client.post("/api/v1/search", json=body)).json()["job_id"]

        status = (await client.get(f"/api/v1/search/{job_id}")).json()

        assert status["query"]["max_results"] == 500

    async def test_an_omitted_max_results_uses_the_configured_default(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app)
        default = app.state.settings.scraping.default_max_results
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]

        status = (await client.get(f"/api/v1/search/{job_id}")).json()

        assert status["query"]["max_results"] == default

    async def test_a_country_code_is_honoured_and_echoed(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app)
        job_id = (await client.post("/api/v1/search", json={**_BODY, "country_code": "1"})).json()[
            "job_id"
        ]

        status = (await client.get(f"/api/v1/search/{job_id}")).json()

        assert status["query"]["country_code"] == "1"

    async def test_an_omitted_country_code_uses_the_configured_default(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app)
        default = app.state.settings.scraping.default_country_code
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]

        status = (await client.get(f"/api/v1/search/{job_id}")).json()

        assert status["query"]["country_code"] == default


class TestValidation:
    async def test_a_blank_category_is_rejected(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/search", json={"category": "", "location": "Jaipur"})
        assert response.status_code == 422

    async def test_an_unknown_provider_string_is_rejected(self, client: httpx.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/search",
            json={"category": "dentist", "location": "Jaipur", "providers": ["bogus"]},
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    async def test_an_unavailable_provider_is_404(self, client: httpx.AsyncClient) -> None:
        # "manual" is a valid source type but has no registered scraper.
        response = await client.post(
            "/api/v1/search",
            json={"category": "dentist", "location": "Jaipur", "providers": ["manual"]},
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "PROVIDER_NOT_FOUND"


class TestReadAndList:
    async def test_polling_an_unknown_job_is_404(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/search/does-not-exist")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "JOB_NOT_FOUND"

    async def test_recent_searches_are_listed(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app)
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]

        listing = (await client.get("/api/v1/search")).json()

        assert any(job["job_id"] == job_id for job in listing["jobs"])


class TestResultsAndExport:
    async def test_results_return_the_jobs_leads(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app, count=2)
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]
        await _poll(client, job_id)

        body = (await client.get(f"/api/v1/search/{job_id}/results")).json()

        assert body["count"] == 2
        assert {lead["source_ref"] for lead in body["leads"]} == {"jd-0", "jd-1"}
        # No paging asked for: the whole job, as callers like the n8n flow expect.
        assert body["total"] == 2
        assert body["offset"] == 0
        assert body["limit"] is None

    async def test_results_can_be_paged(self, client: httpx.AsyncClient, app: FastAPI) -> None:
        _register_fake(app, count=5)
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]
        await _poll(client, job_id)
        url = f"/api/v1/search/{job_id}/results"

        everything = (await client.get(url)).json()
        first = (await client.get(url, params={"limit": 2})).json()
        second = (await client.get(url, params={"limit": 2, "offset": 2})).json()
        tail = (await client.get(url, params={"offset": 4})).json()

        order = [lead["source_ref"] for lead in everything["leads"]]
        assert [lead["source_ref"] for lead in first["leads"]] == order[:2]
        assert [lead["source_ref"] for lead in second["leads"]] == order[2:4]
        assert [lead["source_ref"] for lead in tail["leads"]] == order[4:]
        assert (first["count"], first["total"], first["limit"]) == (2, 5, 2)
        assert (tail["count"], tail["total"], tail["offset"]) == (1, 5, 4)

    @pytest.mark.parametrize(
        "params",
        [{"limit": 0}, {"limit": 1001}, {"offset": -1}, {"offset": 2**31}, {"offset": 2**63}],
    )
    async def test_results_reject_a_bad_page(
        self, client: httpx.AsyncClient, app: FastAPI, params: dict[str, int]
    ) -> None:
        _register_fake(app, count=1)
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]
        await _poll(client, job_id)

        response = await client.get(f"/api/v1/search/{job_id}/results", params=params)

        assert response.status_code == 422

    async def test_export_returns_an_xlsx_download(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app, count=2)
        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]
        await _poll(client, job_id)

        response = await client.get(f"/api/v1/search/{job_id}/export")

        assert response.status_code == 200
        assert response.headers["content-type"].startswith(_XLSX_MEDIA_TYPE)
        assert response.headers["content-disposition"].endswith('.xlsx"')
        rows = _xlsx_rows(response.content)
        assert rows[0][:3] == ("name", "category", "phone")
        assert len(rows) == 3  # header + 2 leads

    async def test_results_for_an_unknown_job_is_404(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/search/nope/results")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "JOB_NOT_FOUND"


class TestProviders:
    async def test_it_lists_the_default_provider(self, client: httpx.AsyncClient) -> None:
        body = (await client.get("/api/v1/providers")).json()
        assert "google_maps" in body["providers"]


class TestEndToEnd:
    async def test_submit_poll_results_export(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        _register_fake(app, count=3)

        job_id = (await client.post("/api/v1/search", json=_BODY)).json()["job_id"]
        final = await _poll(client, job_id)
        assert final["status"] == "completed"
        assert final["leads_found"] == 3

        results = (await client.get(f"/api/v1/search/{job_id}/results")).json()
        assert results["count"] == 3

        export = await client.get(f"/api/v1/search/{job_id}/export")
        assert export.status_code == 200
        assert len(_xlsx_rows(export.content)) == 4  # header + 3 leads
