"""Integration tests for the SQLite repositories.

These run against a real (in-memory) SQLite database with the real schema, so
they exercise the actual SQL -- the ``ON CONFLICT`` upsert, the cascade, the
filters -- not a mock of it. The database is created fresh per test from the ORM
metadata, so nothing leaks between cases.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.domain.entities import Lead, SearchJob, SearchQuery
from app.domain.enums import JobStatus, LeadStatus, SourceType
from app.domain.value_objects import EmailAddress, Fingerprint, PhoneNumber, Website
from app.infrastructure.db.engine import Database, create_database
from app.infrastructure.db.models import LeadORM
from app.infrastructure.repositories import SqlJobRepository, SqlLeadRepository

pytestmark = pytest.mark.integration

_NOW = datetime(2026, 7, 15, 12, 0, 0, tzinfo=UTC)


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


def make_lead(ref: str, **overrides: object) -> Lead:
    defaults: dict[str, object] = {
        "fingerprint": Fingerprint.of("google_maps", ref),
        "source": SourceType.GOOGLE_MAPS,
        "source_ref": ref,
        "name": "Acme Dental",
    }
    defaults.update(overrides)
    return Lead(**defaults)  # type: ignore[arg-type]


class TestLeadUpsert:
    async def test_a_new_lead_is_inserted_with_identity_and_timestamps(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        stored = await lead_repo.upsert(make_lead("ref-1"))

        assert stored.lead_id is not None
        assert stored.created_at is not None
        assert stored.updated_at is not None
        assert stored.created_at.tzinfo is not None

    async def test_upserting_the_same_fingerprint_updates_in_place(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        first = await lead_repo.upsert(make_lead("ref-1", name="Old Name", city="Jaipur"))
        second = await lead_repo.upsert(make_lead("ref-1", name="New Name", city="Udaipur"))

        # Same row, refreshed -- not a duplicate.
        assert second.lead_id == first.lead_id
        assert second.name == "New Name"
        assert second.city == "Udaipur"
        assert await lead_repo.count() == 1

    async def test_created_at_survives_an_update_but_updated_at_moves(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        first = await lead_repo.upsert(make_lead("ref-1"))
        second = await lead_repo.upsert(make_lead("ref-1", name="Renamed"))

        assert first.updated_at is not None
        assert second.updated_at is not None
        assert second.created_at == first.created_at
        assert second.updated_at >= first.updated_at

    async def test_the_full_lead_round_trips(self, lead_repo: SqlLeadRepository) -> None:
        lead = make_lead(
            "ref-1",
            category="dentist",
            phone=PhoneNumber("+919876543210"),
            website=Website("https://acme.example"),
            emails=(EmailAddress("info@acme.example"), EmailAddress("sales@acme.example")),
            socials={"instagram": "https://instagram.com/acme", "whatsapp": "https://wa.me/91987"},
            address="1 Main St",
            city="Jaipur",
            rating=4.5,
            reviews_count=120,
            status=LeadStatus.ENRICHED,
        )
        await lead_repo.upsert(lead)

        fetched = await lead_repo.get_by_fingerprint(lead.fingerprint)
        assert fetched is not None
        assert fetched.phone == PhoneNumber("+919876543210")
        assert fetched.website == Website("https://acme.example")
        assert fetched.rating == 4.5
        assert fetched.status is LeadStatus.ENRICHED
        assert fetched.socials == {
            "instagram": "https://instagram.com/acme",
            "whatsapp": "https://wa.me/91987",
        }


class TestLeadEmails:
    async def test_emails_are_stored_ordered_and_mirrored_to_the_flat_column(
        self, lead_repo: SqlLeadRepository, database: Database
    ) -> None:
        lead = make_lead(
            "ref-1",
            emails=(EmailAddress("info@acme.example"), EmailAddress("sales@acme.example")),
        )
        stored = await lead_repo.upsert(lead)

        # The one-to-many table preserves order...
        assert stored.emails == (
            EmailAddress("info@acme.example"),
            EmailAddress("sales@acme.example"),
        )
        assert stored.primary_email == EmailAddress("info@acme.example")

        # ...and the flat column mirrors the primary, for join-free export.
        async with database.session() as session:
            flat = (
                await session.execute(select(LeadORM.email).where(LeadORM.id == stored.lead_id))
            ).scalar_one()
        assert flat == "info@acme.example"

    async def test_an_upsert_replaces_the_previous_email_set(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        await lead_repo.upsert(make_lead("ref-1", emails=(EmailAddress("old@acme.example"),)))
        stored = await lead_repo.upsert(
            make_lead("ref-1", emails=(EmailAddress("new@acme.example"),))
        )

        assert stored.emails == (EmailAddress("new@acme.example"),)

    async def test_a_failed_re_enrichment_keeps_the_emails_already_found(
        self, lead_repo: SqlLeadRepository, database: Database
    ) -> None:
        # Run 1 enriched the lead; run 2 found it again while the site was down.
        first = make_lead("ref-1").enriched_with(
            (EmailAddress("info@acme.example"),), socials={"facebook": "https://fb.com/acme"}
        )
        await lead_repo.upsert(first)
        stored = await lead_repo.upsert(
            make_lead("ref-1", name="Acme Dental Care").enrichment_failed()
        )

        assert stored.name == "Acme Dental Care"  # business details still refresh
        assert stored.emails == (EmailAddress("info@acme.example"),)
        assert stored.socials == {"facebook": "https://fb.com/acme"}
        assert stored.status is LeadStatus.ENRICHED  # not demoted
        async with database.session() as session:
            flat = (
                await session.execute(select(LeadORM.email).where(LeadORM.id == stored.lead_id))
            ).scalar_one()
        assert flat == "info@acme.example"

    async def test_an_unenriched_re_scrape_keeps_the_emails_already_found(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        await lead_repo.upsert(
            make_lead("ref-1").enriched_with((EmailAddress("info@acme.example"),), socials={})
        )
        stored = await lead_repo.upsert(make_lead("ref-1"))  # NEW: enrichment off

        assert stored.emails == (EmailAddress("info@acme.example"),)
        assert stored.status is LeadStatus.ENRICHED

    async def test_a_later_failure_does_not_mask_a_first_success_either_way(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        # Failed first, enriched later: the new data and status win.
        await lead_repo.upsert(make_lead("ref-1").enrichment_failed())
        stored = await lead_repo.upsert(
            make_lead("ref-1").enriched_with((EmailAddress("new@acme.example"),), socials={})
        )

        assert stored.emails == (EmailAddress("new@acme.example"),)
        assert stored.status is LeadStatus.ENRICHED

    async def test_a_lead_can_have_no_emails(self, lead_repo: SqlLeadRepository) -> None:
        stored = await lead_repo.upsert(make_lead("ref-1"))

        assert stored.emails == ()
        assert stored.primary_email is None


class TestContactDetailsAreNotDowngraded:
    async def test_a_list_card_rescrape_keeps_phone_website_and_address(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        # Run 1 had the detail page; run 2 only the list card (detail budget spent).
        await lead_repo.upsert(
            make_lead(
                "ref-1",
                phone=PhoneNumber("+919876543210"),
                website=Website("https://acme.example"),
                address="1 Main St",
            )
        )
        stored = await lead_repo.upsert(make_lead("ref-1", name="Acme Dental Care"))

        assert stored.name == "Acme Dental Care"
        assert stored.phone == PhoneNumber("+919876543210")
        assert stored.website == Website("https://acme.example")
        assert stored.address == "1 Main St"

    async def test_new_contact_details_still_replace_old_ones(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        await lead_repo.upsert(make_lead("ref-1", phone=PhoneNumber("+919876543210")))
        stored = await lead_repo.upsert(make_lead("ref-1", phone=PhoneNumber("+919811111111")))
        assert stored.phone == PhoneNumber("+919811111111")


class TestWebsiteChange:
    async def test_a_new_website_drops_the_old_sites_emails_and_socials(
        self, lead_repo: SqlLeadRepository, database: Database
    ) -> None:
        await lead_repo.upsert(
            make_lead("ref-1", website=Website("https://old.example")).enriched_with(
                (EmailAddress("info@old.example"),), socials={"facebook": "https://fb.com/old"}
            )
        )
        # Run 2: a different site, which could not be enriched this time.
        stored = await lead_repo.upsert(
            make_lead("ref-1", website=Website("https://new.example")).enrichment_failed()
        )

        assert stored.website == Website("https://new.example")
        assert stored.emails == ()
        assert stored.socials == {}
        assert stored.status is LeadStatus.ENRICHMENT_FAILED  # not ENRICHED for the new site
        async with database.session() as session:
            flat = (
                await session.execute(select(LeadORM.email).where(LeadORM.id == stored.lead_id))
            ).scalar_one()
        assert flat is None

    async def test_a_new_website_with_emails_takes_them(self, lead_repo: SqlLeadRepository) -> None:
        await lead_repo.upsert(
            make_lead("ref-1", website=Website("https://old.example")).enriched_with(
                (EmailAddress("info@old.example"),), socials={}
            )
        )
        stored = await lead_repo.upsert(
            make_lead("ref-1", website=Website("https://new.example")).enriched_with(
                (EmailAddress("hi@new.example"),), socials={}
            )
        )
        assert stored.emails == (EmailAddress("hi@new.example"),)

    @pytest.mark.parametrize("again", ["https://acme.example", "https://ACME.example/", None])
    async def test_the_same_or_a_missing_website_keeps_the_enrichment(
        self, lead_repo: SqlLeadRepository, again: str | None
    ) -> None:
        await lead_repo.upsert(
            make_lead("ref-1", website=Website("https://acme.example")).enriched_with(
                (EmailAddress("info@acme.example"),), socials={"facebook": "https://fb.com/acme"}
            )
        )
        rescraped = make_lead("ref-1", website=Website(again) if again else None)
        stored = await lead_repo.upsert(rescraped.enrichment_failed())

        assert stored.emails == (EmailAddress("info@acme.example"),)
        assert stored.socials == {"facebook": "https://fb.com/acme"}
        assert stored.status is LeadStatus.ENRICHED


class TestLeadQueries:
    async def test_get_by_id_and_fingerprint_return_none_when_absent(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        assert await lead_repo.get_by_id(999) is None
        assert await lead_repo.get_by_fingerprint(Fingerprint.of("nope")) is None

    async def test_list_filters_by_city_and_category_and_status(
        self, lead_repo: SqlLeadRepository
    ) -> None:
        await lead_repo.upsert(make_lead("a", city="Jaipur", category="dentist"))
        await lead_repo.upsert(make_lead("b", city="Jaipur", category="plumber"))
        await lead_repo.upsert(make_lead("c", city="Udaipur", category="dentist"))

        by_city = await lead_repo.list_leads(city="Jaipur", limit=10, offset=0)
        assert {lead.source_ref for lead in by_city} == {"a", "b"}

        by_category = await lead_repo.list_leads(category="dentist", limit=10, offset=0)
        assert {lead.source_ref for lead in by_category} == {"a", "c"}

        assert await lead_repo.count(city="Jaipur") == 2
        assert await lead_repo.count() == 3

    async def test_list_paginates_newest_first(self, lead_repo: SqlLeadRepository) -> None:
        for ref in ("a", "b", "c"):
            await lead_repo.upsert(make_lead(ref))

        page = await lead_repo.list_leads(limit=2, offset=0)
        assert [lead.source_ref for lead in page] == ["c", "b"]

        second_page = await lead_repo.list_leads(limit=2, offset=2)
        assert [lead.source_ref for lead in second_page] == ["a"]


def make_job(job_id: str = "job-1", status: JobStatus = JobStatus.PENDING) -> SearchJob:
    query = SearchQuery(category="dentist", location="Jaipur", max_results=50)
    return SearchJob(job_id=job_id, query=query, status=status, created_at=_NOW)


class TestJobRepository:
    async def test_create_then_get_round_trips(self, job_repo: SqlJobRepository) -> None:
        job = make_job()
        await job_repo.create(job)

        fetched = await job_repo.get("job-1")
        assert fetched is not None
        assert fetched.status is JobStatus.PENDING
        assert fetched.query.category == "dentist"
        assert fetched.query.providers == (SourceType.GOOGLE_MAPS,)
        assert fetched.created_at == _NOW

    async def test_get_is_none_for_an_unknown_job(self, job_repo: SqlJobRepository) -> None:
        assert await job_repo.get("nope") is None

    async def test_update_persists_a_state_transition(self, job_repo: SqlJobRepository) -> None:
        await job_repo.create(make_job())
        running = make_job().start(_NOW).report_progress(7, message="7 found")
        await job_repo.update(running)

        fetched = await job_repo.get("job-1")
        assert fetched is not None
        assert fetched.status is JobStatus.RUNNING
        assert fetched.leads_found == 7
        assert fetched.message == "7 found"
        assert fetched.started_at == _NOW

    async def test_updating_an_unknown_job_raises(self, job_repo: SqlJobRepository) -> None:
        with pytest.raises(KeyError):
            await job_repo.update(make_job(job_id="ghost"))

    async def test_list_recent_returns_newest_first(self, job_repo: SqlJobRepository) -> None:
        await job_repo.create(make_job("job-1", status=JobStatus.COMPLETED))
        # A later creation timestamp must sort ahead.
        later = SearchJob(
            job_id="job-2",
            query=SearchQuery(category="plumber", location="Jaipur", max_results=10),
            status=JobStatus.PENDING,
            created_at=datetime(2026, 7, 15, 13, 0, 0, tzinfo=UTC),
        )
        await job_repo.create(later)

        recent = await job_repo.list_recent(limit=10)
        assert [job.job_id for job in recent] == ["job-2", "job-1"]


class TestJobFinish:
    async def test_the_final_write_lands_only_over_a_running_row(
        self, job_repo: SqlJobRepository
    ) -> None:
        await job_repo.create(make_job())
        running = make_job().start(_NOW)
        await job_repo.update(running)
        # Another process (restart recovery) closed it first.
        recovered = running.report_progress(4).complete_partial(
            _NOW, leads_found=4, message="Interrupted by a service restart."
        )
        await job_repo.update(recovered)

        late = running.fail(_NOW, error_code="INTERNAL_ERROR", error_message="late")
        assert await job_repo.finish(late) is False
        fetched = await job_repo.get("job-1")
        assert fetched is not None
        assert fetched.status is JobStatus.PARTIAL
        assert fetched.leads_found == 4

    async def test_a_running_job_is_finished(self, job_repo: SqlJobRepository) -> None:
        await job_repo.create(make_job())
        running = make_job().start(_NOW)
        await job_repo.update(running)
        assert await job_repo.finish(running.complete(_NOW, leads_found=2)) is True
        fetched = await job_repo.get("job-1")
        assert fetched is not None
        assert fetched.status is JobStatus.COMPLETED


class TestJobProgressWrite:
    async def test_progress_is_written_only_while_running(self, job_repo: SqlJobRepository) -> None:
        await job_repo.create(make_job())
        running = make_job().start(_NOW)
        await job_repo.update(running)

        assert await job_repo.update_progress(running.report_progress(3)) is True
        closed = running.report_progress(3).fail(
            _NOW, error_code="JOB_INTERRUPTED", error_message="x"
        )
        await job_repo.update(closed)
        assert await job_repo.update_progress(running.report_progress(9)) is False

        fetched = await job_repo.get("job-1")
        assert fetched is not None
        assert fetched.status is JobStatus.FAILED  # the late tick did not reopen it
        assert fetched.leads_found == 3
