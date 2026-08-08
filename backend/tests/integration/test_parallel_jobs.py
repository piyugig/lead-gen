"""Several search jobs running at once, end to end (P4.2 (a), module A3).

The fair scheduler (A1) and the resource pools (A2) made parallel jobs possible.
This file proves the **storage layer** survives them, which is the one real risk
the job-fairness design flagged: every running job drives
``lead_enrichment_concurrency`` workers that each ``upsert`` a lead and ``link``
it to the job, plus a progress ticker writing the job row -- so J parallel jobs
multiply SQLite write pressure by J, and SQLite admits one writer at a time.

Why a file database, not the suite-wide ``:memory:`` one
-------------------------------------------------------
An ``:memory:`` database must be served through a single shared connection
(``StaticPool``) or a second connection would see a different, empty database.
One connection means one writer, which means lock contention **cannot happen** --
the exact condition under test would be invisible and this file would pass no
matter how badly the app behaved. A file database uses the normal pool: each
concurrent session gets its own connection, real ``SQLITE_BUSY`` contention is
possible, and WAL plus ``database.busy_timeout_ms`` are what turn that contention
into a short wait instead of an error. (This is the Step 7.2 lesson, applied
deliberately rather than rediscovered.)

Why a lost lead would otherwise be silent
-----------------------------------------
``SearchRunner._enrichment_worker`` deliberately contains a single lead's failure
so one bad website cannot stop the others -- it logs and moves on. A
``database is locked`` error therefore does **not** fail the job: it silently
drops that lead. So asserting "the job completed" proves nothing. The real
assertion is the exact ``leads_found`` count per job, which drops by one for
every lead lost; the log assertion then names the cause when it does.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app.core.config import Settings, reset_settings_cache
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.scraper import ScraperPort
from app.main import create_app

pytestmark = pytest.mark.integration

_TERMINAL = {"completed", "partial", "failed", "cancelled"}

# Three jobs at once, forty leads each. Enough concurrent writers (3 jobs x 5
# enrichment workers + 3 progress tickers + the polling reads) that a missing
# busy timeout shows up, small enough to stay a fast test.
_PARALLEL_JOBS = 3
_LEADS_PER_JOB = 40

_RUNNER_LOGGER = "app.modules.scraping.runner"
_LEAD_FAILURE_MESSAGE = "Failed to enrich/persist a lead"


@pytest.fixture
def app(temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The app on a per-test SQLite *file*, with the job caps opened up.

    Authentication is off in the test config, so every job's owner is ``local``;
    at the shipped ``max_concurrent_jobs_per_owner: 1`` these jobs would run one
    after another and never contend. Raising the per-owner cap here reproduces
    what a multi-tenant deployment does by default (several owners, one slot
    each) without minting tokens -- the scheduler cannot tell the difference, and
    the database certainly cannot.
    """
    db_file = temp_paths["data_dir"] / "parallel_jobs.db"
    monkeypatch.setenv("LG_DATABASE__URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("LG_JOBS__MAX_CONCURRENT_JOBS", str(_PARALLEL_JOBS))
    monkeypatch.setenv("LG_JOBS__MAX_CONCURRENT_JOBS_PER_OWNER", str(_PARALLEL_JOBS))
    # The fake scraper below is browser-free, so this is the pool it draws from;
    # pinned to the job count so the scrape pool never masks the job-level caps.
    monkeypatch.setenv("LG_JOBS__BROWSERLESS_SCRAPE_CONCURRENCY", str(_PARALLEL_JOBS))
    reset_settings_cache()
    return create_app(Settings())  # type: ignore[call-arg]  # every field comes from a settings source


class _SlowFakeScraper(ScraperPort):
    """Yields a fixed set of businesses, pausing so the jobs genuinely overlap.

    The pause is what makes the test meaningful: an instantaneous scraper would
    let each job finish before the next was dispatched, so the writes would be
    sequential and no contention would ever occur.
    """

    def __init__(self, businesses: Sequence[RawBusiness], *, pause_s: float) -> None:
        self._businesses = list(businesses)
        self._pause_s = pause_s

    @property
    def source(self) -> SourceType:
        return SourceType.JUST_DIAL

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        for business in self._businesses:
            await asyncio.sleep(self._pause_s)
            yield business


def _register_fake(app: FastAPI) -> None:
    """Register one scraper whose results every job shares.

    Sharing the result set is deliberate: identical fingerprints send all three
    jobs through the *same* rows of ``leads``, so they contend on the upsert
    itself, not merely on the database file. Two tenants searching the same city
    is also the realistic case.
    """
    businesses = [
        RawBusiness(
            source=SourceType.JUST_DIAL,
            name=f"Shared Biz {i}",
            source_ref=f"jd-shared-{i}",
            city="Jaipur",
        )
        for i in range(_LEADS_PER_JOB)
    ]
    app.state.container.scraper_registry.register(_SlowFakeScraper(businesses, pause_s=0.005))


_BODY = {
    "category": "dentist",
    "location": "Jaipur",
    "providers": ["just_dial"],
    "max_results": _LEADS_PER_JOB,
    # Expansion would consult the (empty) location catalogue and fall back to a
    # single scrape anyway; switching it off keeps this test about writes only.
    "expand": False,
}


async def _poll(client: httpx.AsyncClient, job_id: str, *, tries: int = 400) -> dict[str, Any]:
    """Poll one job to a terminal state, gently enough not to starve the runner."""
    for _ in range(tries):
        body: dict[str, Any] = (await client.get(f"/api/v1/search/{job_id}")).json()
        if body["status"] in _TERMINAL:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish in time.")


class TestBusyTimeout:
    async def test_the_configured_busy_timeout_reaches_every_connection(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        # Without this the config value is decoration: the pragma is installed on
        # a connect event, and a file database opens connections lazily per session.
        configured = app.state.settings.database.busy_timeout_ms

        async with app.state.container.database.session() as session:
            timeout = (await session.execute(text("PRAGMA busy_timeout"))).scalar_one()

        assert timeout == configured

    async def test_the_busy_timeout_is_generous_enough_for_parallel_writers(
        self, app: FastAPI
    ) -> None:
        # A guard on the value itself, not just its delivery. Several jobs now
        # queue behind one writer; the old 5s budget was set when exactly one job
        # ever wrote at a time.
        assert app.state.settings.database.busy_timeout_ms >= 15000


class TestParallelJobs:
    async def test_parallel_jobs_all_finish_without_losing_a_lead(
        self, client: httpx.AsyncClient, app: FastAPI, caplog: pytest.LogCaptureFixture
    ) -> None:
        _register_fake(app)
        caplog.set_level(logging.WARNING, logger=_RUNNER_LOGGER)

        submissions = await asyncio.gather(
            *(client.post("/api/v1/search", json=_BODY) for _ in range(_PARALLEL_JOBS))
        )
        job_ids = [response.json()["job_id"] for response in submissions]
        finals = await asyncio.gather(*(_poll(client, job_id) for job_id in job_ids))

        assert [final["status"] for final in finals] == ["completed"] * _PARALLEL_JOBS
        # The load-bearing assertion: a lock error drops a lead silently, so a
        # short count -- not a failed job -- is how contention would show up.
        assert [final["leads_found"] for final in finals] == [_LEADS_PER_JOB] * _PARALLEL_JOBS
        assert _LEAD_FAILURE_MESSAGE not in caplog.text
        assert "database is locked" not in caplog.text.lower()

    async def test_parallel_jobs_actually_overlap(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        # Guards the test above from silently degrading into a serial run (a
        # future default of max_concurrent_jobs_per_owner=1 would do exactly
        # that), which would leave it asserting nothing about contention.
        _register_fake(app)
        runner = app.state.container.search_runner

        submissions = await asyncio.gather(
            *(client.post("/api/v1/search", json=_BODY) for _ in range(_PARALLEL_JOBS))
        )
        job_ids = [response.json()["job_id"] for response in submissions]

        peak = 0
        for _ in range(400):
            # Reaching into the runner: how many jobs are dispatched right now is
            # internal bookkeeping with no public probe, and inventing one just
            # for a test would widen the runner's API for no production caller.
            peak = max(peak, len(runner._active))
            statuses = await asyncio.gather(
                *(client.get(f"/api/v1/search/{job_id}") for job_id in job_ids)
            )
            if all(response.json()["status"] in _TERMINAL for response in statuses):
                break
            await asyncio.sleep(0.02)

        assert peak > 1, "jobs ran one at a time; the contention test proves nothing"

    async def test_each_parallel_job_keeps_its_own_result_set(
        self, client: httpx.AsyncClient, app: FastAPI
    ) -> None:
        # Leads are shared rows (identical fingerprints), but job_leads links are
        # per job: interleaved writes must not blur one job's results into another's.
        _register_fake(app)

        submissions = await asyncio.gather(
            *(client.post("/api/v1/search", json=_BODY) for _ in range(_PARALLEL_JOBS))
        )
        job_ids = [response.json()["job_id"] for response in submissions]
        await asyncio.gather(*(_poll(client, job_id) for job_id in job_ids))

        for job_id in job_ids:
            results = (await client.get(f"/api/v1/search/{job_id}/results")).json()
            assert len(results["leads"]) == _LEADS_PER_JOB
