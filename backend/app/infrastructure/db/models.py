"""ORM models: the database's view of the domain.

These are *representations*, not the entities themselves. `LeadORM` is how a
`Lead` looks as a row; the mapping between the two lives in `mappers.py`, and
keeping them apart is what lets the schema change without touching a business
rule. Nothing outside the infrastructure layer imports this module.

The email design realises the locked decision: a lead's emails live in the
one-to-many `lead_emails` table (the source of truth, ordered, deduplicated per
lead), while the flat `leads.email` column mirrors the primary address so CSV
export and quick filters need no join.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.db.base import Base, UtcDateTime


class LeadORM(Base):
    """A scraped, deduplicated business lead."""

    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(primary_key=True)
    # The deduplication identity. Unique, so the upsert can key on it; indexed,
    # because every write does a conflict check against it.
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    source_ref: Mapped[str | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(index=True)
    category: Mapped[str | None] = mapped_column(index=True, default=None)

    phone: Mapped[str | None] = mapped_column(default=None)
    # The primary email, mirrored from lead_emails[0] for join-free export.
    email: Mapped[str | None] = mapped_column(default=None)
    website: Mapped[str | None] = mapped_column(default=None)
    # Social / contact profiles found during enrichment, as a {platform: url} JSON
    # map (Milestone 4). A JSON column, not a child table: it is a small read-mostly
    # bag keyed by platform, mirroring the domain's `Lead.socials` Mapping.
    socials: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)

    address: Mapped[str | None] = mapped_column(default=None)
    city: Mapped[str | None] = mapped_column(index=True, default=None)
    state: Mapped[str | None] = mapped_column(default=None)
    postal_code: Mapped[str | None] = mapped_column(default=None)
    country: Mapped[str | None] = mapped_column(default=None)

    latitude: Mapped[float | None] = mapped_column(default=None)
    longitude: Mapped[float | None] = mapped_column(default=None)
    rating: Mapped[float | None] = mapped_column(default=None)
    reviews_count: Mapped[int | None] = mapped_column(default=None)

    status: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)

    # selectin loading: the emails come back in a second batched SELECT as part
    # of the query, so reading a page of leads never fires one query per row.
    # delete-orphan: removing an email from the collection deletes its row, which
    # is how the upsert replaces a lead's email set.
    emails: Mapped[list[LeadEmailORM]] = relationship(
        back_populates="lead",
        cascade="all, delete-orphan",
        order_by="LeadEmailORM.position",
        lazy="selectin",
    )


class LeadEmailORM(Base):
    """One email address belonging to a lead.

    `position` preserves discovery order, so ``position == 0`` is the primary
    address that `leads.email` mirrors. The unique constraint stops the same
    address being stored twice for one lead.
    """

    __tablename__ = "lead_emails"
    __table_args__ = (UniqueConstraint("lead_id", "email"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    email: Mapped[str]
    position: Mapped[int]

    lead: Mapped[LeadORM] = relationship(back_populates="emails")


class SearchJobORM(Base):
    """The persisted state of an asynchronous search job.

    Persisted the moment the job is created, so the client can poll
    ``GET /search/{job_id}`` immediately after its ``202``. `providers` stores
    the requested source types as a comma-separated list of their string values.
    """

    __tablename__ = "search_jobs"

    job_id: Mapped[str] = mapped_column(String, primary_key=True)
    # The authenticated submitter; results/list/export are scoped by it (Milestone 6).
    owner_id: Mapped[str] = mapped_column(String, default="local", index=True)

    category: Mapped[str]
    location: Mapped[str]
    max_results: Mapped[int]
    providers: Mapped[str]
    expand: Mapped[bool] = mapped_column(default=True)
    country_code: Mapped[str] = mapped_column(String(4), default="91")

    status: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    leads_found: Mapped[int] = mapped_column(default=0)
    message: Mapped[str | None] = mapped_column(default=None)
    error_code: Mapped[str | None] = mapped_column(default=None)
    error_message: Mapped[str | None] = mapped_column(default=None)


class JobLeadORM(Base):
    """Which leads a search job produced -- the job-to-lead association.

    Leads are deduplicated across runs (one row per fingerprint), so a single
    job's own results cannot be recovered from the `leads` table alone. This table
    records the many-to-many link -- a lead can be found by several jobs -- so the
    results and export endpoints can return exactly one job's leads. Rows are read
    back in insertion order (ascending `id`), which is the order the runner
    discovered them in. `ON DELETE CASCADE` on both sides keeps it self-cleaning.
    """

    __tablename__ = "job_leads"
    __table_args__ = (UniqueConstraint("job_id", "lead_id", name="uq_job_leads_job_id_lead_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("search_jobs.job_id", ondelete="CASCADE"), index=True
    )
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)


class LocationORM(Base):
    """A pincode/area row from the India Post directory -- reference data.

    Read-only catalogue, populated once by the seeder (Milestone 2). `area` is
    indexed for the autocomplete prefix search; `pincode` for the reverse lookup;
    `district`+`state` for the whole-city expansion. The unique constraint keeps a
    re-seed idempotent -- one row per (pincode, area).

    `latitude`/`longitude` (Milestone 5) let a search expand nearest-first: the
    composite index backs the bounding-box prefilter of `nearest_areas`. They are
    nullable because rows loaded before the coordinate reseed have none -- such a
    row is simply invisible to a nearest query until the catalogue is reseeded.
    """

    __tablename__ = "locations"
    __table_args__ = (
        UniqueConstraint("pincode", "area", name="uq_locations_pincode_area"),
        Index("ix_locations_lat_lon", "latitude", "longitude"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    pincode: Mapped[str] = mapped_column(String(6), index=True)
    area: Mapped[str] = mapped_column(index=True)
    district: Mapped[str] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(index=True)
    latitude: Mapped[float | None] = mapped_column(default=None)
    longitude: Mapped[float | None] = mapped_column(default=None)
