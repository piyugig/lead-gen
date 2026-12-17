"""Persistence ports.

The application talks to storage only through these interfaces. The SQLite
adapters that implement them live in `app.infrastructure.repositories` (Step 2b)
and are handed to services by the container, so a service is testable against an
in-memory fake and the database can be swapped for Postgres without a line of
business logic changing.

Two ports, because leads and jobs have genuinely different access patterns: a
lead is *upserted* by fingerprint and read back in filtered, paginated pages; a
job is created once and then transitions through states, read back by its id.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from app.domain.entities import GeoPoint, Lead, Location, SearchJob
from app.domain.enums import JobStatus, LeadStatus
from app.domain.value_objects import Fingerprint


class LeadRepositoryPort(ABC):
    """Stores and retrieves deduplicated leads."""

    @abstractmethod
    async def upsert(self, lead: Lead) -> Lead:
        """Insert the lead, or merge it onto the existing row with the same
        fingerprint.

        This is the single write path for scraped leads: because the adapter
        keys on `Lead.fingerprint`, re-running a search never creates duplicate
        rows, it refreshes the ones already there. Returns the persisted lead
        with `lead_id`, `created_at` and `updated_at` populated.
        """

    @abstractmethod
    async def get_by_id(self, lead_id: int) -> Lead | None:
        """Return the lead with this surrogate id, or `None` if there is none."""

    @abstractmethod
    async def get_by_fingerprint(self, fingerprint: Fingerprint) -> Lead | None:
        """Return the lead with this fingerprint, or `None`.

        This is what `upsert` consults to decide insert-vs-merge, and what a
        future manual "add lead" path checks before raising `DuplicateLeadError`.
        """

    @abstractmethod
    async def list_leads(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        status: LeadStatus | None = None,
        limit: int,
        offset: int,
    ) -> Sequence[Lead]:
        """Return a filtered, paginated page of leads, newest first.

        A `None` filter means "do not constrain on this field". `limit` and
        `offset` are required: the caller (the `/results` endpoint) always knows
        its page size, and an unbounded query against a scraped table is a
        footgun, not a convenience.
        """

    @abstractmethod
    async def count(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        status: LeadStatus | None = None,
    ) -> int:
        """Count leads matching the same filters as `list_leads`.

        Kept separate from `list_leads` so a page can report a total without
        loading every row, which is what the extension needs to paginate.
        """


class JobRepositoryPort(ABC):
    """Persists the state of asynchronous search jobs."""

    @abstractmethod
    async def create(self, job: SearchJob) -> None:
        """Record a newly submitted job in its initial `PENDING` state.

        Persisting the job before the runner touches it is what lets the client
        poll immediately after receiving its ``202 + job_id``, and what lets an
        in-flight job survive being read from a different request.
        """

    @abstractmethod
    async def update(self, job: SearchJob) -> None:
        """Overwrite the stored job with this newer state.

        The domain guarantees the transition was legal (see `SearchJob`); the
        adapter's job is only to make the new state durable.
        """

    async def transition(self, job: SearchJob, *, expected: JobStatus) -> bool:
        """Write this job's new state, but only if the stored row is still `expected`.

        Returns False when the stored job has already moved on, so a start or a
        restart-recovery close can never overwrite what another process wrote in
        between (a rolling deploy runs two processes against one database).
        Adapters that can make the write conditional should override this.
        """
        await self.update(job)
        return True

    async def update_progress(self, job: SearchJob) -> bool:
        """Write a running job's progress, but only while it is still `RUNNING`.

        Returns False when the stored job has already left `RUNNING` (another
        process closed it, e.g. restart recovery during a rolling deploy), so a
        late progress tick can never flip a finished job back to running.
        Adapters that can make the write conditional should override this.
        """
        await self.update(job)
        return True

    async def finish(self, job: SearchJob) -> bool:
        """Write a job's terminal state, but only over a stored `RUNNING` row.

        Returns False when the stored job has already left `RUNNING` (restart
        recovery in another process closed it first), so this run's outcome never
        overwrites that one. Adapters that can make the write conditional should
        override this.
        """
        await self.update(job)
        return True

    @abstractmethod
    async def get(self, job_id: str) -> SearchJob | None:
        """Return the job with this id, or `None` -- the `/search/{id}` read."""

    @abstractmethod
    async def list_recent(self, *, limit: int, owner_id: str | None = None) -> Sequence[SearchJob]:
        """Return the most recently created jobs, newest first.

        `owner_id` scopes the list to one user's jobs (Milestone 6 multi-tenancy);
        ``None`` returns every job (unscoped).
        """

    @abstractmethod
    async def list_unfinished(self) -> Sequence[SearchJob]:
        """Return every job still `PENDING` or `RUNNING`.

        Read once at startup: the run queue lives in memory, so after a restart
        these jobs have no task behind them and must be closed out.
        """


class JobLeadRepositoryPort(ABC):
    """Records which leads a search job produced, and reads them back.

    Leads are deduplicated across runs (one row per fingerprint), so a job's own
    results are recovered through this association rather than from the leads table
    directly -- that is what makes the `/results` and `/export` endpoints job-scoped.
    """

    @abstractmethod
    async def link(self, job_id: str, lead_id: int) -> None:
        """Associate a persisted lead with the job that produced it.

        Idempotent: linking the same lead to the same job twice is a no-op, so the
        runner can link on every upsert without guarding against re-discovery.
        """

    @abstractmethod
    async def list_for_job(
        self, job_id: str, *, limit: int | None = None, offset: int = 0
    ) -> Sequence[Lead]:
        """Return the job's leads, in the order they were discovered.

        `limit=None` returns every lead from `offset` on. Callers that read a whole
        job in one go (the export, the n8n flow) rely on that default.
        """

    async def count_for_job(self, job_id: str) -> int:
        """How many leads are linked to the job. Adapters should count in place."""
        return len(await self.list_for_job(job_id))


class LocationRepositoryPort(ABC):
    """Reads the India-Post pincode/area catalogue (reference data).

    Read-only: the catalogue is loaded once by the seeder and never mutated at
    runtime. It backs pincode<->area autofill in the extension, the whole-city
    expansion that fans a search across a district's localities, and -- from
    Milestone 5 -- the coordinate-anchored nearest-first expansion that keeps a
    search growing outward until it reaches the requested lead count.
    """

    @abstractmethod
    async def find_by_pincode(self, pincode: str) -> Sequence[Location]:
        """Return every locality registered under this pincode (may be several)."""

    @abstractmethod
    async def search_areas(
        self, query: str, *, limit: int, country: str | None = None
    ) -> Sequence[Location]:
        """Return localities whose area name matches `query`, best-prefix first.

        Powers the area autocomplete: a prefix match ranks above a contained
        match, so typing "malv" surfaces "Malviya Nagar" before "Xmalv". `limit`
        is required -- an unbounded LIKE over 150k rows is a footgun.

        `country` ("IN"/"US", case-insensitive) narrows the search to one
        country's rows, inferred from pincode length -- there is no country column,
        so a 6-digit pincode is India and a 5-digit one a US ZIP. Absent or
        unrecognised, it imposes no filter (the backward-compatible default).
        """

    @abstractmethod
    async def list_cities(
        self, query: str, *, limit: int, country: str | None = None
    ) -> Sequence[Location]:
        """Return distinct cities (districts) whose name matches `query`.

        Powers the *city* autocomplete: like `search_areas` but ranked over the
        district name, with one representative locality per ``(district, state)``
        (the district's smallest pincode) so a district appears once however many
        localities it holds. A blank query returns the first `limit` districts.
        `country` filters by pincode length exactly as `search_areas` does.
        """

    @abstractmethod
    async def find_district(
        self, name: str, *, country: str | None = None
    ) -> tuple[str, str] | None:
        """Resolve a city/district NAME to its ``(district, state)``, or `None`.

        An exact (case-insensitive) match wins over a mere prefix match, so
        "Jaipur" beats "Jaipur Rural". Used by the whole-city expansion to place a
        search the user submitted as a plain city name (no pincode). `country`
        filters by pincode length as elsewhere.
        """

    @abstractmethod
    async def list_by_district(self, district: str, state: str) -> Sequence[Location]:
        """Return every distinct pincode/area in a district -- the city expansion.

        Used by the multi-area search to turn "Jaipur" into the list of localities
        to scrape. Matched case-insensitively on district + state together, because
        a district name is only unique within its state.
        """

    @abstractmethod
    async def origin_of(self, location: str, *, country: str | None = None) -> GeoPoint | None:
        """Resolve a submitted location to a geographic origin, or `None`.

        The anchor for a nearest-first expansion (Milestone 5). A six-digit pincode
        in the text wins (exact coordinate); failing that a bare city/district name
        resolves to a representative coordinate; failing that an area name does.
        Returns a `GeoPoint` (coordinate + the origin's own district/state), or
        `None` when nothing with a coordinate matches. `country` ("IN"/"US") filters
        by pincode length exactly as the autocomplete methods do.
        """

    @abstractmethod
    async def nearest_areas(
        self,
        origin: GeoPoint,
        *,
        limit: int,
        exclude: set[str],
        same_district: str | None = None,
        max_radius_km: float | None = None,
        country: str | None = None,
    ) -> Sequence[Location]:
        """Return distinct localities nearest to `origin`, closest first.

        The expansion's supply of areas to scrape. Ranked by great-circle distance
        from `origin`; one row per locality (`Location.key`); any key in `exclude`
        (already scraped) is dropped. `same_district` constrains the pull to the
        origin's own city (Phase 1, city-first); left `None` it crosses district and
        city lines freely (Phase 2). `max_radius_km` bounds how far the search
        reaches (``None`` = unbounded, used within a single city); `country` filters
        by pincode length. Rows without a coordinate never appear.
        """

    @abstractmethod
    async def count(self) -> int:
        """Total catalogue rows -- lets the seeder decide whether it must load."""
