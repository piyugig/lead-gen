"""The SQLite lead repository -- the adapter behind `LeadRepositoryPort`.

The one subtlety worth understanding is the **upsert**. Scraping the same search
twice, or two searches whose results overlap, must not create duplicate rows.
So the write is an ``INSERT ... ON CONFLICT(fingerprint) DO UPDATE``: a brand-new
business is inserted; a business already seen has its details refreshed in
place. `created_at` survives the update; only `updated_at` moves.

The `lead_emails` children cannot ride the same conflict clause, so they are
replaced explicitly: delete the lead's existing emails, insert the current set.
That keeps the ordered one-to-many table and the flat `leads.email` mirror in
lock-step with the entity.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.domain.entities import Lead
from app.domain.enums import LeadStatus
from app.domain.ports.repository import LeadRepositoryPort
from app.domain.value_objects import Fingerprint
from app.infrastructure.db.mappers import (
    lead_email_rows,
    lead_to_row_values,
    row_to_lead,
)
from app.infrastructure.db.models import LeadEmailORM, LeadORM

logger = get_logger(__name__)

# The columns an upsert conflict is allowed to refresh: everything that describes
# the business, plus updated_at. Never the identity (id, fingerprint) and never
# created_at -- the row keeps the timestamp of when it was first discovered.
_UPDATABLE_COLUMNS: tuple[str, ...] = (
    "source",
    "source_ref",
    "name",
    "category",
    "phone",
    "email",
    "website",
    "socials",
    "address",
    "city",
    "state",
    "postal_code",
    "country",
    "latitude",
    "longitude",
    "rating",
    "reviews_count",
    "status",
    "updated_at",
)


class SqlLeadRepository(LeadRepositoryPort):
    """Persists leads in SQLite, deduplicating by fingerprint."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert(self, lead: Lead) -> Lead:
        now = datetime.now(UTC)
        values = lead_to_row_values(lead, now=now)

        insert_stmt = sqlite_insert(LeadORM).values(**values)
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[LeadORM.fingerprint],
            set_={column: insert_stmt.excluded[column] for column in _UPDATABLE_COLUMNS},
        ).returning(LeadORM.id)

        async with self._session_factory() as session:
            async with session.begin():
                lead_id = (await session.execute(upsert_stmt)).scalar_one()
                # Replace the child emails wholesale: the current set is the truth.
                await session.execute(delete(LeadEmailORM).where(LeadEmailORM.lead_id == lead_id))
                children = lead_email_rows(lead_id, lead)
                if children:
                    session.add_all(children)

            stored = await self._get_by_id(session, lead_id)

        # A row we just wrote must exist; a None here is a real invariant break.
        if stored is None:  # pragma: no cover - defensive
            message = f"Lead vanished immediately after upsert (id={lead_id})."
            raise RuntimeError(message)

        logger.debug(
            "Lead upserted.",
            extra={"lead_id": lead_id, "fingerprint": lead.fingerprint.value},
        )
        return stored

    async def get_by_id(self, lead_id: int) -> Lead | None:
        async with self._session_factory() as session:
            return await self._get_by_id(session, lead_id)

    async def get_by_fingerprint(self, fingerprint: Fingerprint) -> Lead | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(LeadORM).where(LeadORM.fingerprint == fingerprint.value)
                )
            ).scalar_one_or_none()
            return row_to_lead(row) if row is not None else None

    async def list_leads(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        status: LeadStatus | None = None,
        limit: int,
        offset: int,
    ) -> Sequence[Lead]:
        stmt = (
            select(LeadORM)
            .where(*self._filters(category=category, city=city, status=status))
            # Newest first; id breaks ties so pagination is stable within a second.
            .order_by(LeadORM.created_at.desc(), LeadORM.id.desc())
            .limit(limit)
            .offset(offset)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_lead(row) for row in rows]

    async def count(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        status: LeadStatus | None = None,
    ) -> int:
        stmt = (
            select(func.count())
            .select_from(LeadORM)
            .where(*self._filters(category=category, city=city, status=status))
        )
        async with self._session_factory() as session:
            return (await session.execute(stmt)).scalar_one()

    @staticmethod
    def _filters(
        *,
        category: str | None,
        city: str | None,
        status: LeadStatus | None,
    ) -> list[ColumnElement[bool]]:
        """Translate the optional filters into WHERE clauses; None means unfiltered."""
        clauses: list[ColumnElement[bool]] = []
        if category is not None:
            clauses.append(LeadORM.category == category)
        if city is not None:
            clauses.append(LeadORM.city == city)
        if status is not None:
            clauses.append(LeadORM.status == status.value)
        return clauses

    @staticmethod
    async def _get_by_id(session: AsyncSession, lead_id: int) -> Lead | None:
        row = (
            await session.execute(select(LeadORM).where(LeadORM.id == lead_id))
        ).scalar_one_or_none()
        return row_to_lead(row) if row is not None else None
