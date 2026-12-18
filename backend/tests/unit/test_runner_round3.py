"""Regression tests for the PR #1 round-3 review fixes in `SearchRunner` and the broker.

R1 (a sweep keeping every area's exception, and its traceback, until the job
ends), R5 (an unexpected provider bug deciding an area's outcome by running
first), R6 (an expanding FAILED job saying leads "were kept") and R7 (a
single-area FAILED job dropping the side-panel hint of an unavailable client).

The fakes and helpers are shared with `test_search_runner`.
"""

from __future__ import annotations

import gc
import logging
import weakref
from collections.abc import AsyncIterator

import pytest

from app.core.exceptions import (
    AppError,
    BlockedByTargetError,
    ClientScrapeUnavailableError,
    ExternalServiceError,
)
from app.domain.client_scrape import ScrapeTask
from app.domain.entities import RawBusiness, SearchJob, SearchQuery
from app.domain.enums import JobStatus, SourceType
from app.domain.ports.scraper import ScraperPort
from app.infrastructure.client_scrape import InMemoryClientScrapeBroker
from app.modules.scraping.runner import SearchRunner
from tests.unit.test_search_runner import (
    _business,
    _config,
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
_CLIENT = SourceType.GOOGLE_MAPS_CLIENT
_PLACES = SourceType.GOOGLE_PLACES
_OSM = SourceType.OPEN_STREET_MAP


async def _run(runner: SearchRunner, job_repo: _FakeJobRepo, query: SearchQuery) -> SearchJob:
    runner.start()
    try:
        job = await runner.submit(query)
        return await _drain(job_repo, job.job_id, tries=5000)
    finally:
        await runner.stop()


def _failing(source: SourceType, error: Exception) -> _PerAreaScraper:
    """A provider that fails the same way in every area the sweep visits."""
    return _PerAreaScraper({}, errors=dict.fromkeys(_AREAS, error), source=source)


def _one_nearby() -> _FakeLocationRepo:
    return _FakeLocationRepo(origin=_origin(), nearby=[_locality("Area A")])


async def _broker_error(*, claimed: bool) -> ClientScrapeUnavailableError:
    """The broker's own error for a client that went idle (claimed) or never came."""
    broker = InMemoryClientScrapeBroker(claim_timeout_s=0.01, idle_timeout_s=0.01)
    task = ScrapeTask(
        task_id="t1",
        job_id="j1",
        source=_CLIENT,
        term="dentist in Jaipur",
        location="Jaipur",
        max_results=10,
        instructions={"url": "https://example.test/{query}"},
    )
    await broker.open(task)
    if claimed:
        await broker.claim("j1")
    with pytest.raises(ClientScrapeUnavailableError) as caught:
        async for _ in broker.stream("t1"):
            pass
    return caught.value


class _FreshErrorScraper(ScraperPort):
    """Raises a NEW exception per area, with a large local (like a page's HTML),
    and remembers each by weak reference so a test can see which are still alive."""

    def __init__(self, source: SourceType = _OSM) -> None:
        self._source = source
        self.raised: list[weakref.ref[BaseException]] = []

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        page_html = "x" * 200_000  # pinned by the traceback's frame while it lives
        error = ExternalServiceError(f"Failed in {query.location} ({len(page_html)} bytes).")
        self.raised.append(weakref.ref(error))
        businesses: list[RawBusiness] = []  # none: the area fails before its first
        for business in businesses:
            yield business
        raise error


class _BuggyScraper(ScraperPort):
    """A provider with a bug: a plain (non-AppError) exception in every area."""

    def __init__(self, source: SourceType = _CLIENT) -> None:
        self._source = source

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        businesses: list[RawBusiness] = []  # none: the area fails before its first
        for business in businesses:
            yield business
        raise RuntimeError("provider bug")


# --- R1: a sweep keeps at most one non-wall error, without its traceback -------
class TestSweepErrorRetention:
    async def test_many_failing_areas_do_not_pin_their_exceptions(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        areas = 25
        scraper = _FreshErrorScraper()
        location_repo = _FakeLocationRepo(
            origin=_origin(), nearby=[_locality(f"Area {i}") for i in range(areas)]
        )
        runner, job_repo, _, _ = _make(
            scraper,
            location_repo=location_repo,
            config=_config(max_expansion_areas=areas + 1),
        )
        alive_at_end: list[int] = []
        original = SearchRunner._expansion_result

        def spy(self: SearchRunner, *args: object, **kwargs: object) -> object:
            # What the sweep still holds when it decides the job's outcome.
            gc.collect()
            alive_at_end.append(sum(ref() is not None for ref in scraper.raised))
            return original(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(SearchRunner, "_expansion_result", spy)

        final = await _run(runner, job_repo, _query(expand=True, providers=(_OSM,)))

        assert len(scraper.raised) == areas + 1  # the origin and every nearby area
        assert alive_at_end == [0]  # none pinned (the old code held all 26)
        # The job still fails with the FIRST error's code and message.
        assert final.status is JobStatus.FAILED
        assert final.error_code == "EXTERNAL_SERVICE_ERROR"
        assert final.error_message is not None
        assert "Failed in Jaipur (200000 bytes)." in final.error_message

    @pytest.mark.parametrize("wall_first", [True, False])
    async def test_a_wall_still_outranks_the_recorded_failure(self, wall_first: bool) -> None:
        places = _failing(_PLACES, BlockedByTargetError("Google Places refused the API key."))
        osm = _failing(_OSM, ExternalServiceError("Overpass returned 504."))
        providers = (_PLACES, _OSM) if wall_first else (_OSM, _PLACES)
        runner, job_repo, _, _ = _make(places, osm, location_repo=_one_nearby())

        final = await _run(runner, job_repo, _query(expand=True, providers=providers))

        assert final.status is JobStatus.FAILED
        assert final.error_code == "BLOCKED_BY_TARGET"


# --- R5: a provider bug only ends its own turn, whatever the order ------------
class TestSweepProviderBug:
    @pytest.mark.parametrize("bug_first", [True, False])
    async def test_a_buggy_provider_does_not_stop_the_next_one(
        self, bug_first: bool, caplog: pytest.LogCaptureFixture
    ) -> None:
        good = _PerAreaScraper({"Jaipur": [_business("g1")]}, source=_OSM)
        providers = (_CLIENT, _OSM) if bug_first else (_OSM, _CLIENT)
        runner, job_repo, _, _ = _make(_BuggyScraper(), good, location_repo=_one_nearby())

        with caplog.at_level(logging.WARNING, logger=_RUNNER_LOGGER):
            final = await _run(runner, job_repo, _query(expand=True, providers=providers))

        assert final.leads_found == 1
        assert final.status is JobStatus.PARTIAL  # a provider search failed: a gap
        assert good.calls == list(_AREAS)  # the good provider ran in every area
        bug_logs = [r for r in caplog.records if "failed unexpectedly" in r.getMessage()]
        assert bug_logs and all(r.exc_info is not None for r in bug_logs)

    async def test_a_sweep_where_only_a_buggy_provider_ran_fails_internal(self) -> None:
        runner, job_repo, _, _ = _make(_BuggyScraper(), location_repo=_one_nearby())

        final = await _run(runner, job_repo, _query(expand=True, providers=(_CLIENT,)))

        assert final.status is JobStatus.FAILED
        assert final.error_code == "INTERNAL_ERROR"
        assert final.leads_found == 0


# --- R6: a FAILED job with an idle client never says leads "were kept" --------
class TestIdleClientMessage:
    async def test_the_brokers_idle_message_makes_no_claim_about_kept_leads(self) -> None:
        idle = await _broker_error(claimed=True)

        assert idle.details["reason"] == "idle"
        assert "stopped responding" in idle.message
        assert "kept" not in idle.message.lower()

    @pytest.mark.parametrize("expand", [False, True])
    @pytest.mark.parametrize(
        "other",
        [
            BlockedByTargetError("Google Places refused the API key."),
            ExternalServiceError("Places returned 503."),
        ],
    )
    async def test_an_idle_client_next_to_a_failing_api_does_not_claim_kept_leads(
        self, other: AppError, expand: bool
    ) -> None:
        idle = await _broker_error(claimed=True)
        runner, job_repo, _, _ = _make(
            _failing(_CLIENT, idle), _failing(_PLACES, other), location_repo=_one_nearby()
        )

        final = await _run(runner, job_repo, _query(expand=expand, providers=(_CLIENT, _PLACES)))

        assert final.status is JobStatus.FAILED
        assert final.leads_found == 0
        assert final.error_message is not None
        assert "kept" not in final.error_message.lower()


# --- R7: a single-area FAILED job keeps the unavailable client's hint ---------
class TestSingleAreaFailedKeepsHint:
    @pytest.mark.parametrize("client_first", [True, False])
    @pytest.mark.parametrize(
        ("other", "code"),
        [
            (ExternalServiceError("Places returned 503."), "EXTERNAL_SERVICE_ERROR"),
            (BlockedByTargetError("Google Places refused the API key."), "BLOCKED_BY_TARGET"),
        ],
    )
    async def test_the_side_panel_hint_survives(
        self, other: AppError, code: str, client_first: bool
    ) -> None:
        unclaimed = await _broker_error(claimed=False)
        assert "side panel" in unclaimed.message
        providers = (_CLIENT, _PLACES) if client_first else (_PLACES, _CLIENT)
        runner, job_repo, _, _ = _make(_failing(_CLIENT, unclaimed), _failing(_PLACES, other))

        final = await _run(runner, job_repo, _query(expand=False, providers=providers))

        assert final.status is JobStatus.FAILED
        assert final.error_code == code
        message = final.error_message
        assert message is not None
        assert message.count(other.message) == 1  # the reported error, once
        assert f"google_maps_client: {unclaimed.message}" in message

    async def test_a_lone_failure_gets_no_note(self) -> None:
        runner, job_repo, _, _ = _make(
            _failing(_PLACES, ExternalServiceError("Places returned 503."))
        )

        final = await _run(runner, job_repo, _query(expand=False, providers=(_PLACES,)))

        assert final.status is JobStatus.FAILED
        assert final.error_message == "Places returned 503."
