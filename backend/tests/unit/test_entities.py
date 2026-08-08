"""Tests for the leads-domain entities.

The behaviour worth testing here is the invariants the entities enforce: a lead
with a blank name is a bug, a lead's emails must not contain duplicates, and a
job may only make the transitions its state machine allows. The timestamps are
injected, so every assertion is deterministic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.entities import Lead, SearchJob, SearchQuery
from app.domain.enums import JobStatus, LeadStatus, SourceType
from app.domain.errors import (
    IllegalJobTransitionError,
    InvalidLeadError,
    InvalidSearchQueryError,
)
from app.domain.value_objects import EmailAddress, Fingerprint

pytestmark = pytest.mark.unit

_FP = Fingerprint.of("google_maps", "ref-1")
_NOW = datetime(2026, 7, 15, 12, 0, 0, tzinfo=UTC)


def make_lead(**overrides: object) -> Lead:
    defaults: dict[str, object] = {
        "fingerprint": _FP,
        "source": SourceType.GOOGLE_MAPS,
        "name": "Acme Dental",
    }
    defaults.update(overrides)
    return Lead(**defaults)  # type: ignore[arg-type]


class TestLead:
    def test_a_blank_name_is_rejected(self) -> None:
        with pytest.raises(InvalidLeadError):
            make_lead(name="   ")

    def test_a_new_lead_defaults_to_status_new(self) -> None:
        assert make_lead().status is LeadStatus.NEW

    def test_primary_email_is_the_first_discovered(self) -> None:
        lead = make_lead(emails=(EmailAddress("info@acme.com"), EmailAddress("sales@acme.com")))
        assert lead.primary_email == EmailAddress("info@acme.com")

    def test_primary_email_is_none_without_emails(self) -> None:
        assert make_lead().primary_email is None

    def test_duplicate_emails_are_collapsed_preserving_order(self) -> None:
        lead = make_lead(
            emails=(
                EmailAddress("info@acme.com"),
                EmailAddress("INFO@acme.com"),
                EmailAddress("sales@acme.com"),
            )
        )
        assert lead.emails == (EmailAddress("info@acme.com"), EmailAddress("sales@acme.com"))

    def test_enriched_with_sets_status_and_emails(self) -> None:
        lead = make_lead().enriched_with([EmailAddress("info@acme.com")])
        assert lead.status is LeadStatus.ENRICHED
        assert lead.is_enriched is True
        assert lead.primary_email == EmailAddress("info@acme.com")

    def test_enrichment_that_finds_no_email_still_succeeds(self) -> None:
        lead = make_lead().enriched_with([])
        assert lead.status is LeadStatus.ENRICHED
        assert lead.emails == ()

    def test_enrichment_failed_keeps_other_fields(self) -> None:
        original = make_lead(city="Jaipur")
        failed = original.enrichment_failed()
        assert failed.status is LeadStatus.ENRICHMENT_FAILED
        assert failed.city == "Jaipur"

    def test_transitions_do_not_mutate_the_original(self) -> None:
        original = make_lead()
        original.enriched_with([EmailAddress("info@acme.com")])
        assert original.status is LeadStatus.NEW


class TestSearchQuery:
    def test_category_and_location_are_trimmed(self) -> None:
        query = SearchQuery(category="  dentist ", location=" Jaipur  ", max_results=50)
        assert query.category == "dentist"
        assert query.location == "Jaipur"

    def test_term_reads_naturally(self) -> None:
        query = SearchQuery(category="dentist", location="Jaipur", max_results=50)
        assert query.term == "dentist in Jaipur"

    def test_default_provider_is_google_maps(self) -> None:
        query = SearchQuery(category="dentist", location="Jaipur", max_results=50)
        assert query.providers == (SourceType.GOOGLE_MAPS,)

    def test_a_search_expands_by_default(self) -> None:
        # Auto-expansion is the default (Milestone 5): a user asking for a large
        # count gets nearby-area fan-out without opting in.
        query = SearchQuery(category="dentist", location="Jaipur", max_results=50)
        assert query.expand is True

    @pytest.mark.parametrize(
        ("category", "location", "max_results"),
        [
            ("", "Jaipur", 50),
            ("dentist", "  ", 50),
            ("dentist", "Jaipur", 0),
            ("dentist", "Jaipur", -1),
        ],
    )
    def test_invalid_queries_raise(self, category: str, location: str, max_results: int) -> None:
        with pytest.raises(InvalidSearchQueryError):
            SearchQuery(category=category, location=location, max_results=max_results)

    def test_an_empty_provider_tuple_raises(self) -> None:
        with pytest.raises(InvalidSearchQueryError):
            SearchQuery(category="dentist", location="Jaipur", max_results=50, providers=())


class TestSearchJob:
    def _pending(self) -> SearchJob:
        query = SearchQuery(category="dentist", location="Jaipur", max_results=50)
        return SearchJob(job_id="job-1", query=query, status=JobStatus.PENDING, created_at=_NOW)

    def test_the_happy_path_runs_to_completed(self) -> None:
        started = self._pending().start(_NOW)
        assert started.status is JobStatus.RUNNING
        assert started.started_at == _NOW

        finished = started.complete(_NOW + timedelta(seconds=30), leads_found=12)
        assert finished.status is JobStatus.COMPLETED
        assert finished.leads_found == 12
        assert finished.is_terminal is True

    def test_progress_updates_the_count_without_leaving_running(self) -> None:
        running = self._pending().start(_NOW).report_progress(3, message="3 found")
        assert running.status is JobStatus.RUNNING
        assert running.leads_found == 3
        assert running.message == "3 found"

    def test_partial_completion_keeps_results(self) -> None:
        partial = (
            self._pending()
            .start(_NOW)
            .complete_partial(_NOW, leads_found=5, message="CAPTCHA hit; kept 5")
        )
        assert partial.status is JobStatus.PARTIAL
        assert partial.status.is_successful is True
        assert partial.leads_found == 5

    def test_failure_records_the_error(self) -> None:
        failed = (
            self._pending().start(_NOW).fail(_NOW, error_code="SCRAPER_ERROR", error_message="boom")
        )
        assert failed.status is JobStatus.FAILED
        assert failed.error_code == "SCRAPER_ERROR"
        assert failed.status.is_successful is False

    def test_a_pending_job_can_be_cancelled(self) -> None:
        assert self._pending().cancel(_NOW).status is JobStatus.CANCELLED

    def test_a_running_job_can_be_cancelled(self) -> None:
        assert self._pending().start(_NOW).cancel(_NOW).status is JobStatus.CANCELLED

    def test_completing_a_job_that_never_started_is_illegal(self) -> None:
        with pytest.raises(IllegalJobTransitionError):
            self._pending().complete(_NOW, leads_found=1)

    def test_a_terminal_job_cannot_be_restarted(self) -> None:
        done = self._pending().start(_NOW).complete(_NOW, leads_found=1)
        with pytest.raises(IllegalJobTransitionError):
            done.start(_NOW)

    def test_a_finished_job_cannot_be_cancelled(self) -> None:
        done = self._pending().start(_NOW).complete(_NOW, leads_found=1)
        with pytest.raises(IllegalJobTransitionError):
            done.cancel(_NOW)

    def test_duration_is_none_until_finished(self) -> None:
        assert self._pending().start(_NOW).duration_seconds is None

    def test_duration_is_measured_between_start_and_finish(self) -> None:
        done = self._pending().start(_NOW).complete(_NOW + timedelta(seconds=42), leads_found=1)
        assert done.duration_seconds == 42.0
