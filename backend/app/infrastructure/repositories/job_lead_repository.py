"""The SQLite job-lead association repository -- adapter behind `JobLeadRepositoryPort`.

Records which leads each search job produced and reads them back in discovery
order. Leads are deduplicated across runs, so a job's own results live in this
association, not in the leads table. Linking is idempotent via
``INSERT ... ON CONFLICT DO NOTHING``, so the runner can link on every upsert
without tracking what it has already seen.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.domain.entities import Lead
from app.domain.ports.repository import JobLeadRepositoryPort
from app.infrastructure.db.mappers import row_to_lead
from app.infrastructure.db.models import JobLeadORM, LeadORM

logger = get_logger(__name__)


class SqlJobLeadRepository(JobLeadRepositoryPort):
    """Persists job-to-lead associations in SQLite."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def link(self, job_id: str, lead_id: int) -> None:
        stmt = (
            sqlite_insert(JobLeadORM)
            .values(job_id=job_id, lead_id=lead_id)
            .on_conflict_do_nothing(index_elements=[JobLeadORM.job_id, JobLeadORM.lead_id])
        )
        async with self._session_factory() as session, session.begin():
            await session.execute(stmt)

    async def count_for_job(self, job_id: str) -> int:
        stmt = select(func.count()).select_from(JobLeadORM).where(JobLeadORM.job_id == job_id)
        async with self._session_factory() as session:
            return (await session.execute(stmt)).scalar_one()

    async def list_for_job(
        self, job_id: str, *, limit: int | None = None, offset: int = 0
    ) -> Sequence[Lead]:
        stmt = (
            select(LeadORM)
            .join(JobLeadORM, JobLeadORM.lead_id == LeadORM.id)
            .where(JobLeadORM.job_id == job_id)
            # Ascending association id == the order the runner discovered them in.
            .order_by(JobLeadORM.id.asc())
            .offset(offset)
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_lead(row) for row in rows]
