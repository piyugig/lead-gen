"""The SQLite job repository -- the adapter behind `JobRepositoryPort`.

Simpler than the lead repository: a job is inserted once at submission and then
`update`d as it advances through its state machine. The domain has already
guaranteed each transition is legal, so the adapter only makes the new state
durable. `update` writes only the mutable columns; the query the job was created
from never changes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.domain.entities import SearchJob
from app.domain.enums import JobStatus
from app.domain.ports.repository import JobRepositoryPort
from app.infrastructure.db.mappers import (
    job_mutable_values,
    job_to_row_values,
    row_to_job,
)
from app.infrastructure.db.models import SearchJobORM

logger = get_logger(__name__)


class SqlJobRepository(JobRepositoryPort):
    """Persists search-job state in SQLite."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create(self, job: SearchJob) -> None:
        async with self._session_factory() as session, session.begin():
            session.add(SearchJobORM(**job_to_row_values(job)))
        logger.debug("Search job created.", extra={"job_id": job.job_id})

    async def update(self, job: SearchJob) -> None:
        stmt = (
            update(SearchJobORM)
            .where(SearchJobORM.job_id == job.job_id)
            .values(**job_mutable_values(job))
        )
        async with self._session_factory() as session, session.begin():
            result = await session.execute(stmt)
            # execute() is typed as Result, but a DML statement yields a
            # CursorResult, which is what carries the affected-row count.
            if cast("CursorResult[Any]", result).rowcount == 0:
                # Updating a job that was never created is a wiring bug, not a
                # user error; fail loudly rather than silently dropping state.
                message = f"Cannot update unknown search job {job.job_id!r}."
                raise KeyError(message)
        logger.debug(
            "Search job updated.",
            extra={"job_id": job.job_id, "status": job.status.value},
        )

    async def transition(self, job: SearchJob, *, expected: JobStatus) -> bool:
        stmt = (
            update(SearchJobORM)
            .where(
                SearchJobORM.job_id == job.job_id,
                SearchJobORM.status == expected.value,
            )
            .values(**job_mutable_values(job))
        )
        async with self._session_factory() as session, session.begin():
            result = await session.execute(stmt)
            return cast("CursorResult[Any]", result).rowcount > 0

    async def update_progress(self, job: SearchJob) -> bool:
        stmt = (
            update(SearchJobORM)
            .where(
                SearchJobORM.job_id == job.job_id,
                SearchJobORM.status == JobStatus.RUNNING.value,
            )
            .values(leads_found=job.leads_found, message=job.message)
        )
        async with self._session_factory() as session, session.begin():
            result = await session.execute(stmt)
            return cast("CursorResult[Any]", result).rowcount > 0

    async def finish(self, job: SearchJob) -> bool:
        stmt = (
            update(SearchJobORM)
            .where(
                SearchJobORM.job_id == job.job_id,
                SearchJobORM.status == JobStatus.RUNNING.value,
            )
            .values(**job_mutable_values(job))
        )
        async with self._session_factory() as session, session.begin():
            result = await session.execute(stmt)
            return cast("CursorResult[Any]", result).rowcount > 0

    async def get(self, job_id: str) -> SearchJob | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(select(SearchJobORM).where(SearchJobORM.job_id == job_id))
            ).scalar_one_or_none()
            return row_to_job(row) if row is not None else None

    async def list_unfinished(self) -> Sequence[SearchJob]:
        stmt = select(SearchJobORM).where(
            SearchJobORM.status.in_((JobStatus.PENDING.value, JobStatus.RUNNING.value))
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_job(row) for row in rows]

    async def list_recent(self, *, limit: int, owner_id: str | None = None) -> Sequence[SearchJob]:
        stmt = select(SearchJobORM).order_by(SearchJobORM.created_at.desc())
        if owner_id is not None:
            stmt = stmt.where(SearchJobORM.owner_id == owner_id)
        stmt = stmt.limit(limit)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_job(row) for row in rows]
