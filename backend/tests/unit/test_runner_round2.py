"""Regression tests for the PR #1 round-2 review fixes in `SearchRunner`.

#2 (a search that got nothing through ended differently by provider order),
#7 (a FAILED job's message claiming partial results were kept) and #12 (a log
line claiming a cancel or recovery close that did not happen).

The fakes and helpers are shared with `test_search_runner`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from app.core.exceptions import (
    AppError,
    BlockedByTargetError,
    CaptchaDetectedError,
    ClientScrapeUnavailableError,
    ExternalServiceError,
)
from app.domain.entities import SearchJob, SearchQuery
from app.domain.enums import JobStatus, SourceType
from app.modules.scraping.runner import SearchRunner
from tests.unit.test_runner_review_fixes import _conditional_runner
from tests.unit.test_search_runner import (
    _drain,
    _FakeJobRepo,
    _FakeLocationRepo,
    _locality,
    _make,
    _origin,
    _PerAreaScraper,
    _query,
)

pytestmark = pytest.mark.unit

_RUNNER_LOGGER = "app.modules.scraping.runner"
_AREAS = ("Jaipur", "Area A, Jaipur")


async def _run(runner: SearchRunner, job_repo: _FakeJobRepo, query: SearchQuery) -> SearchJob:
    runner.start()
    try:
        job = await runner.submit(query)
        return await _drain(job_repo, job.job_id)
    finally:
        await runner.stop()


def _failing(source: SourceType, error: AppError) -> _PerAreaScraper:
    """A provider that fails the same way in every area the sweep visits."""
    return _PerAreaScraper({}, errors=dict.fromkeys(_AREAS, error), source=source)


def _unavailable() -> _PerAreaScraper:
    return _failing(SourceType.GOOGLE_MAPS_CLIENT, ClientScrapeUnavailableError())


async def _outcome(second: _PerAreaScraper, *, client_first: bool, expand: bool) -> SearchJob:
    first = _unavailable()
    providers = (SourceType.GOOGLE_MAPS_CLIENT, second.source)
    if not client_first:
        providers = providers[::-1]
    location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
    runner, job_repo, _, _ = _make(first, second, location_repo=location_repo)
    return await _run(runner, job_repo, _query(expand=expand, providers=providers))


# --- #2: the outcome no longer depends on provider order --------------------
class TestNothingGotThroughIsOrderIndependent:
    @pytest.mark.parametrize("expand", [False, True])
    @pytest.mark.parametrize("client_first", [True, False])
    async def test_an_unclaimed_client_and_a_revoked_key_fail_with_the_walls_code(
        self, client_first: bool, expand: bool
    ) -> None:
        places = _failing(
            SourceType.GOOGLE_PLACES, BlockedByTargetError("Google Places refused the API key.")
        )

        final = await _outcome(places, client_first=client_first, expand=expand)

        assert final.status is JobStatus.FAILED
        assert final.error_code == "BLOCKED_BY_TARGET"
        assert final.leads_found == 0

    @pytest.mark.parametrize("expand", [False, True])
    @pytest.mark.parametrize("client_first", [True, False])
    async def test_an_unclaimed_client_and_a_failing_api_fail_with_the_apis_code(
        self, client_first: bool, expand: bool
    ) -> None:
        places = _failing(SourceType.GOOGLE_PLACES, ExternalServiceError("Places returned 503."))

        final = await _outcome(places, client_first=client_first, expand=expand)

        assert final.status is JobStatus.FAILED
        assert final.error_code == "EXTERNAL_SERVICE_ERROR"
        assert final.error_message is not None and "Places returned 503." in final.error_message

    @pytest.mark.parametrize("expand", [False, True])
    @pytest.mark.parametrize("wall_first", [True, False])
    async def test_a_wall_outranks_a_generic_failure(self, wall_first: bool, expand: bool) -> None:
        places = _failing(SourceType.GOOGLE_PLACES, BlockedByTargetError())
        osm = _failing(SourceType.OPEN_STREET_MAP, ExternalServiceError())
        providers = (SourceType.GOOGLE_PLACES, SourceType.OPEN_STREET_MAP)
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        runner, job_repo, _, _ = _make(places, osm, location_repo=location_repo)

        final = await _run(
            runner,
            job_repo,
            _query(expand=expand, providers=providers if wall_first else providers[::-1]),
        )

        assert final.status is JobStatus.FAILED
        assert final.error_code == "BLOCKED_BY_TARGET"

    @pytest.mark.parametrize("expand", [False, True])
    async def test_an_unclaimed_client_alone_still_ends_partial(self, expand: bool) -> None:
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        runner, job_repo, _, _ = _make(_unavailable(), location_repo=location_repo)

        final = await _run(
            runner,
            job_repo,
            _query(expand=expand, providers=(SourceType.GOOGLE_MAPS_CLIENT,)),
        )

        assert final.status is JobStatus.PARTIAL
        assert final.error_code is None


# --- #7: a FAILED job never claims results were kept ------------------------
class TestFailedMessage:
    @pytest.mark.parametrize("expand", [False, True])
    async def test_a_captcha_before_any_lead_does_not_claim_kept_results(
        self, expand: bool
    ) -> None:
        google = _failing(SourceType.GOOGLE_MAPS, CaptchaDetectedError())
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        runner, job_repo, _, _ = _make(google, location_repo=location_repo)

        final = await _run(runner, job_repo, _query(expand=expand))

        assert final.status is JobStatus.FAILED
        assert final.error_code == "CAPTCHA_DETECTED"
        assert final.error_message is not None
        assert "kept" not in final.error_message.lower()
        assert "before any lead was found" in final.error_message
        assert "CAPTCHA" in final.error_message


# --- #12: logs only claim closes that happened --------------------------------
def _closed_elsewhere(job: SearchJob) -> SearchJob:
    return job.start(datetime.now(UTC)).fail(
        datetime.now(UTC), error_code="JOB_INTERRUPTED", error_message="restart"
    )


class TestCloseLogs:
    async def test_a_cancel_that_lost_the_race_is_not_logged_as_a_cancel(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        runner, job_repo, _ = _conditional_runner()
        job = await runner.submit(_query())
        job_repo.stale[job.job_id] = job
        job_repo.jobs[job.job_id] = _closed_elsewhere(job)
        runner._cancelled.add(job.job_id)

        with caplog.at_level(logging.INFO, logger=_RUNNER_LOGGER):
            await runner._run_job(job.job_id)

        messages = [r.getMessage() for r in caplog.records]
        assert "Job cancelled before it started." not in messages
        assert any("already closed elsewhere" in m for m in messages)

    async def test_a_cancel_that_won_is_logged_as_a_cancel(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        runner, job_repo, _ = _conditional_runner()
        job = await runner.submit(_query())
        runner._cancelled.add(job.job_id)

        with caplog.at_level(logging.INFO, logger=_RUNNER_LOGGER):
            await runner._run_job(job.job_id)

        assert job_repo.jobs[job.job_id].status is JobStatus.CANCELLED
        assert "Job cancelled before it started." in [r.getMessage() for r in caplog.records]

    async def test_recovery_counts_and_logs_only_the_jobs_it_closed(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        runner, job_repo, _ = _conditional_runner()
        raced = await runner.submit(_query())
        closable = await runner.submit(_query())
        job_repo.stale[raced.job_id] = raced  # read PENDING, closed by the old process since
        job_repo.jobs[raced.job_id] = _closed_elsewhere(raced)
        job_repo.stale[closable.job_id] = closable

        with caplog.at_level(logging.INFO, logger=_RUNNER_LOGGER):
            closed = await runner.recover_interrupted()

        assert closed == 1
        assert job_repo.jobs[closable.job_id].status is JobStatus.FAILED
        records = caplog.records
        assert any("already closed elsewhere" in r.getMessage() for r in records)
        summary = [r for r in records if r.getMessage() == "Closed jobs interrupted by a restart."]
        assert len(summary) == 1 and getattr(summary[0], "count", None) == 1

    async def test_recovery_that_closed_nothing_logs_no_summary(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        runner, job_repo, _ = _conditional_runner()
        raced = await runner.submit(_query())
        job_repo.stale[raced.job_id] = raced
        job_repo.jobs[raced.job_id] = _closed_elsewhere(raced)

        with caplog.at_level(logging.INFO, logger=_RUNNER_LOGGER):
            closed = await runner.recover_interrupted()

        assert closed == 0
        assert "Closed jobs interrupted by a restart." not in [
            r.getMessage() for r in caplog.records
        ]
