"""Integration tests for `SqlJobLeadRepository` (Step 5, Module 1).

Runs against a real in-memory SQLite database with the real schema, exercising the
actual join and the idempotent ON CONFLICT link -- so a job's leads come back in
discovery order and re-linking never duplicates.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from app.core.config import Settings
from app.domain.entities import Lead, SearchJob, SearchQuery
from app.domain.enums import JobStatus, SourceType
from app.domain.value_objects import Fingerprint
from app.infrastructure.db.engine import Database, create_database
from app.infrastructure.repositories import (
    SqlJobLeadRepository,
    SqlJobRepository,
    SqlLeadRepository,
)

pytestmark = pytest.mark.integration

_NOW = datetime(2026, 7, 20, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
async def database(settings: Settings) -> AsyncIterator[Database]:
    db = create_database(settings)
    await db.create_all()
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
def lead_repo(database: Database) -> SqlLeadRepository:
    return SqlLeadRepository(database.session_factory)


@pytest.fixture
def job_repo(database: Database) -> SqlJobRepository:
    return SqlJobRepository(database.session_factory)


@pytest.fixture
def job_lead_repo(database: Database) -> SqlJobLeadRepository:
    return SqlJobLeadRepository(database.session_factory)


def _lead(ref: str) -> Lead:
    return Lead(
        fingerprint=Fingerprint.of("google_maps", ref),
        source=SourceType.GOOGLE_MAPS,
        source_ref=ref,
        name=f"Business {ref}",
    )


def _job(job_id: str) -> SearchJob:
    return SearchJob(
        job_id=job_id,
        query=SearchQuery(category="dentist", location="Jaipur", max_results=10),
        status=JobStatus.PENDING,
        created_at=_NOW,
    )


class TestLinkingAndReading:
    async def test_a_jobs_leads_come_back_in_discovery_order(
        self,
        job_repo: SqlJobRepository,
        lead_repo: SqlLeadRepository,
        job_lead_repo: SqlJobLeadRepository,
    ) -> None:
        await job_repo.create(_job("job-1"))
        first = await lead_repo.upsert(_lead("ref-1"))
        second = await lead_repo.upsert(_lead("ref-2"))
        assert first.lead_id is not None
        assert second.lead_id is not None

        await job_lead_repo.link("job-1", first.lead_id)
        await job_lead_repo.link("job-1", second.lead_id)

        leads = await job_lead_repo.list_for_job("job-1")
        assert [lead.source_ref for lead in leads] == ["ref-1", "ref-2"]

    async def test_a_page_of_a_jobs_leads_keeps_discovery_order(
        self,
        job_repo: SqlJobRepository,
        lead_repo: SqlLeadRepository,
        job_lead_repo: SqlJobLeadRepository,
    ) -> None:
        await job_repo.create(_job("job-1"))
        for ref in ("ref-1", "ref-2", "ref-3"):
            lead = await lead_repo.upsert(_lead(ref))
            assert lead.lead_id is not None
            await job_lead_repo.link("job-1", lead.lead_id)

        page = await job_lead_repo.list_for_job("job-1", limit=1, offset=1)
        rest = await job_lead_repo.list_for_job("job-1", offset=1)

        assert [lead.source_ref for lead in page] == ["ref-2"]
        assert [lead.source_ref for lead in rest] == ["ref-2", "ref-3"]

    async def test_linking_is_idempotent(
        self,
        job_repo: SqlJobRepository,
        lead_repo: SqlLeadRepository,
        job_lead_repo: SqlJobLeadRepository,
    ) -> None:
        await job_repo.create(_job("job-1"))
        lead = await lead_repo.upsert(_lead("ref-1"))
        assert lead.lead_id is not None

        await job_lead_repo.link("job-1", lead.lead_id)
        await job_lead_repo.link("job-1", lead.lead_id)  # re-discovered: no-op

        leads = await job_lead_repo.list_for_job("job-1")
        assert len(leads) == 1

    async def test_it_returns_only_the_requested_jobs_leads(
        self,
        job_repo: SqlJobRepository,
        lead_repo: SqlLeadRepository,
        job_lead_repo: SqlJobLeadRepository,
    ) -> None:
        await job_repo.create(_job("job-1"))
        await job_repo.create(_job("job-2"))
        lead_a = await lead_repo.upsert(_lead("ref-a"))
        lead_b = await lead_repo.upsert(_lead("ref-b"))
        assert lead_a.lead_id is not None
        assert lead_b.lead_id is not None

        await job_lead_repo.link("job-1", lead_a.lead_id)
        await job_lead_repo.link("job-2", lead_b.lead_id)

        assert [lead.source_ref for lead in await job_lead_repo.list_for_job("job-1")] == ["ref-a"]
        assert [lead.source_ref for lead in await job_lead_repo.list_for_job("job-2")] == ["ref-b"]

    async def test_an_unknown_job_has_no_leads(self, job_lead_repo: SqlJobLeadRepository) -> None:
        assert await job_lead_repo.list_for_job("nope") == []

    async def test_count_for_job_counts_only_that_jobs_links(
        self,
        job_repo: SqlJobRepository,
        lead_repo: SqlLeadRepository,
        job_lead_repo: SqlJobLeadRepository,
    ) -> None:
        await job_repo.create(_job("job-1"))
        await job_repo.create(_job("job-2"))
        for ref in ("ref-a", "ref-b", "ref-c"):
            lead = await lead_repo.upsert(_lead(ref))
            assert lead.lead_id is not None
            await job_lead_repo.link("job-1" if ref != "ref-c" else "job-2", lead.lead_id)

        assert await job_lead_repo.count_for_job("job-1") == 2
        assert await job_lead_repo.count_for_job("job-2") == 1
        assert await job_lead_repo.count_for_job("nope") == 0
