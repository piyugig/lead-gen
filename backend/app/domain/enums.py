"""Domain enumerations.

`HealthStatus` (Step 1) describes the health subsystem. `LeadStatus`,
`JobStatus` and `SourceType` (Step 2) describe leads, search jobs, and the
providers leads are scraped from. All are `StrEnum`, so their members serialise
to plain strings on the wire and store as plain strings in SQLite -- no adapter
in between has to know they are enums.
"""

from __future__ import annotations

from enum import StrEnum


class HealthStatus(StrEnum):
    """The health of a single component, or of the system as a whole.

    Three states, not two, because the distinction matters operationally:

    * `HEALTHY`   -- everything works.
    * `DEGRADED`  -- something is wrong but the service can still do useful
                     work. Example: the export directory is not writable, so
                     scraping succeeds but CSV export will fail. The user should
                     be warned, not blocked.
    * `UNHEALTHY` -- the service cannot fulfil its purpose. Example: the
                     database is unreachable. Nothing can be saved.

    The Chrome extension renders these as a green / amber / red dot.
    """

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"

    @property
    def severity(self) -> int:
        """Rank used to aggregate component statuses into a system status.

        Higher is worse; the system's status is the worst of its components.
        """
        return _SEVERITY[self]

    @classmethod
    def worst(cls, statuses: list[HealthStatus] | tuple[HealthStatus, ...]) -> HealthStatus:
        """Return the most severe status in the collection.

        An empty collection is HEALTHY: a system with nothing to check has
        nothing wrong with it.
        """
        if not statuses:
            return cls.HEALTHY
        return max(statuses, key=lambda status: status.severity)


_SEVERITY: dict[HealthStatus, int] = {
    HealthStatus.HEALTHY: 0,
    HealthStatus.DEGRADED: 1,
    HealthStatus.UNHEALTHY: 2,
}


class LeadStatus(StrEnum):
    """Where a lead sits in the scrape-then-enrich pipeline.

    * `NEW`               -- scraped and stored, not yet enriched.
    * `ENRICHED`          -- the business website was visited and at least the
                             enrichment attempt succeeded (it may still have
                             found no email; absence of an email is a fact about
                             the business, not a failure of the process).
    * `ENRICHMENT_FAILED` -- the website was unreachable or unparseable. The lead
                             is kept regardless: a name and phone with no email is
                             still a usable lead.
    """

    NEW = "new"
    ENRICHED = "enriched"
    ENRICHMENT_FAILED = "enrichment_failed"


class JobStatus(StrEnum):
    """The lifecycle of an asynchronous `POST /search` job.

    The client submits a search, receives ``202 + job_id``, and polls until the
    status is terminal. `PARTIAL` is the state that makes streaming worthwhile:
    a CAPTCHA halfway through a scrape finalises the job as `PARTIAL` with every
    lead found so far kept, rather than discarding the run as `FAILED`.
    """

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        """Whether the job has finished and will never change status again."""
        return self in _TERMINAL_JOB_STATUSES

    @property
    def is_successful(self) -> bool:
        """Whether the job produced usable results (`COMPLETED` or `PARTIAL`)."""
        return self in _SUCCESSFUL_JOB_STATUSES


_TERMINAL_JOB_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.COMPLETED,
        JobStatus.PARTIAL,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
    }
)

_SUCCESSFUL_JOB_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.COMPLETED,
        JobStatus.PARTIAL,
    }
)


class SourceType(StrEnum):
    """The provider a lead was scraped from.

    `GOOGLE_MAPS` was the Phase-1 provider; `OPEN_STREET_MAP` (Milestone 3) is a
    free, legal HTTP source; `JUST_DIAL` is a planned directory adapter and
    `MANUAL` covers a future "add a lead by hand" path. They are declared here so
    the fingerprinting and storage layers have a stable vocabulary to key on,
    exactly as the error codes are declared ahead of the steps that raise them.

    `GOOGLE_MAPS_CLIENT` (Milestone 7) reads the same source as `GOOGLE_MAPS` but
    from **the user's own browser** instead of the server's: the extension does
    the fetching and posts what it saw back. It is a separate member rather than a
    flag on `GOOGLE_MAPS` because the two produce different `source_ref`
    namespaces and therefore different fingerprints -- treating them as one source
    would silently merge records whose identities we cannot prove are the same.

    `GOOGLE_PLACES` reads Google's place data through the official, paid Places
    API (New) instead of a rendered page: no browser, no CAPTCHA, about a second
    per area. Its `source_ref` is the API's place id, a different namespace again.
    """

    GOOGLE_MAPS = "google_maps"
    GOOGLE_MAPS_CLIENT = "google_maps_client"
    GOOGLE_PLACES = "google_places"
    OPEN_STREET_MAP = "open_street_map"
    JUST_DIAL = "just_dial"
    MANUAL = "manual"
