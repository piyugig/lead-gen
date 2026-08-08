"""The client-scrape endpoints (Milestone 7, M7.2).

These three routes are unlike every other endpoint in this application: their
request bodies are written by someone other than us. A browser extension we
shipped makes the calls, but anyone holding a valid token can imitate it, so the
handlers must treat the body as hostile and the caller as merely authenticated.

The tests are weighted accordingly -- the happy path is a handful of cases, and
the rest is what happens when the caller is wrong, stale, greedy, or somebody
else. Two policies are asserted here because they cannot be seen anywhere else:

* a client never names its own `source` (that would let it attribute records to
  any provider and poison deduplication, whose strongest key is namespaced by it);
* a client cannot send fields we did not ask for (design decision D3, and since
  2026-08-01 also Chrome Web Store Limited Use policy).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings, reset_settings_cache
from app.domain.client_scrape import ScrapeTask
from app.domain.enums import SourceType
from app.main import create_app

pytestmark = pytest.mark.integration

_BODY = {
    "category": "software company",
    "location": "New York",
    "providers": ["google_maps_client"],
    "max_results": 10,
    "expand": False,
}


@pytest.fixture
def app(temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """An app in client-execution mode, on its own SQLite file.

    A file database because these tests run the background runner concurrently
    with their own polling, exactly as `test_search_api.py` documents.
    """
    db_file = temp_paths["data_dir"] / "client_scrape.db"
    monkeypatch.setenv("LG_DATABASE__URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("LG_CLIENT_SCRAPE__GOOGLE_EXECUTION", "client")
    # Short leases so the "nobody is listening" paths finish inside a test.
    monkeypatch.setenv("LG_CLIENT_SCRAPE__CLAIM_TIMEOUT_S", "3")
    monkeypatch.setenv("LG_CLIENT_SCRAPE__IDLE_TIMEOUT_S", "3")
    reset_settings_cache()
    return create_app(Settings())  # type: ignore[call-arg]  # every field comes from a settings source


async def _submit(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/v1/search", json=_BODY)
    assert response.status_code == 202, response.text
    job_id: str = response.json()["job_id"]
    return job_id


async def _await_task(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    """Poll for work the way the extension will."""
    for _ in range(200):
        response = await client.get(f"/api/v1/search/{job_id}/scrape-task")
        if response.status_code == 200:
            task: dict[str, Any] = response.json()
            return task
        assert response.status_code == 204, response.text
        await asyncio.sleep(0.02)
    raise AssertionError("No scrape task was offered.")


async def _poll_terminal(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    terminal = {"completed", "partial", "failed", "cancelled"}
    for _ in range(400):
        body: dict[str, Any] = (await client.get(f"/api/v1/search/{job_id}")).json()
        if body["status"] in terminal:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError("The job never finished.")


def _record(**overrides: Any) -> dict[str, Any]:
    return {"name": "Acme Software", "source_ref": "gm-1", **overrides}


class TestRegistration:
    async def test_client_execution_replaces_the_server_side_google_provider(
        self, client: httpx.AsyncClient
    ) -> None:
        # Mutually exclusive on purpose: an operator who moved scraping off the
        # server should not be one dropdown selection away from doing it anyway.
        providers = (await client.get("/api/v1/providers")).json()["providers"]

        assert "google_maps_client" in providers
        assert "google_maps" not in providers


class TestTaskHandout:
    async def test_a_running_job_offers_a_task_describing_the_work(
        self, client: httpx.AsyncClient
    ) -> None:
        job_id = await _submit(client)

        task = await _await_task(client, job_id)

        assert task["job_id"] == job_id
        assert task["source"] == "google_maps_client"
        assert task["location"] == "New York"
        assert task["max_results"] == 10

    async def test_the_task_carries_the_selectors_the_client_needs(
        self, client: httpx.AsyncClient
    ) -> None:
        # Design decision D4, end to end: the extension ships the algorithm, the
        # server ships the contract, so a Google redesign never needs a Web Store
        # release. If this payload ever stops carrying selectors, that property is
        # silently gone.
        job_id = await _submit(client)

        instructions = (await _await_task(client, job_id))["instructions"]

        assert instructions["url"].startswith("https://www.google.com/maps/search/")
        assert instructions["card"]
        assert instructions["feed"]
        assert [spec["field"] for spec in instructions["field_map"]][:1] == ["name"]
        assert instructions["signatures"]["captcha"]

    async def test_a_second_ask_gets_204_while_the_first_task_is_out(
        self, client: httpx.AsyncClient
    ) -> None:
        # 204 is an ordinary answer, not an error: the client keeps asking.
        job_id = await _submit(client)
        await _await_task(client, job_id)

        response = await client.get(f"/api/v1/search/{job_id}/scrape-task")

        assert response.status_code == 204

    async def test_asking_for_an_unknown_job_is_404(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/search/does-not-exist/scrape-task")

        assert response.status_code == 404


class TestDelivery:
    async def test_a_delivered_batch_becomes_the_jobs_leads(
        self, client: httpx.AsyncClient
    ) -> None:
        job_id = await _submit(client)
        task = await _await_task(client, job_id)

        batch = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record(), _record(name="Beta Systems", source_ref="gm-2")]},
        )
        complete = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/complete",
            json={"outcome": "ok"},
        )
        final = await _poll_terminal(client, job_id)

        assert batch.status_code == 202
        assert complete.status_code == 204
        assert final["status"] == "completed"
        assert final["leads_found"] == 2

    async def test_the_server_stamps_the_source_the_client_cannot(
        self, client: httpx.AsyncClient
    ) -> None:
        job_id = await _submit(client)
        task = await _await_task(client, job_id)
        await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record()]},
        )
        await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/complete",
            json={"outcome": "ok"},
        )
        await _poll_terminal(client, job_id)

        leads = (await client.get(f"/api/v1/search/{job_id}/results")).json()["leads"]

        assert leads[0]["source"] == "google_maps_client"

    async def test_a_blocked_outcome_finishes_partial_keeping_the_leads(
        self, client: httpx.AsyncClient
    ) -> None:
        job_id = await _submit(client)
        task = await _await_task(client, job_id)
        await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record()]},
        )
        await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/complete",
            json={"outcome": "blocked", "message": "Unusual traffic page."},
        )

        final = await _poll_terminal(client, job_id)

        assert final["status"] == "partial"
        assert final["leads_found"] == 1

    async def test_no_results_completes_rather_than_failing(
        self, client: httpx.AsyncClient
    ) -> None:
        job_id = await _submit(client)
        task = await _await_task(client, job_id)
        await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/complete",
            json={"outcome": "no_results"},
        )

        final = await _poll_terminal(client, job_id)

        assert final["status"] == "completed"
        assert final["leads_found"] == 0


class TestUntrustedInput:
    async def test_an_unknown_field_is_rejected(self, client: httpx.AsyncClient) -> None:
        # Nothing we did not ask for reaches a record about to be persisted.
        job_id = await _submit(client)
        task = await _await_task(client, job_id)

        response = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record(tracking_pixel="https://evil.test/x")]},
        )

        assert response.status_code == 422

    async def test_a_client_supplied_source_is_rejected(self, client: httpx.AsyncClient) -> None:
        # Accepting it would let a caller attribute records to any provider.
        job_id = await _submit(client)
        task = await _await_task(client, job_id)

        response = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record(source="open_street_map")]},
        )

        assert response.status_code == 422

    async def test_a_nameless_record_is_rejected(self, client: httpx.AsyncClient) -> None:
        job_id = await _submit(client)
        task = await _await_task(client, job_id)

        response = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [{"name": ""}]},
        )

        assert response.status_code == 422

    async def test_an_absurdly_long_field_is_rejected(self, client: httpx.AsyncClient) -> None:
        job_id = await _submit(client)
        task = await _await_task(client, job_id)

        response = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record(name="x" * 5000)]},
        )

        assert response.status_code == 422

    async def test_delivering_past_the_record_ceiling_is_rejected(
        self, client: httpx.AsyncClient
    ) -> None:
        # max_results is 10 and the multiplier 3, so the 31st record is refused --
        # the bound that stops a caller streaming without end into the pipeline.
        job_id = await _submit(client)
        task = await _await_task(client, job_id)
        url = f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch"
        many = {"businesses": [_record(source_ref=f"gm-{i}") for i in range(30)]}

        accepted = await client.post(url, json=many)
        refused = await client.post(url, json={"businesses": [_record(source_ref="gm-over")]})

        assert accepted.status_code == 202
        assert refused.status_code == 422

    async def test_an_unknown_task_is_404(self, client: httpx.AsyncClient) -> None:
        # A reopened side panel can hold a stale id; it must be told to stop.
        job_id = await _submit(client)
        await _await_task(client, job_id)

        response = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/not-a-real-task/batch",
            json={"businesses": [_record()]},
        )

        assert response.status_code == 404

    async def test_a_task_belonging_to_another_job_is_404(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        # The task id is real, but not this job's -- results must not cross jobs.
        job_id = await _submit(client)
        await _await_task(client, job_id)
        foreign = ScrapeTask(
            task_id="foreign-task",
            job_id="some-other-job",
            source=SourceType.GOOGLE_MAPS_CLIENT,
            term="x",
            location="y",
            max_results=5,
        )
        await app.state.container.client_scrape_broker.open(foreign)

        response = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/foreign-task/batch",
            json={"businesses": [_record()]},
        )

        assert response.status_code == 404


class TestNoClient:
    async def test_a_job_no_browser_picks_up_finishes_instead_of_hanging(
        self, client: httpx.AsyncClient
    ) -> None:
        # The production failure mode: the user never opened the side panel. The
        # job must end on its own, or it would hold a scheduler slot indefinitely.
        job_id = await _submit(client)

        final = await _poll_terminal(client, job_id)

        assert final["status"] == "partial"
        assert "No browser picked this search up" in (final["message"] or "")


class TestCancellation:
    async def test_cancelling_ends_the_waiting_task_at_once(
        self, client: httpx.AsyncClient
    ) -> None:
        # Without the broker abort on cancel, the job would keep "running" until
        # its lease lapsed -- a cancel the user cannot see taking effect.
        job_id = await _submit(client)
        task = await _await_task(client, job_id)

        await client.delete(f"/api/v1/search/{job_id}")
        final = await _poll_terminal(client, job_id)

        assert final["status"] in {"cancelled", "failed", "partial"}
        # The task is gone, so a client still holding it is told to stop.
        late = await client.post(
            f"/api/v1/search/{job_id}/scrape-task/{task['task_id']}/batch",
            json={"businesses": [_record()]},
        )
        assert late.status_code == 404
