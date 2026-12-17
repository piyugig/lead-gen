"""Schemas for the /api/v1/search endpoints (Step 5).

The wire contract for the asynchronous search flow: a `SearchRequest` in, a
`SearchAcceptedResponse` (the `202 + job_id`) back, and `SearchStatusResponse` for
each poll. As elsewhere, response models carry a `from_domain` constructor so the
mapping from `SearchJob` to the wire lives in one place, and every model is frozen.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.entities import Lead, SearchJob, SearchQuery
from app.domain.enums import JobStatus, LeadStatus


class SearchRequest(BaseModel):
    """A search to run: a category and location, optionally bounded and targeted."""

    model_config = ConfigDict(frozen=True)

    category: str = Field(min_length=1, description="What to search for.", examples=["dentist"])
    location: str = Field(min_length=1, description="Where to search.", examples=["Jaipur"])
    max_results: int | None = Field(
        default=None,
        gt=0,
        description=(
            "How many results to fetch. Omit to use the server's configured default. "
            "There is no server-side maximum -- a larger value just means a longer scrape."
        ),
        examples=[50],
    )
    providers: list[str] | None = Field(
        default=None,
        description="Source types to scrape; defaults to the server's default provider.",
        examples=[["google_maps"]],
    )
    expand: bool = Field(
        default=True,
        description=(
            "When true (the default), keep growing the search outward across the "
            "nearest localities -- the origin's own city first, then neighbouring "
            "ones -- until it reaches max_results, merging the results into one job. "
            "Set false to scrape only the exact location given."
        ),
    )
    country_code: str | None = Field(
        default=None,
        pattern=r"^\d{1,4}$",
        description=(
            "Calling-code digits for phone normalisation ('91' India, '1' USA). "
            "Omit to use the server default. Set '1' for a US/New York search so "
            "American numbers parse."
        ),
        examples=["1"],
    )


class SearchAcceptedResponse(BaseModel):
    """The `202` body: the job was accepted and is running asynchronously."""

    model_config = ConfigDict(frozen=True)

    job_id: str = Field(description="Poll GET /search/{job_id} with this id.")
    status: JobStatus = Field(description="The job's initial status (pending).")

    @classmethod
    def from_domain(cls, job: SearchJob) -> SearchAcceptedResponse:
        return cls(job_id=job.job_id, status=job.status)


class SearchQueryResponse(BaseModel):
    """The query a job is running, echoed back on its status."""

    model_config = ConfigDict(frozen=True)

    category: str
    location: str
    max_results: int
    providers: list[str]
    expand: bool
    country_code: str

    @classmethod
    def from_domain(cls, query: SearchQuery) -> SearchQueryResponse:
        return cls(
            category=query.category,
            location=query.location,
            max_results=query.max_results,
            providers=[provider.value for provider in query.providers],
            expand=query.expand,
            country_code=query.country_code,
        )


class SearchStatusResponse(BaseModel):
    """A job's current state -- what a poll returns."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    status: JobStatus = Field(
        description="pending | running | completed | partial | failed | cancelled"
    )
    query: SearchQueryResponse
    leads_found: int = Field(description="Leads found so far (live while running).")
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_seconds: float | None = Field(
        default=None, description="Set once the job has finished."
    )
    message: str | None = None
    error_code: str | None = Field(default=None, description="Stable code when the job FAILED.")
    error_message: str | None = None

    @classmethod
    def from_domain(cls, job: SearchJob) -> SearchStatusResponse:
        return cls(
            job_id=job.job_id,
            status=job.status,
            query=SearchQueryResponse.from_domain(job.query),
            leads_found=job.leads_found,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            duration_seconds=job.duration_seconds,
            message=job.message,
            error_code=job.error_code,
            error_message=job.error_message,
        )


class SearchListResponse(BaseModel):
    """The most recent jobs, newest first."""

    model_config = ConfigDict(frozen=True)

    jobs: list[SearchStatusResponse]

    @classmethod
    def from_domain(cls, jobs: Sequence[SearchJob]) -> SearchListResponse:
        return cls(jobs=[SearchStatusResponse.from_domain(job) for job in jobs])


class LeadResponse(BaseModel):
    """One scraped, enriched lead."""

    model_config = ConfigDict(frozen=True)

    lead_id: int | None = None
    name: str
    category: str | None = None
    phone: str | None = None
    primary_email: str | None = None
    emails: list[str]
    socials: dict[str, str]
    website: str | None = None
    address: str | None = None
    city: str | None = None
    rating: float | None = None
    reviews_count: int | None = None
    source: str
    source_ref: str | None = None
    status: LeadStatus

    @classmethod
    def from_domain(cls, lead: Lead) -> LeadResponse:
        return cls(
            lead_id=lead.lead_id,
            name=lead.name,
            category=lead.category,
            phone=lead.phone.e164 if lead.phone else None,
            primary_email=lead.primary_email.value if lead.primary_email else None,
            emails=[email.value for email in lead.emails],
            socials=dict(lead.socials),
            website=lead.website.url if lead.website else None,
            address=lead.address,
            city=lead.city,
            rating=lead.rating,
            reviews_count=lead.reviews_count,
            source=lead.source.value,
            source_ref=lead.source_ref,
            status=lead.status,
        )


class SearchResultsResponse(BaseModel):
    """A job's leads."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    # Leads in this response. Equal to `total` unless `limit`/`offset` were given.
    count: int
    # Leads the job has in all.
    total: int
    offset: int
    limit: int | None
    leads: list[LeadResponse]

    @classmethod
    def from_domain(
        cls,
        job_id: str,
        leads: Sequence[Lead],
        *,
        total: int | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> SearchResultsResponse:
        return cls(
            job_id=job_id,
            count=len(leads),
            total=len(leads) if total is None else total,
            offset=offset,
            limit=limit,
            leads=[LeadResponse.from_domain(lead) for lead in leads],
        )
