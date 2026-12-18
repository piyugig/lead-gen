"""P5 / N1: the "website changed" decision in the lead upsert.

P5: a trivial URL change (http -> https, ``www.``, tracking parameters, another
page of the same site) is not a new website, so a failed re-enrichment must not
wipe the emails, socials and ENRICHED status the earlier run collected.

N1: the stored website is read under the same write lock as the upsert, so no
other writer can change it between the decision and the write.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.domain.entities import Lead
from app.domain.enums import LeadStatus, SourceType
from app.domain.value_objects import EmailAddress, Fingerprint, Website
from app.infrastructure.db.base import Base
from app.infrastructure.db.engine import Database, create_database
from app.infrastructure.repositories import SqlLeadRepository
from app.infrastructure.repositories.lead_repository import _lock_and_read_site

pytestmark = pytest.mark.integration


@pytest.fixture
async def lead_repo(settings: Settings) -> AsyncIterator[SqlLeadRepository]:
    db: Database = create_database(settings)
    await db.create_all()
    try:
        yield SqlLeadRepository(db.session_factory)
    finally:
        await db.dispose()


def _lead(website: str | None) -> Lead:
    return Lead(
        fingerprint=Fingerprint.of("google_maps", "ref-1"),
        source=SourceType.GOOGLE_MAPS,
        source_ref="ref-1",
        name="Acme Dental",
        website=Website(website) if website else None,
    )


@pytest.mark.parametrize(
    "again",
    [
        "http://acme.example",  # scheme change
        "https://www.acme.example/",  # www. prefix
        "https://acme.example/?utm_source=google&utm_medium=maps",  # tracking params
        "https://acme.example/contact-us",  # another page of the same site
    ],
)
async def test_a_trivial_url_change_keeps_the_enrichment(
    lead_repo: SqlLeadRepository, again: str
) -> None:
    await lead_repo.upsert(
        _lead("https://acme.example").enriched_with(
            (EmailAddress("info@acme.example"),), socials={"facebook": "https://fb.com/acme"}
        )
    )

    stored = await lead_repo.upsert(_lead(again).enrichment_failed())

    assert stored.emails == (EmailAddress("info@acme.example"),)
    assert stored.socials == {"facebook": "https://fb.com/acme"}
    assert stored.status is LeadStatus.ENRICHED


async def test_a_different_domain_is_still_a_change(lead_repo: SqlLeadRepository) -> None:
    await lead_repo.upsert(
        _lead("https://acme.example").enriched_with(
            (EmailAddress("info@acme.example"),), socials={}
        )
    )

    stored = await lead_repo.upsert(_lead("https://acme-dental.example").enrichment_failed())

    assert stored.emails == ()
    assert stored.status is LeadStatus.ENRICHMENT_FAILED


async def test_a_first_website_on_a_row_without_one_is_a_change(
    lead_repo: SqlLeadRepository,
) -> None:
    await lead_repo.upsert(_lead(None).enriched_with((EmailAddress("x@mail.example"),), socials={}))

    stored = await lead_repo.upsert(_lead("https://acme.example").enrichment_failed())

    assert stored.emails == ()


async def test_the_site_read_holds_the_write_lock(tmp_path: Path) -> None:
    path = tmp_path / "leads.sqlite"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine)
    other = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        async with factory() as session, session.begin():
            await session.execute(_lock_and_read_site("f" * 64))
            # Another writer cannot start until this transaction ends, so the
            # website just read cannot change before the upsert.
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")  # released on commit
        other.execute("ROLLBACK")
    finally:
        other.close()
        await engine.dispose()
