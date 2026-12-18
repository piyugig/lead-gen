"""Domain entities.

Plain, immutable dataclasses. They are not Pydantic models and not ORM rows --
those are *representations* of an entity at a boundary (the wire, the database),
and they live in `app.schemas` and `app.infrastructure.db.models` respectively.

Keeping them separate costs a mapping function and buys the freedom to change
the database schema without changing the API contract, and vice versa.

Step 1 defines the health entities. Step 2 adds the leads domain: `RawBusiness`
(the messy edge, straight off a scraper), `Lead` (the cleaned, deduplicated
record), `SearchQuery` (validated user input), and `SearchJob` (the state
machine behind the asynchronous search endpoint).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from app.domain.enums import HealthStatus, JobStatus, LeadStatus, SourceType
from app.domain.errors import (
    IllegalJobTransitionError,
    InvalidLeadError,
    InvalidSearchQueryError,
)
from app.domain.value_objects import EmailAddress, Fingerprint, PhoneNumber, Website


@dataclass(frozen=True, slots=True)
class ComponentHealth:
    """The outcome of checking one component.

    Attributes:
        name: Stable identifier for the component, e.g. "filesystem".
        status: The component's health.
        detail: A short human-readable explanation. For a healthy component this
            is a confirmation; for a failing one it must say *what* is wrong and
            ideally what to do about it.
        latency_ms: How long the check took. A check that is technically passing
            but taking two seconds is a problem in the making.
        metadata: Structured facts about the component, e.g. the resolved paths
            that were probed.
    """

    name: str
    status: HealthStatus
    detail: str
    latency_ms: float
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def is_healthy(self) -> bool:
        return self.status is HealthStatus.HEALTHY


@dataclass(frozen=True, slots=True)
class SystemHealth:
    """The aggregate health of the service, as reported by GET /api/v1/health."""

    status: HealthStatus
    version: str
    environment: str
    uptime_seconds: float
    checked_at: datetime
    components: tuple[ComponentHealth, ...]

    @property
    def is_serving(self) -> bool:
        """Whether the service can still do useful work.

        `DEGRADED` counts as serving: the extension shows an amber dot and lets
        the user proceed, rather than locking them out of a service that mostly
        works.
        """
        return self.status is not HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Leads
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RawBusiness:
    """A single business exactly as a scraper yielded it -- the untrusted edge.

    Every field but the source and name is optional and un-normalised, because a
    scraper takes whatever the page happens to show. Turning this into a `Lead`
    -- parsing the phone into E.164, validating the email, computing the
    fingerprint -- is the job of the mapper in the scraping module, which is
    also the only place that knows the target region. Keeping raw strings here
    means a single malformed phone number never aborts a whole scrape.

    Attributes:
        source: Which provider produced this record.
        name: The business name. The one field a result is useless without.
        source_ref: The provider's own stable id for the business, if any. When
            present it is the strongest deduplication key.
        raw_phone / raw_website: As shown on the page, before normalisation.
        extra: Provider-specific facts we do not model as first-class fields yet
            (price level, opening hours, ...), kept so nothing is silently lost.
    """

    source: SourceType
    name: str
    source_ref: str | None = None
    category: str | None = None
    raw_phone: str | None = None
    raw_website: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    rating: float | None = None
    reviews_count: int | None = None
    extra: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Lead:
    """A cleaned, deduplicated business lead -- the core entity of the system.

    A lead carries validated value objects (`PhoneNumber`, `EmailAddress`,
    `Website`) rather than raw strings, and a `Fingerprint` that is its stable
    identity across scrapes: two runs that find the same business produce leads
    with the same fingerprint, which the repository upserts onto one row.

    Emails are a tuple because a business can legitimately have several
    (``info@``, ``sales@``). `primary_email` -- the first discovered -- is what
    the flat ``leads.email`` column stores for easy CSV export; the full tuple
    maps to the ``lead_emails`` table. The entity therefore holds the emails
    once and derives the primary, so the two can never drift apart.

    `lead_id`, `created_at` and `updated_at` are `None` until the repository has
    persisted the lead and can fill them in; the domain never invents them.
    """

    fingerprint: Fingerprint
    source: SourceType
    name: str
    category: str | None = None
    phone: PhoneNumber | None = None
    emails: tuple[EmailAddress, ...] = ()
    # Social / contact profiles discovered on the website during enrichment, keyed
    # by platform ("instagram", "whatsapp", "linkedin", "facebook", "twitter",
    # "youtube"). A plain map rather than typed fields so a new platform is a
    # data change, not a schema change -- the same reasoning as `RawBusiness.extra`.
    socials: Mapping[str, str] = field(default_factory=dict)
    website: Website | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    rating: float | None = None
    reviews_count: int | None = None
    source_ref: str | None = None
    status: LeadStatus = LeadStatus.NEW
    lead_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise InvalidLeadError(self.name, reason="name must not be blank")
        # Drop duplicate emails while preserving discovery order, so the primary
        # email stays stable and lead_emails never carries the same row twice.
        if len(set(self.emails)) != len(self.emails):
            deduped = tuple(dict.fromkeys(self.emails))
            object.__setattr__(self, "emails", deduped)

    @property
    def primary_email(self) -> EmailAddress | None:
        """The first email found, mirrored into the flat ``leads.email`` column."""
        return self.emails[0] if self.emails else None

    @property
    def is_enriched(self) -> bool:
        return self.status is LeadStatus.ENRICHED

    def enriched_with(
        self,
        emails: Sequence[EmailAddress],
        *,
        socials: Mapping[str, str] | None = None,
    ) -> Lead:
        """Return a copy marked `ENRICHED`, carrying the discovered emails and socials.

        Enrichment succeeding with zero emails (or zero socials) is still success:
        the website was reachable, it simply published no contact of that kind. The
        lead becomes `ENRICHED` either way; only an unreachable site yields
        `enrichment_failed()`.
        """
        return replace(
            self,
            emails=tuple(emails),
            socials=dict(socials) if socials else {},
            status=LeadStatus.ENRICHED,
        )

    def enrichment_failed(self) -> Lead:
        """Return a copy marked `ENRICHMENT_FAILED`, keeping every other field."""
        return replace(self, status=LeadStatus.ENRICHMENT_FAILED)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SearchQuery:
    """A validated search request: what to look for, where, and how much.

    `max_results` is required and has no default. The ceiling on a scrape is an
    operational choice that belongs to configuration and reaches the domain
    through the API layer -- burying a default like ``50`` in the entity is the
    hidden-tunable this project exists to avoid.

    `expand` expresses *intent*: keep growing the search outward across the nearest
    localities until it reaches `max_results`, rather than scraping only the given
    location (whose single provider query tops out near ~100 results). It defaults
    to ``True`` -- auto-expansion is what a user asking for a large number expects;
    ``False`` is the explicit "only this exact location" escape hatch. The expansion
    itself -- resolving an origin and ranking nearby areas -- needs the location
    catalogue and so lives in the job runner, not here; the domain only records that
    the user asked for it.
    """

    category: str
    location: str
    max_results: int
    providers: tuple[SourceType, ...] = (SourceType.GOOGLE_MAPS,)
    expand: bool = True
    # Calling-code digits used to normalise national phone numbers into E.164
    # ("91" India, "1" USA). Chosen per search (a NY search needs "1" or its phones
    # will not parse), defaulted here to India and always set from the request/config
    # by the API layer -- the same way `default_country_code` reaches the scraper.
    country_code: str = "91"

    def __post_init__(self) -> None:
        category = self.category.strip()
        location = self.location.strip()
        if not category:
            raise InvalidSearchQueryError(self.category, reason="category is required")
        if not location:
            raise InvalidSearchQueryError(self.location, reason="location is required")
        if self.max_results <= 0:
            raise InvalidSearchQueryError(self.max_results, reason="max_results must be positive")
        if not self.providers:
            raise InvalidSearchQueryError(
                self.providers, reason="at least one provider is required"
            )
        object.__setattr__(self, "category", category)
        object.__setattr__(self, "location", location)

    @property
    def term(self) -> str:
        """The human-readable phrase a provider is searched with."""
        return f"{self.category} in {self.location}"


@dataclass(frozen=True, slots=True)
class SearchJob:
    """The state machine behind an asynchronous search.

    A job is created `PENDING`, `start()`s into `RUNNING`, and ends in exactly
    one terminal state. Every transition returns a *new* `SearchJob` (the class
    is frozen), so the job runner advances state by replacing the stored value,
    and an illegal transition -- completing a job that never started, cancelling
    one that already failed -- raises `IllegalJobTransitionError` instead of
    silently corrupting the record.

    Timestamps are passed in, never read from the clock here: a pure entity that
    calls `datetime.now()` is an entity that cannot be tested deterministically.
    """

    job_id: str
    query: SearchQuery
    status: JobStatus
    created_at: datetime
    # The authenticated user who submitted the job -- the key results/list/export are
    # scoped by (Milestone 6 multi-tenancy). "local" is the anonymous single-tenant
    # owner used when authentication is disabled.
    owner_id: str = "local"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    leads_found: int = 0
    message: str | None = None
    error_code: str | None = None
    error_message: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status.is_terminal

    @property
    def duration_seconds(self) -> float | None:
        """Wall-clock seconds from start to finish, once both are known."""
        if self.started_at is None or self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()

    def start(self, now: datetime) -> SearchJob:
        """`PENDING` -> `RUNNING`."""
        self._require(JobStatus.PENDING, action="start")
        return replace(self, status=JobStatus.RUNNING, started_at=now, message="Search started.")

    def report_progress(self, leads_found: int, *, message: str | None = None) -> SearchJob:
        """Update the running count without leaving `RUNNING`."""
        self._require(JobStatus.RUNNING, action="report progress on")
        return replace(
            self, leads_found=leads_found, message=message if message is not None else self.message
        )

    def complete(self, now: datetime, *, leads_found: int, message: str | None = None) -> SearchJob:
        """`RUNNING` -> `COMPLETED`: the scrape ran to the end cleanly.

        `message` notes something worth knowing about a successful run (e.g. a
        provider that was blocked while the others still met the target).
        """
        self._require(JobStatus.RUNNING, action="complete")
        return replace(
            self,
            status=JobStatus.COMPLETED,
            finished_at=now,
            leads_found=leads_found,
            message=message or "Search completed.",
        )

    def complete_partial(self, now: datetime, *, leads_found: int, message: str) -> SearchJob:
        """`RUNNING` -> `PARTIAL`: stopped early (e.g. a CAPTCHA), results kept."""
        self._require(JobStatus.RUNNING, action="partially complete")
        return replace(
            self,
            status=JobStatus.PARTIAL,
            finished_at=now,
            leads_found=leads_found,
            message=message,
        )

    def fail(self, now: datetime, *, error_code: str, error_message: str) -> SearchJob:
        """`RUNNING` -> `FAILED`: an unrecoverable error ended the scrape."""
        self._require(JobStatus.RUNNING, action="fail")
        return replace(
            self,
            status=JobStatus.FAILED,
            finished_at=now,
            error_code=error_code,
            error_message=error_message,
            message="Search failed.",
        )

    def cancel(self, now: datetime) -> SearchJob:
        """`PENDING` or `RUNNING` -> `CANCELLED`, at the user's request."""
        self._require(JobStatus.PENDING, JobStatus.RUNNING, action="cancel")
        return replace(
            self, status=JobStatus.CANCELLED, finished_at=now, message="Search cancelled."
        )

    def _require(self, *allowed: JobStatus, action: str) -> None:
        if self.status not in allowed:
            raise IllegalJobTransitionError(current=self.status, action=action)


@dataclass(frozen=True, slots=True)
class Location:
    """A postal locality from the India Post pincode directory -- reference data.

    A read-only catalogue row used to *target* and *expand* searches: a pincode
    resolves to its area(s), an area prefix resolves to matching pincodes, and a
    district's localities can be enumerated to fan a search across a whole city.
    It is not a business fact and never enters the `Lead` pipeline -- it only helps
    the caller decide *where* to search.

    Attributes:
        pincode: The six-digit postal code.
        area: The post-office / locality name, cleaned of its office-type suffix.
        district: The district the locality sits in.
        state: The state or union territory.
        latitude: The locality's latitude, when the catalogue carries it (Milestone
            5 reseed). ``None`` for rows loaded before coordinates were added -- they
            simply never rank in a nearest-area query until reseeded.
        longitude: The locality's longitude, or ``None`` (see ``latitude``).
    """

    pincode: str
    area: str
    district: str
    state: str
    latitude: float | None = None
    longitude: float | None = None

    @property
    def key(self) -> str:
        """A stable identity for a locality within its district.

        Area names repeat across districts ("Model Town" exists in many cities), so
        the district is folded in. Used by the expanding search (Milestone 5) to
        deduplicate areas across successive nearest-area batches -- an area already
        scraped is excluded from the next pull by this key.
        """
        return f"{self.area}|{self.district}".casefold()


@dataclass(frozen=True, slots=True)
class GeoPoint:
    """A resolved geographic origin for a search: a coordinate plus its city.

    `LocationRepositoryPort.origin_of` turns a submitted location (a pincode, an
    area, or a bare city name) into one of these, so the expanding search
    (Milestone 5) knows both where the search is centred -- ``latitude`` /
    ``longitude``, for ranking areas nearest-first -- and which ``district`` /
    ``state`` is its *own* city, so the sweep can exhaust that city before it
    spills into neighbouring ones.
    """

    latitude: float
    longitude: float
    district: str
    state: str
