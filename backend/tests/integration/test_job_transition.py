"""`SqlJobRepository.transition` writes only over the expected stored status (N2).

Restart recovery and a job's start both go through it, so during a rolling
deploy neither process can overwrite a state the other wrote in between.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from app.core.config import Settings
from app.domain.entities import SearchJob, SearchQuery
from app.domain.enums import JobStatus
from app.infrastructure.db.engine import Database, create_database
from app.infrastructure.repositories import SqlJobRepository

pytestmark = pytest.mark.integration

_NOW = datetime(2026, 7, 15, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
async def job_repo(settings: Settings) -> AsyncIterator[SqlJobRepository]:
    db: Database = create_database(settings)
    await db.create_all()
    try:
        yield SqlJobRepository(db.session_factory)
    finally:
        await db.dispose()


def _job() -> SearchJob:
    query = SearchQuery(category="dentist", location="Jaipur", max_results=50)
    return SearchJob(job_id="job-1", query=query, status=JobStatus.PENDING, created_at=_NOW)


async def test_a_start_lands_over_a_pending_row(job_repo: SqlJobRepository) -> None:
    await job_repo.create(_job())

    assert await job_repo.transition(_job().start(_NOW), expected=JobStatus.PENDING) is True
    fetched = await job_repo.get("job-1")
    assert fetched is not None and fetched.status is JobStatus.RUNNING


async def test_a_start_does_not_reopen_a_closed_job(job_repo: SqlJobRepository) -> None:
    await job_repo.create(_job())
    closed = _job().start(_NOW).fail(_NOW, error_code="JOB_INTERRUPTED", error_message="x")
    await job_repo.update(closed)

    assert await job_repo.transition(_job().start(_NOW), expected=JobStatus.PENDING) is False
    fetched = await job_repo.get("job-1")
    assert fetched is not None and fetched.status is JobStatus.FAILED


async def test_recovery_does_not_overwrite_a_finished_job(job_repo: SqlJobRepository) -> None:
    await job_repo.create(_job())
    running = _job().start(_NOW)
    await job_repo.update(running)
    await job_repo.update(running.complete(_NOW, leads_found=9))

    interrupted = running.fail(_NOW, error_code="JOB_INTERRUPTED", error_message="x")
    assert await job_repo.transition(interrupted, expected=JobStatus.RUNNING) is False
    fetched = await job_repo.get("job-1")
    assert fetched is not None
    assert fetched.status is JobStatus.COMPLETED
    assert fetched.leads_found == 9
