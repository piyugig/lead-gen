"""Translation between ORM rows and domain entities.

This is the seam that keeps the database schema and the domain model
independent. It is the *only* place that knows a `Lead` becomes a `LeadORM` plus
a list of `LeadEmailORM`, and that a job's providers are stored comma-separated.
Everything above it deals in entities; everything below it deals in rows.

Reconstructing value objects on the way out re-runs their validation. That is
intentional: stored data was normalised on the way in, so a value that no longer
parses signals corruption, and failing loudly beats silently handing a broken
lead to the exporter.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.domain.entities import Lead, SearchJob, SearchQuery
from app.domain.enums import JobStatus, LeadStatus, SourceType
from app.domain.value_objects import EmailAddress, Fingerprint, PhoneNumber, Website
from app.infrastructure.db.models import LeadEmailORM, LeadORM, SearchJobORM

_PROVIDER_SEPARATOR = ","


# ---------------------------------------------------------------------------
# Leads
# ---------------------------------------------------------------------------
def lead_to_row_values(lead: Lead, *, now: datetime) -> dict[str, Any]:
    """The `leads` column values for an insert.

    `created_at` and `updated_at` are both stamped `now`; on an upsert conflict
    the repository keeps the original `created_at` and refreshes only
    `updated_at`. The emails are handled separately, as child rows.
    """
    primary = lead.primary_email
    return {
        "fingerprint": lead.fingerprint.value,
        "source": lead.source.value,
        "source_ref": lead.source_ref,
        "name": lead.name,
        "category": lead.category,
        "phone": lead.phone.e164 if lead.phone else None,
        "email": primary.value if primary else None,
        "website": lead.website.url if lead.website else None,
        "socials": dict(lead.socials),
        "address": lead.address,
        "city": lead.city,
        "state": lead.state,
        "postal_code": lead.postal_code,
        "country": lead.country,
        "latitude": lead.latitude,
        "longitude": lead.longitude,
        "rating": lead.rating,
        "reviews_count": lead.reviews_count,
        "status": lead.status.value,
        "created_at": now,
        "updated_at": now,
    }


def lead_email_rows(lead_id: int, lead: Lead) -> list[LeadEmailORM]:
    """The `lead_emails` child rows for a lead, in discovery order."""
    return [
        LeadEmailORM(lead_id=lead_id, email=email.value, position=index)
        for index, email in enumerate(lead.emails)
    ]


def row_to_lead(row: LeadORM) -> Lead:
    """Rebuild a `Lead` entity from its row and eager-loaded email rows."""
    return Lead(
        fingerprint=Fingerprint(row.fingerprint),
        source=SourceType(row.source),
        name=row.name,
        category=row.category,
        phone=PhoneNumber(row.phone) if row.phone else None,
        emails=tuple(EmailAddress(child.email) for child in row.emails),
        socials=dict(row.socials or {}),
        website=Website(row.website) if row.website else None,
        address=row.address,
        city=row.city,
        state=row.state,
        postal_code=row.postal_code,
        country=row.country,
        latitude=row.latitude,
        longitude=row.longitude,
        rating=row.rating,
        reviews_count=row.reviews_count,
        source_ref=row.source_ref,
        status=LeadStatus(row.status),
        lead_id=row.id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


# ---------------------------------------------------------------------------
# Search jobs
# ---------------------------------------------------------------------------
def job_to_row_values(job: SearchJob) -> dict[str, Any]:
    """The `search_jobs` column values for an insert."""
    return {
        "job_id": job.job_id,
        "owner_id": job.owner_id,
        "category": job.query.category,
        "location": job.query.location,
        "max_results": job.query.max_results,
        "providers": _PROVIDER_SEPARATOR.join(p.value for p in job.query.providers),
        "expand": job.query.expand,
        "country_code": job.query.country_code,
        "status": job.status.value,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "leads_found": job.leads_found,
        "message": job.message,
        "error_code": job.error_code,
        "error_message": job.error_message,
    }


def job_mutable_values(job: SearchJob) -> dict[str, Any]:
    """The columns an `update` is allowed to change.

    The query itself (category, location, budget, providers) and `created_at`
    are fixed at submission; only the job's evolving state is written back.
    """
    return {
        "status": job.status.value,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "leads_found": job.leads_found,
        "message": job.message,
        "error_code": job.error_code,
        "error_message": job.error_message,
    }


def row_to_job(row: SearchJobORM) -> SearchJob:
    """Rebuild a `SearchJob` entity from its row."""
    providers = tuple(
        SourceType(value) for value in row.providers.split(_PROVIDER_SEPARATOR) if value
    )
    query = SearchQuery(
        category=row.category,
        location=row.location,
        max_results=row.max_results,
        providers=providers,
        expand=row.expand,
        country_code=row.country_code,
    )
    return SearchJob(
        job_id=row.job_id,
        query=query,
        status=JobStatus(row.status),
        created_at=row.created_at,
        owner_id=row.owner_id,
        started_at=row.started_at,
        finished_at=row.finished_at,
        leads_found=row.leads_found,
        message=row.message,
        error_code=row.error_code,
        error_message=row.error_message,
    )
