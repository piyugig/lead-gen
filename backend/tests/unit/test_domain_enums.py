"""Tests for the Step 2 domain enumerations.

The enums carry a little behaviour -- which job states are terminal, which count
as success -- and that behaviour is what the job runner and the API branch on,
so it is worth a test. The string values are asserted too, because they are the
wire and storage contract: changing one silently would break every stored job.
"""

from __future__ import annotations

import pytest

from app.domain.enums import JobStatus, LeadStatus, SourceType

pytestmark = pytest.mark.unit


class TestJobStatus:
    @pytest.mark.parametrize(
        "status",
        [JobStatus.COMPLETED, JobStatus.PARTIAL, JobStatus.FAILED, JobStatus.CANCELLED],
    )
    def test_terminal_states_are_terminal(self, status: JobStatus) -> None:
        assert status.is_terminal is True

    @pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING])
    def test_active_states_are_not_terminal(self, status: JobStatus) -> None:
        assert status.is_terminal is False

    @pytest.mark.parametrize("status", [JobStatus.COMPLETED, JobStatus.PARTIAL])
    def test_successful_states_produce_results(self, status: JobStatus) -> None:
        assert status.is_successful is True

    @pytest.mark.parametrize(
        "status",
        [JobStatus.PENDING, JobStatus.RUNNING, JobStatus.FAILED, JobStatus.CANCELLED],
    )
    def test_non_successful_states_do_not(self, status: JobStatus) -> None:
        assert status.is_successful is False


class TestStringContracts:
    # The .value comparison is deliberate: these enums are StrEnum, so the member
    # *is* the string at runtime, but mypy's strict-equality rejects the direct
    # `member == "literal"` form. Asserting on .value states the wire contract
    # just as precisely and type-checks cleanly.
    def test_lead_status_values(self) -> None:
        assert LeadStatus.NEW.value == "new"
        assert LeadStatus.ENRICHED.value == "enriched"
        assert LeadStatus.ENRICHMENT_FAILED.value == "enrichment_failed"

    def test_source_type_values(self) -> None:
        assert SourceType.GOOGLE_MAPS.value == "google_maps"
        assert SourceType.JUST_DIAL.value == "just_dial"
        assert SourceType.MANUAL.value == "manual"

    def test_job_status_values(self) -> None:
        assert JobStatus.PENDING.value == "pending"
        assert JobStatus.RUNNING.value == "running"
        assert JobStatus.COMPLETED.value == "completed"
        assert JobStatus.PARTIAL.value == "partial"
        assert JobStatus.FAILED.value == "failed"
        assert JobStatus.CANCELLED.value == "cancelled"
