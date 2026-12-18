"""Regression tests for the PR #1 round-4 review fixes in `SearchRunner`.

N1 (a sweep's recorded INTERNAL_ERROR kept the raised exception, traceback and
all, for the rest of the job) and P1 (in a single-area search, a provider's
unexpected bug stopped the providers after it, failed the job even after leads
were delivered, and dropped the side-panel hint of an unavailable client).

The fakes and helpers are shared with `test_search_runner` and `test_runner_round3`.
"""

from __future__ import annotations

import logging

import pytest

from app.core.exceptions import ExternalServiceError
from app.domain.enums import JobStatus
from app.modules.scraping.runner import SearchRunner, _RecordedFailure
from tests.unit.test_runner_round3 import (
    _CLIENT,
    _OSM,
    _RUNNER_LOGGER,
    _broker_error,
    _BuggyScraper,
    _failing,
    _one_nearby,
    _run,
)
from tests.unit.test_search_runner import _business, _make, _PerAreaScraper, _query

pytestmark = pytest.mark.unit


# --- N1: a sweep records a provider bug without its traceback ------------------
class TestSweepRecordsABugWithoutItsTraceback:
    @pytest.mark.parametrize("bug_first", [True, False])
    async def test_the_recorded_internal_error_holds_no_traceback(
        self, bug_first: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        osm = _failing(_OSM, ExternalServiceError("Overpass returned 504."))
        providers = (_CLIENT, _OSM) if bug_first else (_OSM, _CLIENT)
        runner, job_repo, _, _ = _make(_BuggyScraper(), osm, location_repo=_one_nearby())
        held: list[object] = []
        original = SearchRunner._expansion_result

        def spy(self: SearchRunner, *args: object, **kwargs: object) -> object:
            held.append(args[-1].first_error)  # type: ignore[attr-defined]
            return original(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(SearchRunner, "_expansion_result", spy)

        final = await _run(runner, job_repo, _query(expand=True, providers=providers))

        [first] = held
        assert isinstance(first, _RecordedFailure)
        assert first.__traceback__ is None
        assert first.__cause__ is None
        assert first.__context__ is None
        assert final.status is JobStatus.FAILED
        expected = "INTERNAL_ERROR" if bug_first else "EXTERNAL_SERVICE_ERROR"
        assert final.error_code == expected


# --- P1: a single-area provider bug is that provider's failure only ------------
class TestSingleAreaProviderBug:
    async def test_a_buggy_provider_does_not_stop_the_next_one(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        good = _PerAreaScraper({"Jaipur": [_business("g1")]}, source=_OSM)
        runner, job_repo, _, _ = _make(_BuggyScraper(), good)

        with caplog.at_level(logging.WARNING, logger=_RUNNER_LOGGER):
            final = await _run(runner, job_repo, _query(expand=False, providers=(_CLIENT, _OSM)))

        assert good.calls == ["Jaipur"]  # the old code never reached it
        assert final.leads_found == 1
        assert final.status is JobStatus.PARTIAL  # a provider failed: a gap
        assert final.message is not None
        assert "google_maps_client" in final.message
        bug_logs = [r for r in caplog.records if "failed unexpectedly" in r.getMessage()]
        assert bug_logs and all(r.exc_info is not None for r in bug_logs)

    async def test_leads_delivered_before_a_bug_are_kept(self) -> None:
        # One lead streamed, then the provider blew up: the job used to end FAILED.
        flaky = _PerAreaScraper(
            {"Jaipur": [_business("f1")]},
            errors={"Jaipur": RuntimeError("provider bug")},
            source=_OSM,
        )
        runner, job_repo, _, _ = _make(flaky)

        final = await _run(runner, job_repo, _query(expand=False, providers=(_OSM,)))

        assert final.leads_found == 1
        assert final.status is JobStatus.PARTIAL

    @pytest.mark.parametrize("client_first", [True, False])
    async def test_a_bug_keeps_the_side_panel_hint(self, client_first: bool) -> None:
        unclaimed = await _broker_error(claimed=False)
        providers = (_CLIENT, _OSM) if client_first else (_OSM, _CLIENT)
        runner, job_repo, _, _ = _make(_failing(_CLIENT, unclaimed), _BuggyScraper(_OSM))

        final = await _run(runner, job_repo, _query(expand=False, providers=providers))

        assert final.status is JobStatus.FAILED
        assert final.error_code == "INTERNAL_ERROR"
        message = final.error_message
        assert message is not None
        assert message.startswith("An unexpected error occurred during the search.")
        assert f"google_maps_client: {unclaimed.message}" in message
