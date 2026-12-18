"""Regression tests for the PR #1 review fixes in `SearchRunner`.

I1 (a cancel surfacing as a provider error), I2 (a single-area job that saved
leads ending FAILED), I7 (a met target reported as incomplete coverage), N2
(unconditional start/recovery writes), N6 (a walled search with nothing in it
reported PARTIAL), N7 (the blocked reason dropped from some messages) and N13
(the `job_id` log extra overwritten by the correlation filter).

The fakes and helpers are shared with `test_search_runner`.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime

import pytest

from app.core.exceptions import (
    BlockedByTargetError,
    CaptchaDetectedError,
    ParseError,
    ScraperError,
)
from app.core.logging_config import CorrelationFilter
from app.domain.entities import RawBusiness, SearchJob, SearchQuery
from app.domain.enums import JobStatus, SourceType
from app.domain.ports.scraper import ScraperPort
from app.modules.scraping.runner import SearchRunner
from tests.unit.test_search_runner import (
    _business,
    _config,
    _drain,
    _FakeJobLeadRepo,
    _FakeJobRepo,
    _FakeLocationRepo,
    _locality,
    _make,
    _origin,
    _PerAreaScraper,
    _query,
)

pytestmark = pytest.mark.unit


class _CancellingScraper(ScraperPort):
    """Streams its leads, then has the job cancelled and fails the way a cancelled
    client task does (the broker's abort surfaces as a plain `ScraperError`)."""

    def __init__(
        self,
        source: SourceType,
        businesses: Sequence[RawBusiness] = (),
    ) -> None:
        self._source = source
        self._businesses = list(businesses)
        self.cancel: Callable[[str], Awaitable[object]] | None = None
        self.calls: list[str] = []

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        self.calls.append(query.location)
        for business in self._businesses:
            yield business
        assert self.cancel is not None
        await self.cancel(job_id)
        raise ScraperError("The search was cancelled.")


async def _run(runner: SearchRunner, job_repo: _FakeJobRepo, query: SearchQuery) -> SearchJob:
    runner.start()
    try:
        job = await runner.submit(query)
        return await _drain(job_repo, job.job_id)
    finally:
        await runner.stop()


# --- I1: a cancel never starts the next provider ---------------------------
class TestCancelSurfacingAsAProviderError:
    @pytest.mark.parametrize("expand", [False, True])
    async def test_the_next_provider_is_not_started_and_the_job_ends_cancelled(
        self, expand: bool
    ) -> None:
        first = _CancellingScraper(SourceType.GOOGLE_MAPS, [_business("g1")])
        places = _PerAreaScraper({"Jaipur": [_business("p1")]}, source=SourceType.GOOGLE_PLACES)
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        runner, job_repo, _, _ = _make(first, places, location_repo=location_repo)
        first.cancel = runner.cancel

        final = await _run(
            runner,
            job_repo,
            _query(expand=expand, providers=(SourceType.GOOGLE_MAPS, SourceType.GOOGLE_PLACES)),
        )

        assert places.calls == []  # no billed Places request after the cancel
        assert final.status is JobStatus.CANCELLED


# --- I2: leads saved means PARTIAL, whatever the provider order -------------
class TestSingleAreaWithSavedLeads:
    @pytest.mark.parametrize("osm_first", [True, False])
    async def test_a_provider_that_streamed_then_failed_ends_partial(self, osm_first: bool) -> None:
        osm = _PerAreaScraper(
            {}, errors={"Jaipur": ParseError()}, source=SourceType.OPEN_STREET_MAP
        )
        google = _PerAreaScraper(
            {"Jaipur": [_business(f"g{i}") for i in range(4)]},
            errors={"Jaipur": CaptchaDetectedError()},
        )
        order = (
            (SourceType.OPEN_STREET_MAP, SourceType.GOOGLE_MAPS)
            if osm_first
            else (SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP)
        )
        runner, job_repo, _, _ = _make(google, osm)

        final = await _run(runner, job_repo, _query(providers=order))

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 4

    async def test_a_lone_provider_failing_after_leads_ends_partial(self) -> None:
        google = _PerAreaScraper(
            {"Jaipur": [_business("g1"), _business("g2")]}, errors={"Jaipur": ParseError()}
        )
        runner, job_repo, _, _ = _make(google)

        final = await _run(runner, job_repo, _query())

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 2

    async def test_a_wall_is_reported_over_a_generic_failure(self) -> None:
        osm = _PerAreaScraper(
            {}, errors={"Jaipur": ParseError()}, source=SourceType.OPEN_STREET_MAP
        )
        google = _PerAreaScraper({}, errors={"Jaipur": BlockedByTargetError()})
        runner, job_repo, _, _ = _make(google, osm)

        final = await _run(
            runner,
            job_repo,
            _query(providers=(SourceType.OPEN_STREET_MAP, SourceType.GOOGLE_MAPS)),
        )

        assert final.status is JobStatus.FAILED
        assert final.error_code == "BLOCKED_BY_TARGET"


# --- N6: a walled search with nothing delivered fails ----------------------
class TestWalledBeforeAnyLead:
    def _revoked(self) -> BlockedByTargetError:
        return BlockedByTargetError("Google Places refused the API key (403 PERMISSION_DENIED)")

    async def test_a_revoked_key_on_a_single_area_search_fails_with_a_code(self) -> None:
        places = _PerAreaScraper(
            {}, errors={"Jaipur": self._revoked()}, source=SourceType.GOOGLE_PLACES
        )
        runner, job_repo, _, _ = _make(places)

        final = await _run(runner, job_repo, _query(providers=(SourceType.GOOGLE_PLACES,)))

        assert final.status is JobStatus.FAILED
        assert final.error_code == "BLOCKED_BY_TARGET"
        assert final.error_message is not None and "API key" in final.error_message

    async def test_a_revoked_key_on_an_expanding_search_fails_with_a_code(self) -> None:
        places = _PerAreaScraper(
            {}, errors={"Jaipur": self._revoked()}, source=SourceType.GOOGLE_PLACES
        )
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        runner, job_repo, _, _ = _make(places, location_repo=location_repo)

        final = await _run(
            runner, job_repo, _query(expand=True, providers=(SourceType.GOOGLE_PLACES,))
        )

        assert final.status is JobStatus.FAILED
        assert final.error_code == "BLOCKED_BY_TARGET"
        assert final.error_message is not None and "google_places" in final.error_message
        assert places.calls == ["Jaipur"]


# --- I7 / N7: a met target completes; the wall is never dropped -------------
class TestExpandingOutcomes:
    def _walled_google(self, location: str = "Jaipur") -> _PerAreaScraper:
        return _PerAreaScraper({}, errors={location: CaptchaDetectedError("Unusual traffic.")})

    async def test_a_met_target_without_an_origin_completes_and_names_the_wall(self) -> None:
        osm = _PerAreaScraper(
            {"Dubai": [_business("m1"), _business("m2")]}, source=SourceType.OPEN_STREET_MAP
        )
        runner, job_repo, _, _ = _make(
            self._walled_google("Dubai"), osm, location_repo=_FakeLocationRepo(origin=None)
        )

        final = await _run(
            runner,
            job_repo,
            _query(
                expand=True,
                max_results=2,
                location="Dubai",
                providers=(SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP),
            ),
        )

        # Dubai has no catalogue origin: before the fix this ended PARTIAL
        # ("coverage incomplete") although the requested 2 leads were found.
        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 2
        assert final.message is not None and "google_maps" in final.message

    async def test_the_area_cap_message_keeps_the_blocked_reason(self) -> None:
        osm = _PerAreaScraper(
            {"Jaipur": [_business("m1")], "Area A, Jaipur": [_business("m2")]},
            source=SourceType.OPEN_STREET_MAP,
        )
        location_repo = _FakeLocationRepo(
            origin=_origin(), nearby=[_locality("Area A"), _locality("Area B")]
        )
        runner, job_repo, _, _ = _make(
            self._walled_google(),
            osm,
            location_repo=location_repo,
            config=_config(max_expansion_areas=1),
        )

        final = await _run(
            runner,
            job_repo,
            _query(expand=True, providers=(SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP)),
        )

        assert final.status is JobStatus.PARTIAL
        assert final.message is not None
        assert "area limit" in final.message
        assert "google_maps: Unusual traffic." in final.message


# --- N2: start and recovery writes are conditional ---------------------------
class _ConditionalJobRepo(_FakeJobRepo):
    """Conditional `transition`, plus stale reads to model another process's write."""

    def __init__(self) -> None:
        super().__init__()
        self.stale: dict[str, SearchJob] = {}

    async def get(self, job_id: str) -> SearchJob | None:
        return self.stale.get(job_id) or self.jobs.get(job_id)

    async def list_unfinished(self) -> Sequence[SearchJob]:
        return list(self.stale.values())

    async def transition(self, job: SearchJob, *, expected: JobStatus) -> bool:
        stored = self.jobs.get(job.job_id)
        if stored is None or stored.status is not expected:
            return False
        self.jobs[job.job_id] = job
        return True


def _conditional_runner() -> tuple[SearchRunner, _ConditionalJobRepo, _PerAreaScraper]:
    job_repo = _ConditionalJobRepo()
    scraper = _PerAreaScraper({"Jaipur": [_business("g1")]})
    runner, *_ = _make(scraper)
    runner._job_repository = job_repo
    return runner, job_repo, scraper


class TestConditionalJobWrites:
    async def test_recovery_does_not_overwrite_a_job_finished_in_the_meantime(self) -> None:
        runner, job_repo, _ = _conditional_runner()
        job = await runner.submit(_query())
        running = job.start(datetime.now(UTC))
        job_repo.stale[job.job_id] = running  # what the new process read
        done = running.complete(datetime.now(UTC), leads_found=9)
        job_repo.jobs[job.job_id] = done  # what the old process wrote since

        await runner.recover_interrupted()

        assert job_repo.jobs[job.job_id] == done

    async def test_a_start_does_not_reopen_a_job_closed_by_recovery(self) -> None:
        runner, job_repo, scraper = _conditional_runner()
        job = await runner.submit(_query())
        job_repo.stale[job.job_id] = job  # read PENDING just before recovery closed it
        closed = job.start(datetime.now(UTC)).fail(
            datetime.now(UTC), error_code="JOB_INTERRUPTED", error_message="restart"
        )
        job_repo.jobs[job.job_id] = closed

        await runner._run_job(job.job_id)

        assert job_repo.jobs[job.job_id] == closed
        assert scraper.calls == []  # the job never ran

    async def test_a_cancel_before_start_does_not_overwrite_a_closed_job(self) -> None:
        runner, job_repo, _ = _conditional_runner()
        job = await runner.submit(_query())
        job_repo.stale[job.job_id] = job
        closed = job.start(datetime.now(UTC)).fail(
            datetime.now(UTC), error_code="JOB_INTERRUPTED", error_message="restart"
        )
        job_repo.jobs[job.job_id] = closed
        runner._cancelled.add(job.job_id)

        await runner._run_job(job.job_id)

        assert job_repo.jobs[job.job_id] == closed


# --- N13: the job id survives the correlation filter ------------------------
class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _BrokenCount(_FakeJobLeadRepo):
    async def count_for_job(self, job_id: str) -> int:
        raise RuntimeError("database is locked")


class TestRecoveryLogsCarryTheJobId:
    async def test_the_stale_job_id_reaches_the_log_record(self) -> None:
        runner, job_repo, _, _ = _make(_PerAreaScraper({}))
        runner._job_lead_repository = _BrokenCount()
        job = await runner.submit(_query())
        handler = _Capture()
        handler.addFilter(CorrelationFilter())
        runner_logger = logging.getLogger("app.modules.scraping.runner")
        runner_logger.addHandler(handler)
        try:
            await runner.recover_interrupted()
        finally:
            runner_logger.removeHandler(handler)

        counted = [r for r in handler.records if "count an interrupted" in r.getMessage()]
        assert counted, "the count failure was not logged"
        assert all(getattr(r, "job_id", None) == job.job_id for r in counted)
        assert job_repo.jobs[job.job_id].status is JobStatus.FAILED
