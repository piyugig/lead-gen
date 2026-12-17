"""Tests for `SearchRunner` -- the async job engine (Step 5, Module 2).

Driven with in-memory fakes for every port and a fake streaming scraper, so they
assert the whole pipeline -- serial execution, incremental upsert + link, the
state machine, cancellation -- with no browser, network, or database.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.core.config import JobsSection
from app.core.exceptions import (
    CaptchaDetectedError,
    JobAlreadyFinishedError,
    JobNotFoundError,
    NoResultsError,
    ParseError,
    ScraperError,
)
from app.domain.client_scrape import ScrapeOutcome
from app.domain.entities import GeoPoint, Lead, Location, RawBusiness, SearchJob, SearchQuery
from app.domain.enums import JobStatus, LeadStatus, SourceType
from app.domain.ports.enricher import EnricherPort
from app.domain.ports.repository import (
    JobLeadRepositoryPort,
    JobRepositoryPort,
    LeadRepositoryPort,
    LocationRepositoryPort,
)
from app.domain.ports.scraper import ScraperPort
from app.domain.value_objects import EmailAddress, Fingerprint
from app.infrastructure.client_scrape import InMemoryClientScrapeBroker
from app.modules.scraping.providers.client import ClientScraper
from app.modules.scraping.registry import ScraperRegistry
from app.modules.scraping.runner import SearchRunner, _RunResult

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 7, 21, 12, 0, 0, tzinfo=UTC)


# --- Fakes -----------------------------------------------------------------
class _FakeJobRepo(JobRepositoryPort):
    def __init__(self) -> None:
        self.jobs: dict[str, SearchJob] = {}

    async def create(self, job: SearchJob) -> None:
        self.jobs[job.job_id] = job

    async def update(self, job: SearchJob) -> None:
        self.jobs[job.job_id] = job

    async def get(self, job_id: str) -> SearchJob | None:
        return self.jobs.get(job_id)

    async def list_recent(self, *, limit: int, owner_id: str | None = None) -> Sequence[SearchJob]:
        return sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)[:limit]

    async def list_unfinished(self) -> Sequence[SearchJob]:
        return [j for j in self.jobs.values() if not j.is_terminal]

    async def update_progress(self, job: SearchJob) -> bool:
        stored = self.jobs.get(job.job_id)
        if stored is None or stored.status is not JobStatus.RUNNING:
            return False
        self.jobs[job.job_id] = job
        return True

    async def finish(self, job: SearchJob) -> bool:
        stored = self.jobs.get(job.job_id)
        if stored is None or stored.status is not JobStatus.RUNNING:
            return False
        self.jobs[job.job_id] = job
        return True


class _FakeLeadRepo(LeadRepositoryPort):
    def __init__(self) -> None:
        self.upserted: list[Lead] = []
        self._next_id = 0

    async def upsert(self, lead: Lead) -> Lead:
        self._next_id += 1
        stored = replace(lead, lead_id=self._next_id, created_at=_NOW, updated_at=_NOW)
        self.upserted.append(stored)
        return stored

    async def get_by_id(self, lead_id: int) -> Lead | None:
        return None

    async def get_by_fingerprint(self, fingerprint: Fingerprint) -> Lead | None:
        return None

    async def list_leads(self, **_kwargs: object) -> Sequence[Lead]:
        return []

    async def count(self, **_kwargs: object) -> int:
        return 0


class _FakeJobLeadRepo(JobLeadRepositoryPort):
    def __init__(self) -> None:
        self.links: list[tuple[str, int]] = []

    async def link(self, job_id: str, lead_id: int) -> None:
        self.links.append((job_id, lead_id))

    async def list_for_job(
        self, job_id: str, *, limit: int | None = None, offset: int = 0
    ) -> Sequence[Lead]:
        return []

    async def count_for_job(self, job_id: str) -> int:
        return sum(1 for linked_job, _ in self.links if linked_job == job_id)


class _FakeLocationRepo(LocationRepositoryPort):
    """A stub catalogue for the expanding runner (M5.2).

    `origin_of` returns the configured origin (or `None` when it cannot be placed),
    and `nearest_areas` serves the configured nearby localities -- already ordered
    nearest-first -- honouring the exclude set, the same-district (city-first)
    filter and the batch limit. The autocomplete/lookup methods are unused by the
    runner now and return empties.
    """

    def __init__(
        self,
        *,
        origin: GeoPoint | None = None,
        nearby: Sequence[Location] = (),
    ) -> None:
        self._origin = origin
        self._nearby = list(nearby)

    async def find_by_pincode(self, pincode: str) -> Sequence[Location]:
        return []

    async def search_areas(
        self, query: str, *, limit: int, country: str | None = None
    ) -> Sequence[Location]:
        return []

    async def list_cities(
        self, query: str, *, limit: int, country: str | None = None
    ) -> Sequence[Location]:
        return []

    async def find_district(
        self, name: str, *, country: str | None = None
    ) -> tuple[str, str] | None:
        return None

    async def list_by_district(self, district: str, state: str) -> Sequence[Location]:
        return []

    async def origin_of(self, location: str, *, country: str | None = None) -> GeoPoint | None:
        return self._origin

    async def nearest_areas(
        self,
        origin: GeoPoint,
        *,
        limit: int,
        exclude: set[str],
        same_district: str | None = None,
        max_radius_km: float | None = None,
        country: str | None = None,
    ) -> Sequence[Location]:
        result: list[Location] = []
        for loc in self._nearby:
            if loc.key in exclude:
                continue
            if same_district is not None and loc.district.casefold() != same_district.casefold():
                continue
            result.append(loc)
            if len(result) >= limit:
                break
        return result

    async def count(self) -> int:
        return len(self._nearby)


class _FakeEnricher(EnricherPort):
    async def enrich(self, lead: Lead) -> Lead:
        return lead.enriched_with([EmailAddress("info@acme.test")])


class _CountingEnricher(EnricherPort):
    """Records how many enrichments overlap, so the global budget can be asserted.

    It yields the event loop while "fetching", which is what lets several
    enrichments overlap when nothing bounds them.
    """

    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0

    async def enrich(self, lead: Lead) -> Lead:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            for _ in range(5):
                await asyncio.sleep(0)
            return lead.enriched_with([EmailAddress("info@acme.test")])
        finally:
            self.active -= 1


class _FakeScraper(ScraperPort):
    def __init__(
        self, businesses: Sequence[RawBusiness], *, error: Exception | None = None
    ) -> None:
        self._businesses = list(businesses)
        self._error = error

    @property
    def source(self) -> SourceType:
        return SourceType.GOOGLE_MAPS

    @property
    def requires_browser(self) -> bool:
        return True

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        for business in self._businesses:
            yield business
        if self._error is not None:
            raise self._error


class _GatedScraper(ScraperPort):
    """Records when each job's scrape starts and holds it open until released.

    Scheduling is about *when* and *how many at once*, so the tests need to observe
    exactly that: `started` is the dispatch order (by the query's location, one per
    job) and `max_active` is the high-water mark of overlapping scrapes.
    """

    def __init__(
        self,
        gate: asyncio.Event,
        *,
        source: SourceType = SourceType.GOOGLE_MAPS,
        requires_browser: bool = True,
    ) -> None:
        self._gate = gate
        self._source = source
        self._requires_browser = requires_browser
        self.started: list[str] = []
        self.active = 0
        self.max_active = 0

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        return self._requires_browser

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        self.started.append(query.location)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await self._gate.wait()
            yield _business(f"{query.location}-1")
        finally:
            self.active -= 1


class _PerAreaScraper(ScraperPort):
    """Yields a different set of businesses per query location, so a multi-area
    sweep can be driven area by area (and made to fail on a chosen area)."""

    def __init__(
        self,
        by_location: Mapping[str, Sequence[RawBusiness]],
        *,
        errors: Mapping[str, Exception] | None = None,
        source: SourceType = SourceType.GOOGLE_MAPS,
    ) -> None:
        self._by_location = {key: list(value) for key, value in by_location.items()}
        self._errors = dict(errors or {})
        self._source = source
        self.calls: list[str] = []  # the order locations were scraped, for city-first checks

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        return self._source is SourceType.GOOGLE_MAPS

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        self.calls.append(query.location)
        for business in self._by_location.get(query.location, []):
            yield business
        error = self._errors.get(query.location)
        if error is not None:
            raise error


# --- Helpers ---------------------------------------------------------------
def _config(
    *,
    max_concurrent_jobs: int = 3,
    max_concurrent_jobs_per_owner: int = 1,
    # Faithful to config/default.yaml: one browser scrape at a time. The scheduling
    # tests deliberately drive a browser-FREE fake so that job-level caps are the
    # only thing bounding overlap; the browser pool is exercised separately.
    browser_scrape_concurrency: int = 1,
    browserless_scrape_concurrency: int = 5,
    global_enrichment_concurrency: int = 10,
    max_area_time_budget_s: float = 1200.0,
    max_expansion_areas: int = 300,
    nearest_batch_size: int = 12,
    max_expansion_radius_km: float = 60.0,
) -> JobsSection:
    # The scheduling defaults mirror config/default.yaml, so the single-owner tests
    # below keep running one job at a time exactly as the runner always did.
    return JobsSection(
        max_concurrent_jobs=max_concurrent_jobs,
        max_concurrent_jobs_per_owner=max_concurrent_jobs_per_owner,
        browser_scrape_concurrency=browser_scrape_concurrency,
        browserless_scrape_concurrency=browserless_scrape_concurrency,
        global_enrichment_concurrency=global_enrichment_concurrency,
        lead_enrichment_concurrency=3,
        enrichment_queue_size=10,
        progress_interval_s=2.0,
        recent_jobs_limit=50,
        max_area_time_budget_s=max_area_time_budget_s,
        max_expansion_areas=max_expansion_areas,
        nearest_batch_size=nearest_batch_size,
        max_expansion_radius_km=max_expansion_radius_km,
    )


def _advancing_clock(*, zeros: int, then: float) -> Callable[[], float]:
    """A monotonic stub: returns 0.0 for the first `zeros` calls, then `then`.

    Lets a test trip the time budget at a precise point in the sweep without
    depending on the exact number of later clock reads.
    """
    count = 0

    def tick() -> float:
        nonlocal count
        count += 1
        return 0.0 if count <= zeros else then

    return tick


def _business(ref: str) -> RawBusiness:
    return RawBusiness(source=SourceType.GOOGLE_MAPS, name=f"Biz {ref}", source_ref=ref)


def _query(
    *,
    expand: bool = False,
    max_results: int = 50,
    location: str = "Jaipur",
    providers: tuple[SourceType, ...] = (SourceType.GOOGLE_MAPS,),
) -> SearchQuery:
    # The helper defaults to expand=False so the many single-area tests stay
    # single-area; the domain default (expand=True) is asserted separately.
    return SearchQuery(
        category="dentist",
        location=location,
        max_results=max_results,
        expand=expand,
        providers=providers,
    )


def _http_query(location: str) -> SearchQuery:
    """A query for the browser-free provider -- used by the scheduling tests."""
    return _query(location=location, providers=(SourceType.OPEN_STREET_MAP,))


def _http_gated(gate: asyncio.Event) -> _GatedScraper:
    """A gated scraper that needs no browser, so only job caps bound its overlap."""
    return _GatedScraper(gate, source=SourceType.OPEN_STREET_MAP, requires_browser=False)


def _make(
    scraper: ScraperPort,
    *scrapers: ScraperPort,
    config: JobsSection | None = None,
    location_repo: LocationRepositoryPort | None = None,
    enricher: EnricherPort | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> tuple[SearchRunner, _FakeJobRepo, _FakeLeadRepo, _FakeJobLeadRepo]:
    job_repo = _FakeJobRepo()
    lead_repo = _FakeLeadRepo()
    job_lead_repo = _FakeJobLeadRepo()
    runner = SearchRunner(
        job_repository=job_repo,
        lead_repository=lead_repo,
        job_lead_repository=job_lead_repo,
        location_repository=location_repo or _FakeLocationRepo(),
        scraper_registry=ScraperRegistry([scraper, *scrapers]),
        enricher=enricher or _FakeEnricher(),
        config=config or _config(),
        default_country_code="91",
        monotonic=monotonic,
    )
    return runner, job_repo, lead_repo, job_lead_repo


async def _settle(turns: int = 50) -> None:
    """Give the event loop plenty of turns without spending wall-clock time.

    Used to prove a *negative*: after the loop has had every chance to dispatch
    more work, the concurrency caps still held.
    """
    for _ in range(turns):
        await asyncio.sleep(0)


async def _wait_for(condition: Callable[[], bool], *, tries: int = 1000) -> None:
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("Condition was never met.")


async def _drain(job_repo: _FakeJobRepo, job_id: str, *, tries: int = 1000) -> SearchJob:
    for _ in range(tries):
        job = job_repo.jobs.get(job_id)
        if job is not None and job.is_terminal:
            return job
        # A real (tiny) sleep, not sleep(0): yielding zero time lets this poll loop
        # monopolise the event loop and starve the cooperative background worker,
        # which under concurrent load could leave the job never finishing in `tries`.
        await asyncio.sleep(0.001)
    raise AssertionError(f"Job {job_id} did not reach a terminal state.")


# --- Tests -----------------------------------------------------------------
class TestHappyPath:
    async def test_a_clean_scrape_completes_with_all_leads(self) -> None:
        runner, job_repo, lead_repo, job_lead_repo = _make(
            _FakeScraper([_business("r1"), _business("r2"), _business("r3")])
        )
        runner.start()
        try:
            job = await runner.submit(_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 3
        assert len(lead_repo.upserted) == 3
        assert all(lead.status is LeadStatus.ENRICHED for lead in lead_repo.upserted)
        assert all(lead.primary_email is not None for lead in lead_repo.upserted)
        assert len(job_lead_repo.links) == 3
        assert {job_id for job_id, _ in job_lead_repo.links} == {job.job_id}

    async def test_a_us_search_parses_national_phones_with_the_query_country(self) -> None:
        # A US national number must become +1..., proving the runner uses the
        # QUERY's country_code (not the India default) when building the lead.
        business = RawBusiness(
            source=SourceType.GOOGLE_MAPS,
            name="NYC IT Co",
            source_ref="us-1",
            raw_phone="(212) 555-1234",
        )
        runner, job_repo, lead_repo, _ = _make(_FakeScraper([business]))
        runner.start()
        try:
            job = await runner.submit(
                SearchQuery(
                    category="IT company",
                    location="New York",
                    max_results=50,
                    country_code="1",
                )
            )
            await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert lead_repo.upserted[0].phone is not None
        assert lead_repo.upserted[0].phone.e164 == "+12125551234"


class TestPartialAndFailure:
    async def test_a_captcha_mid_stream_finishes_partial_keeping_prior_leads(self) -> None:
        runner, job_repo, lead_repo, _ = _make(
            _FakeScraper([_business("r1"), _business("r2")], error=CaptchaDetectedError())
        )
        runner.start()
        try:
            job = await runner.submit(_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 2
        assert len(lead_repo.upserted) == 2

    async def test_a_scraper_error_fails_the_job_with_its_code(self) -> None:
        runner, job_repo, _, _ = _make(_FakeScraper([], error=ParseError()))
        runner.start()
        try:
            job = await runner.submit(_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.FAILED
        assert final.error_code == "PARSE_ERROR"
        assert final.leads_found == 0

    async def test_an_empty_search_completes_with_no_leads(self) -> None:
        runner, job_repo, _, _ = _make(_FakeScraper([], error=NoResultsError()))
        runner.start()
        try:
            job = await runner.submit(_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 0


class TestResilience:
    async def test_an_unbuildable_business_is_skipped(self) -> None:
        # A record with a blank name and no other identity cannot be fingerprinted.
        unbuildable = RawBusiness(source=SourceType.GOOGLE_MAPS, name="")
        runner, job_repo, lead_repo, _ = _make(
            _FakeScraper([_business("r1"), unbuildable, _business("r2")])
        )
        runner.start()
        try:
            job = await runner.submit(_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 2
        assert len(lead_repo.upserted) == 2


class TestCancellation:
    async def test_a_job_cancelled_before_it_runs_finishes_cancelled(self) -> None:
        runner, job_repo, lead_repo, _ = _make(_FakeScraper([_business("r1")]))
        # Worker not started yet: the job sits queued.
        job = await runner.submit(_query())
        await runner.cancel(job.job_id)

        runner.start()
        try:
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.CANCELLED
        assert lead_repo.upserted == []

    async def test_cancelling_an_unknown_job_raises_not_found(self) -> None:
        runner, _, _, _ = _make(_FakeScraper([]))
        with pytest.raises(JobNotFoundError):
            await runner.cancel("nope")

    async def test_cancelling_a_finished_job_raises_conflict(self) -> None:
        runner, job_repo, _, _ = _make(_FakeScraper([_business("r1")]))
        runner.start()
        try:
            job = await runner.submit(_query())
            await _drain(job_repo, job.job_id)
            with pytest.raises(JobAlreadyFinishedError):
                await runner.cancel(job.job_id)
        finally:
            await runner.stop()


class TestFairScheduling:
    """Per-tenant fairness and the concurrency caps (Milestone 6, P4.2a).

    Jobs are submitted *before* `start()` in the ordering tests so the dispatcher
    provably sees the whole backlog on its first pass -- the assertions are then
    about the scheduling policy, not about who won a race to the event loop.
    """

    async def test_two_submitted_jobs_both_complete(self) -> None:
        runner, job_repo, _, _ = _make(_FakeScraper([_business("r1")]))
        runner.start()
        try:
            first = await runner.submit(_query())
            second = await runner.submit(_query())
            final_first = await _drain(job_repo, first.job_id)
            final_second = await _drain(job_repo, second.job_id)
        finally:
            await runner.stop()

        assert final_first.status is JobStatus.COMPLETED
        assert final_second.status is JobStatus.COMPLETED

    async def test_owners_take_turns_instead_of_strict_fifo(self) -> None:
        # The whole point of P4.2a: with one slot, strict FIFO would run alice's
        # entire backlog (a1, a2) before bob's first job. Round-robin puts bob second.
        gate = asyncio.Event()
        gate.set()
        scraper = _http_gated(gate)
        runner, job_repo, _, _ = _make(scraper, config=_config(max_concurrent_jobs=1))
        alice_first = await runner.submit(_http_query("a1"), owner_id="alice")
        alice_second = await runner.submit(_http_query("a2"), owner_id="alice")
        bob = await runner.submit(_http_query("b1"), owner_id="bob")
        runner.start()
        try:
            for job in (alice_first, alice_second, bob):
                await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert scraper.started == ["a1", "b1", "a2"]

    async def test_two_owners_jobs_run_concurrently(self) -> None:
        # Proves the serial worker is really gone: two tenants scrape at the same time.
        gate = asyncio.Event()
        scraper = _http_gated(gate)
        runner, job_repo, _, _ = _make(scraper)
        alice = await runner.submit(_http_query("a1"), owner_id="alice")
        bob = await runner.submit(_http_query("b1"), owner_id="bob")
        runner.start()
        try:
            await _wait_for(lambda: scraper.active == 2)
            gate.set()
            for job in (alice, bob):
                await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert scraper.max_active == 2

    async def test_one_owner_cannot_take_more_than_its_slot(self) -> None:
        # Three jobs, three global slots, but a per-owner cap of one: the other two
        # slots stay free for other tenants rather than being hogged.
        gate = asyncio.Event()
        scraper = _http_gated(gate)
        runner, job_repo, _, _ = _make(scraper, config=_config(max_concurrent_jobs=3))
        jobs = [
            await runner.submit(_http_query(f"a{index}"), owner_id="alice") for index in range(3)
        ]
        runner.start()
        try:
            await _wait_for(lambda: scraper.active == 1)
            await _settle()  # every chance to start more, if the cap were broken

            assert scraper.max_active == 1

            gate.set()
            finals = [await _drain(job_repo, job.job_id) for job in jobs]
        finally:
            await runner.stop()

        assert [job.status for job in finals] == [JobStatus.COMPLETED] * 3

    async def test_the_global_cap_bounds_total_concurrency(self) -> None:
        gate = asyncio.Event()
        scraper = _http_gated(gate)
        runner, job_repo, _, _ = _make(
            scraper, config=_config(max_concurrent_jobs=2, max_concurrent_jobs_per_owner=2)
        )
        jobs = [
            await runner.submit(_http_query(f"a{index}"), owner_id="alice") for index in range(3)
        ]
        runner.start()
        try:
            await _wait_for(lambda: scraper.active == 2)
            await _settle()

            assert scraper.max_active == 2

            gate.set()
            finals = [await _drain(job_repo, job.job_id) for job in jobs]
        finally:
            await runner.stop()

        assert [job.status for job in finals] == [JobStatus.COMPLETED] * 3

    async def test_a_finished_job_releases_its_slot(self) -> None:
        # A leaked slot would silently shrink the pool until nothing ran at all.
        runner, job_repo, _, _ = _make(_FakeScraper([_business("r1")]))
        runner.start()
        try:
            job = await runner.submit(_query())
            await _drain(job_repo, job.job_id)
            await _settle()

            assert runner._active == {}
            assert runner._queued_total() == 0
        finally:
            await runner.stop()

    async def test_stop_cancels_an_in_flight_job(self) -> None:
        gate = asyncio.Event()  # never set: the scrape stays open until shutdown
        scraper = _http_gated(gate)
        runner, job_repo, _, _ = _make(scraper)
        job = await runner.submit(_http_query("a1"), owner_id="alice")
        runner.start()
        await _wait_for(lambda: scraper.active == 1)

        await runner.stop()

        assert scraper.active == 0  # the scrape was torn down, not left dangling
        assert runner._active == {}
        # Shutdown is not a job outcome: the row stays RUNNING, as it did with the
        # single worker. Resuming interrupted jobs is a separate concern.
        assert job_repo.jobs[job.job_id].status is JobStatus.RUNNING


class TestResourceGating:
    """Scrapes are bounded per provider kind, enrichment globally (M6, P4.2a).

    These are about the shared *resources* rather than the queue: the browser and
    the outbound connection are what parallel jobs actually contend over.
    """

    def test_the_slot_pool_follows_the_providers_declaration(self) -> None:
        gate = asyncio.Event()
        browser_scraper = _GatedScraper(gate)
        http_scraper = _http_gated(gate)
        runner, _, _, _ = _make(browser_scraper, http_scraper)

        assert runner._scrape_slot(browser_scraper) is runner._browser_slots
        assert runner._scrape_slot(http_scraper) is runner._browserless_slots

    async def test_browser_scrapes_serialise_even_across_owners(self) -> None:
        # Both jobs get a *job* slot -- the browser pool is what holds the second
        # scrape back, because one Chromium and one IP are what they share.
        gate = asyncio.Event()
        scraper = _GatedScraper(gate)  # requires_browser=True
        runner, job_repo, _, _ = _make(
            scraper, config=_config(max_concurrent_jobs=3, browser_scrape_concurrency=1)
        )
        alice = await runner.submit(_query(location="a1"), owner_id="alice")
        bob = await runner.submit(_query(location="b1"), owner_id="bob")
        runner.start()
        try:
            await _wait_for(lambda: scraper.active == 1)
            await _settle()

            assert scraper.max_active == 1  # the browser pool held the line
            assert len(runner._active) == 2  # ...while both jobs were dispatched

            gate.set()
            finals = [await _drain(job_repo, job.job_id) for job in (alice, bob)]
        finally:
            await runner.stop()

        assert [job.status for job in finals] == [JobStatus.COMPLETED] * 2

    async def test_a_browser_job_does_not_block_a_browser_free_job(self) -> None:
        # The point of separate pools: an OSM search runs immediately even while the
        # single browser slot is occupied by a Google sweep.
        gate = asyncio.Event()
        browser_scraper = _GatedScraper(gate)
        http_scraper = _http_gated(gate)
        runner, job_repo, _, _ = _make(
            browser_scraper,
            http_scraper,
            config=_config(max_concurrent_jobs=3, browser_scrape_concurrency=1),
        )
        alice = await runner.submit(_query(location="a1"), owner_id="alice")
        bob = await runner.submit(_http_query("b1"), owner_id="bob")
        runner.start()
        try:
            await _wait_for(lambda: browser_scraper.active == 1 and http_scraper.active == 1)

            gate.set()
            finals = [await _drain(job_repo, job.job_id) for job in (alice, bob)]
        finally:
            await runner.stop()

        assert [job.status for job in finals] == [JobStatus.COMPLETED] * 2

    async def test_enrichment_is_bounded_across_the_whole_runner(self) -> None:
        # Per-job concurrency is 3 here, but the global budget is 1: without it,
        # parallel jobs would multiply into a small crawler.
        enricher = _CountingEnricher()
        scraper = _FakeScraper([_business(f"r{index}") for index in range(6)])
        runner, job_repo, _, _ = _make(
            scraper, config=_config(global_enrichment_concurrency=1), enricher=enricher
        )
        runner.start()
        try:
            job = await runner.submit(_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 6
        assert enricher.max_active == 1

    async def test_a_wider_budget_lets_enrichment_overlap(self) -> None:
        # The counterpart: the cap is what limits overlap, not the runner's shape.
        enricher = _CountingEnricher()
        scraper = _FakeScraper([_business(f"r{index}") for index in range(6)])
        runner, job_repo, _, _ = _make(
            scraper, config=_config(global_enrichment_concurrency=3), enricher=enricher
        )
        runner.start()
        try:
            job = await runner.submit(_query())
            await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert enricher.max_active > 1


# --- Expanding coverage (Milestone 5) --------------------------------------
def _locality(area: str, *, district: str = "Jaipur", state: str = "Rajasthan") -> Location:
    return Location(pincode="302001", area=area, district=district, state=state)


def _origin(*, district: str = "Jaipur", state: str = "Rajasthan") -> GeoPoint:
    # Coordinates are irrelevant to the fake repo (it serves a pre-ordered list),
    # so any point works; the district drives the city-first (Phase 1) filter.
    return GeoPoint(latitude=26.9, longitude=75.8, district=district, state=state)


class TestExpandingCoverage:
    async def test_it_merges_and_dedups_leads_across_areas(self) -> None:
        # The origin plus two nearby localities; "shared" appears twice, counted once.
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Malviya Nagar"), _locality("Vaishali Nagar")],
        )
        scraper = _PerAreaScraper(
            {
                "Jaipur": [_business("o1")],
                "Malviya Nagar, Jaipur": [_business("m1"), _business("shared")],
                "Vaishali Nagar, Jaipur": [_business("shared"), _business("v1")],
            }
        )
        runner, job_repo, lead_repo, job_lead_repo = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        # Every reachable area searched below the target, cleanly -> COMPLETED.
        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 4  # o1, m1, shared, v1 -- the shared one deduped
        assert len(lead_repo.upserted) == 4
        assert len(job_lead_repo.links) == 4

    async def test_it_stops_as_soon_as_the_target_is_met(self) -> None:
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Area A"), _locality("Area B"), _locality("Area C")],
        )
        scraper = _PerAreaScraper(
            {
                "Jaipur": [_business("o1")],
                "Area A, Jaipur": [_business("a1")],
                "Area B, Jaipur": [_business("b1")],
                "Area C, Jaipur": [_business("c1")],
            }
        )
        runner, job_repo, _, _ = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True, max_results=2))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 2  # origin + one area met the target of 2
        # The later areas were never scraped once the target was reached.
        assert scraper.calls == ["Jaipur", "Area A, Jaipur"]

    async def test_it_searches_the_home_city_before_neighbouring_districts(self) -> None:
        # City-first: a same-district area is scraped before an out-of-district one,
        # even though both are offered as "nearby".
        location_repo = _FakeLocationRepo(
            origin=_origin(district="Jaipur"),
            nearby=[
                _locality("Home Area", district="Jaipur"),
                _locality("Far Area", district="Dausa"),
            ],
        )
        scraper = _PerAreaScraper(
            {
                "Jaipur": [],
                "Home Area, Jaipur": [_business("h1")],
                "Far Area, Dausa": [_business("f1")],
            }
        )
        runner, job_repo, _, _ = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 2
        assert scraper.calls.index("Home Area, Jaipur") < scraper.calls.index("Far Area, Dausa")

    async def test_an_area_error_is_skipped_and_finishes_partial(self) -> None:
        # A single-area ParseError FAILS the job; across a sweep it only skips that area.
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Good Area"), _locality("Bad Area")],
        )
        scraper = _PerAreaScraper(
            {"Jaipur": [], "Good Area, Jaipur": [_business("g1")]},
            errors={"Bad Area, Jaipur": ParseError()},
        )
        runner, job_repo, _, _ = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 1
        assert final.message is not None and "skipped" in final.message

    async def test_it_stops_when_the_time_budget_is_exhausted(self) -> None:
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Area A"), _locality("Area B")],
        )
        scraper = _PerAreaScraper(
            {
                "Jaipur": [],
                "Area A, Jaipur": [_business("a1")],
                "Area B, Jaipur": [_business("b1")],
            }
        )
        # 0.0 for started + the checks up to Area A; then 100s > the 50s budget.
        runner, job_repo, _, _ = _make(
            scraper,
            location_repo=location_repo,
            config=_config(max_area_time_budget_s=50.0),
            monotonic=_advancing_clock(zeros=3, then=100.0),
        )
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 1  # only the first area ran before the budget tripped
        assert final.message is not None and "time budget" in final.message

    async def test_it_stops_at_the_absolute_area_ceiling(self) -> None:
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Area A"), _locality("Area B")],
        )
        scraper = _PerAreaScraper(
            {
                "Jaipur": [],
                "Area A, Jaipur": [_business("a1")],
                "Area B, Jaipur": [_business("b1")],
            }
        )
        runner, job_repo, _, _ = _make(
            scraper, location_repo=location_repo, config=_config(max_expansion_areas=1)
        )
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 1  # one area searched before the ceiling
        assert final.message is not None and "area limit" in final.message

    async def test_it_scrapes_only_the_location_when_the_origin_cannot_be_placed(self) -> None:
        # No origin coordinate -> no expansion; just the requested location is scraped.
        location_repo = _FakeLocationRepo(origin=None, nearby=[_locality("Area A")])
        scraper = _PerAreaScraper({"Jaipur": [_business("o1")]})
        runner, job_repo, _, _ = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 1
        assert scraper.calls == ["Jaipur"]  # the nearby area was never reached

    async def test_a_block_stops_the_sweep_instead_of_trying_every_area(self) -> None:
        # A CAPTCHA is per-IP, not per-area: re-hitting it for each remaining
        # locality only deepens the block, so the sweep must end there.
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Area A"), _locality("Area B"), _locality("Area C")],
        )
        scraper = _PerAreaScraper(
            {"Jaipur": [_business("o1")], "Area A, Jaipur": [_business("a1")]},
            errors={"Area A, Jaipur": CaptchaDetectedError()},
        )
        runner, job_repo, _, _ = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert final.leads_found == 2  # o1 + a1, kept
        assert final.message is not None and "blocked" in final.message
        assert scraper.calls == ["Jaipur", "Area A, Jaipur"]  # B and C never hit

    async def test_a_block_benches_only_that_provider(self) -> None:
        # Google walls in Area A; OpenStreetMap is unaffected and keeps covering
        # every remaining area, while Google is never asked again.
        location_repo = _FakeLocationRepo(
            origin=_origin(),
            nearby=[_locality("Area A"), _locality("Area B"), _locality("Area C")],
        )
        google = _PerAreaScraper(
            {"Jaipur": [_business("g-o")]},
            errors={"Area A, Jaipur": CaptchaDetectedError()},
        )
        osm = _PerAreaScraper(
            {
                "Jaipur": [_business("m-o")],
                "Area A, Jaipur": [_business("m-a")],
                "Area B, Jaipur": [_business("m-b")],
                "Area C, Jaipur": [_business("m-c")],
            },
            source=SourceType.OPEN_STREET_MAP,
        )
        runner, job_repo, _, _ = _make(google, osm, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(
                _query(
                    expand=True,
                    providers=(SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP),
                )
            )
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert google.calls == ["Jaipur", "Area A, Jaipur"]  # benched after the wall
        assert osm.calls == ["Jaipur", "Area A, Jaipur", "Area B, Jaipur", "Area C, Jaipur"]
        assert final.leads_found == 5
        assert final.status is JobStatus.PARTIAL  # coverage was incomplete
        assert final.message is not None and "google_maps" in final.message

    async def _sweep_two_providers(
        self, google: _PerAreaScraper, osm: _PerAreaScraper
    ) -> SearchJob:
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        runner, job_repo, _, _ = _make(google, osm, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(
                _query(
                    expand=True,
                    providers=(SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP),
                )
            )
            return await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

    async def test_an_empty_first_provider_does_not_skip_the_next(self) -> None:
        google = _PerAreaScraper(
            {"Jaipur": [_business("g-o")]},
            errors={"Area A, Jaipur": NoResultsError()},
        )
        osm = _PerAreaScraper(
            {"Jaipur": [_business("m-o")], "Area A, Jaipur": [_business("m-a")]},
            source=SourceType.OPEN_STREET_MAP,
        )
        final = await self._sweep_two_providers(google, osm)

        assert osm.calls == ["Jaipur", "Area A, Jaipur"]
        assert final.leads_found == 3  # m-a kept from the area Google found empty
        assert final.status is JobStatus.COMPLETED  # empty is not a failure

    async def test_a_rejected_first_provider_does_not_skip_the_next(self) -> None:
        bad_request = ScraperError("Google Places rejected the request (400).")
        bad_request.retryable = False
        google = _PerAreaScraper(
            {"Jaipur": [_business("g-o")]}, errors={"Area A, Jaipur": bad_request}
        )
        osm = _PerAreaScraper(
            {"Jaipur": [_business("m-o")], "Area A, Jaipur": [_business("m-a")]},
            source=SourceType.OPEN_STREET_MAP,
        )
        final = await self._sweep_two_providers(google, osm)

        assert osm.calls == ["Jaipur", "Area A, Jaipur"]
        assert final.leads_found == 3
        assert final.status is JobStatus.PARTIAL  # the failed search left a gap
        assert final.message is not None and "1 provider searches failed" in final.message

    async def test_an_area_where_every_provider_fails_is_skipped(self) -> None:
        google = _PerAreaScraper(
            {"Jaipur": [_business("g-o")]}, errors={"Area A, Jaipur": ParseError()}
        )
        osm = _PerAreaScraper(
            {"Jaipur": [_business("m-o")]},
            errors={"Area A, Jaipur": ParseError()},
            source=SourceType.OPEN_STREET_MAP,
        )
        final = await self._sweep_two_providers(google, osm)

        assert final.leads_found == 2
        assert final.status is JobStatus.PARTIAL
        assert final.message is not None and "1 localities were skipped" in final.message

    async def _single_area_two_providers(
        self, google: _PerAreaScraper, osm: _PerAreaScraper
    ) -> SearchJob:
        runner, job_repo, _, _ = _make(google, osm)
        runner.start()
        try:
            job = await runner.submit(
                _query(expand=False, providers=(SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP))
            )
            return await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

    async def test_single_area_an_empty_first_provider_does_not_skip_the_next(self) -> None:
        # The B1 scenario: Google finds nothing, OSM must still run.
        google = _PerAreaScraper({}, errors={"Jaipur": NoResultsError()})
        osm = _PerAreaScraper(
            {"Jaipur": [_business("m1"), _business("m2")]}, source=SourceType.OPEN_STREET_MAP
        )
        final = await self._single_area_two_providers(google, osm)

        assert osm.calls == ["Jaipur"]
        assert final.leads_found == 2
        assert final.status is JobStatus.COMPLETED

    async def test_single_area_a_failed_first_provider_ends_partial_with_the_others_leads(
        self,
    ) -> None:
        google = _PerAreaScraper({}, errors={"Jaipur": ParseError("stale selectors")})
        osm = _PerAreaScraper({"Jaipur": [_business("m1")]}, source=SourceType.OPEN_STREET_MAP)
        final = await self._single_area_two_providers(google, osm)

        assert final.leads_found == 1
        assert final.status is JobStatus.PARTIAL
        assert final.message is not None and "google_maps" in final.message

    async def test_single_area_a_walled_first_provider_does_not_skip_the_next(self) -> None:
        google = _PerAreaScraper(
            {"Jaipur": [_business("g1")]}, errors={"Jaipur": CaptchaDetectedError()}
        )
        osm = _PerAreaScraper({"Jaipur": [_business("m1")]}, source=SourceType.OPEN_STREET_MAP)
        final = await self._single_area_two_providers(google, osm)

        assert osm.calls == ["Jaipur"]
        assert final.leads_found == 2
        assert final.status is JobStatus.PARTIAL

    async def test_single_area_every_provider_empty_is_completed_with_none(self) -> None:
        google = _PerAreaScraper({}, errors={"Jaipur": NoResultsError()})
        osm = _PerAreaScraper(
            {}, errors={"Jaipur": NoResultsError()}, source=SourceType.OPEN_STREET_MAP
        )
        final = await self._single_area_two_providers(google, osm)

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 0

    async def test_single_area_every_provider_failing_fails_the_job(self) -> None:
        google = _PerAreaScraper({}, errors={"Jaipur": ParseError()})
        osm = _PerAreaScraper(
            {}, errors={"Jaipur": ParseError()}, source=SourceType.OPEN_STREET_MAP
        )
        final = await self._single_area_two_providers(google, osm)

        assert osm.calls == ["Jaipur"]
        assert final.status is JobStatus.FAILED

    async def test_an_area_stops_mid_stream_once_the_target_is_met(self) -> None:
        # Target 3: the origin gives 1; Area A's stream is cut after its 2nd new
        # lead rather than drained to the end.
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        scraper = _PerAreaScraper(
            {
                "Jaipur": [_business("o1")],
                "Area A, Jaipur": [_business(f"a{i}") for i in range(1, 6)],
            }
        )
        asked: list[int] = []
        original = scraper.scrape

        async def recording(query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
            asked.append(query.max_results)
            async for business in original(query, job_id=job_id):
                yield business

        scraper.scrape = recording  # type: ignore[method-assign]
        runner, job_repo, _, _ = _make(scraper, location_repo=location_repo)
        runner.start()
        try:
            job = await runner.submit(_query(expand=True, max_results=3))
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 3  # not 6: the area did not overshoot the target
        assert asked == [3, 3]  # full count per area (overlap); the stream is cut instead

    async def test_a_job_cancelled_before_it_runs_does_not_expand(self) -> None:
        location_repo = _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])
        scraper = _PerAreaScraper(
            {"Jaipur": [_business("o1")], "Area A, Jaipur": [_business("a1")]}
        )
        runner, job_repo, lead_repo, _ = _make(scraper, location_repo=location_repo)
        job = await runner.submit(_query(expand=True))
        await runner.cancel(job.job_id)

        runner.start()
        try:
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.CANCELLED
        assert lead_repo.upserted == []
        assert scraper.calls == []  # cancelled before it ran: nothing scraped


class TestClientExecutedScrape:
    """A whole job driven by a client that scrapes elsewhere (Milestone 7, M7.1).

    This is the exit criterion for M7.1: the runner must complete a search whose
    fetching happened in a browser it knows nothing about, using the same state
    machine, the same enrichment and the same persistence as a server-side scrape.
    The "client" here is the test itself, calling the broker exactly as the
    extension's HTTP endpoints will in M7.2.
    """

    @staticmethod
    def _client_setup() -> tuple[InMemoryClientScrapeBroker, ClientScraper]:
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = ClientScraper(
            source=SourceType.GOOGLE_MAPS_CLIENT,
            broker=broker,
            instructions=lambda query: {"term": query.term},
        )
        return broker, scraper

    @staticmethod
    def _client_query() -> SearchQuery:
        return _query(providers=(SourceType.GOOGLE_MAPS_CLIENT,))

    @staticmethod
    async def _claim(broker: InMemoryClientScrapeBroker, job_id: str) -> str:
        for _ in range(1000):
            task = await broker.claim(job_id)
            if task is not None:
                return task.task_id
            await asyncio.sleep(0.001)
        raise AssertionError("The runner never published a scrape task.")

    async def test_a_job_completes_from_leads_the_client_delivered(self) -> None:
        broker, scraper = self._client_setup()
        runner, job_repo, lead_repo, job_lead_repo = _make(scraper)
        runner.start()
        try:
            job = await runner.submit(self._client_query())
            task_id = await self._claim(broker, job.job_id)
            await broker.deliver(
                task_id,
                [
                    RawBusiness(
                        source=SourceType.GOOGLE_MAPS_CLIENT, name="Client Biz", source_ref="c1"
                    )
                ],
            )
            await broker.finish(task_id, ScrapeOutcome.OK)
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 1
        # The pipeline downstream of the scraper ran unchanged: built, enriched,
        # persisted and linked to the job.
        assert [lead.name for lead in lead_repo.upserted] == ["Client Biz"]
        assert len(job_lead_repo.links) == 1

    async def test_the_task_carries_what_the_client_needs(self) -> None:
        broker, scraper = self._client_setup()
        runner, job_repo, _, _ = _make(scraper)
        runner.start()
        try:
            job = await runner.submit(self._client_query())
            task = None
            for _ in range(1000):
                task = await broker.claim(job.job_id)
                if task is not None:
                    break
                await asyncio.sleep(0.001)
            assert task is not None
            assert task.job_id == job.job_id
            assert task.location == "Jaipur"
            assert task.instructions["term"] == job.query.term
            await broker.finish(task.task_id, ScrapeOutcome.OK)
            await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

    async def test_a_blocked_client_finishes_partial_keeping_its_leads(self) -> None:
        broker, scraper = self._client_setup()
        runner, job_repo, lead_repo, _ = _make(scraper)
        runner.start()
        try:
            job = await runner.submit(self._client_query())
            task_id = await self._claim(broker, job.job_id)
            await broker.deliver(
                task_id,
                [RawBusiness(source=SourceType.GOOGLE_MAPS_CLIENT, name="Kept", source_ref="k1")],
            )
            await broker.finish(task_id, ScrapeOutcome.BLOCKED, "Unusual traffic page.")
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert [lead.name for lead in lead_repo.upserted] == ["Kept"]

    async def test_an_empty_client_scrape_completes_rather_than_failing(self) -> None:
        broker, scraper = self._client_setup()
        runner, job_repo, _, _ = _make(scraper)
        runner.start()
        try:
            job = await runner.submit(self._client_query())
            task_id = await self._claim(broker, job.job_id)
            await broker.finish(task_id, ScrapeOutcome.NO_RESULTS)
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.COMPLETED
        assert final.leads_found == 0

    async def test_a_client_that_never_arrives_ends_the_job_instead_of_hanging(self) -> None:
        # The failure mode that matters most in production: the user never opened
        # the panel. The job must finish on its own -- a job waiting forever would
        # hold a scheduler slot for the life of the process.
        broker = InMemoryClientScrapeBroker(claim_timeout_s=0.05, idle_timeout_s=0.05)
        scraper = ClientScraper(
            source=SourceType.GOOGLE_MAPS_CLIENT,
            broker=broker,
            instructions=lambda query: {},
        )
        runner, job_repo, _, _ = _make(scraper)
        runner.start()
        try:
            job = await runner.submit(self._client_query())
            final = await _drain(job_repo, job.job_id)
        finally:
            await runner.stop()

        assert final.status is JobStatus.PARTIAL
        assert "No browser picked this search up" in (final.message or "")

    async def test_a_client_scrape_does_not_hold_the_server_browser_slot(self) -> None:
        # Client scrapes wait on a human's browser, sometimes for minutes. If they
        # took the single server browser slot, one waiting client would stall every
        # server-side Google search on the box.
        broker, client_scraper = self._client_setup()
        gate = asyncio.Event()
        gate.set()
        server_scraper = _GatedScraper(gate)  # requires_browser=True
        runner, job_repo, _, _ = _make(
            client_scraper,
            server_scraper,
            config=_config(max_concurrent_jobs=2, max_concurrent_jobs_per_owner=2),
        )
        runner.start()
        try:
            waiting = await runner.submit(self._client_query())
            await self._claim(broker, waiting.job_id)  # claimed, then deliberately silent
            server_job = await runner.submit(_query())
            final_server = await _drain(job_repo, server_job.job_id)

            assert final_server.status is JobStatus.COMPLETED, (
                "a server-side scrape queued behind a waiting client scrape"
            )
            await runner.cancel(waiting.job_id)
            await broker.abort(waiting.job_id)
            await _drain(job_repo, waiting.job_id)
        finally:
            await runner.stop()


class TestRestartRecovery:
    async def test_jobs_left_unfinished_by_a_previous_process_are_closed(self) -> None:
        scraper = _PerAreaScraper({})
        runner, job_repo, _, _ = _make(scraper)
        pending = await runner.submit(_query())
        running = await runner.submit(_query())
        with_leads = await runner.submit(_query())
        now = datetime.now(UTC)
        job_repo.jobs[running.job_id] = running.start(now)
        job_repo.jobs[with_leads.job_id] = with_leads.start(now).report_progress(4)

        closed = await runner.recover_interrupted()

        assert closed == 3
        assert job_repo.jobs[pending.job_id].status is JobStatus.FAILED
        assert job_repo.jobs[pending.job_id].error_code == "JOB_INTERRUPTED"
        assert job_repo.jobs[running.job_id].status is JobStatus.FAILED
        kept = job_repo.jobs[with_leads.job_id]
        assert kept.status is JobStatus.PARTIAL  # its 4 stored leads are real
        assert kept.leads_found == 4
        assert await runner.recover_interrupted() == 0  # idempotent

    async def test_a_late_progress_tick_cannot_reopen_a_closed_job(self) -> None:
        # Rolling deploy: the new process closed the job, then the old process's
        # progress ticker fires. The conditional write must leave it closed.
        scraper = _PerAreaScraper({})
        runner, job_repo, _, _ = _make(scraper)
        job = await runner.submit(_query())
        running = job.start(datetime.now(UTC))
        job_repo.jobs[job.job_id] = running
        await runner.recover_interrupted()

        wrote = await job_repo.update_progress(running.report_progress(7))

        assert wrote is False
        assert job_repo.jobs[job.job_id].status is JobStatus.FAILED

    @pytest.mark.parametrize(("ticked", "linked"), [(0, 5), (2, 5), (6, 5)])
    async def test_recovery_counts_the_leads_actually_saved(self, ticked: int, linked: int) -> None:
        # Leads saved after the last progress tick are linked but not yet counted.
        runner, job_repo, _, job_lead_repo = _make(_PerAreaScraper({}))
        job = await runner.submit(_query())
        job_repo.jobs[job.job_id] = job.start(datetime.now(UTC)).report_progress(ticked)
        job_lead_repo.links.extend((job.job_id, lead_id) for lead_id in range(linked))

        await runner.recover_interrupted()

        closed = job_repo.jobs[job.job_id]
        assert closed.status is JobStatus.PARTIAL
        assert closed.leads_found == max(ticked, linked)

    async def test_a_late_final_write_does_not_overwrite_a_recovered_job(self) -> None:
        # Rolling deploy: the new process recovered the job; then the old process
        # finishes its run. Its final write must not replace the recovered state.
        runner, job_repo, _, _ = _make(_PerAreaScraper({}))
        job = await runner.submit(_query())
        running = job.start(datetime.now(UTC))
        job_repo.jobs[job.job_id] = running
        recovered = running.complete_partial(
            datetime.now(UTC), leads_found=4, message="Interrupted by a service restart."
        )
        job_repo.jobs[job.job_id] = recovered

        await runner._finalize(running, _RunResult(JobStatus.FAILED, error_code="X"), 0)

        assert job_repo.jobs[job.job_id] == recovered
