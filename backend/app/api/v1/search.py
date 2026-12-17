"""The /api/v1/search endpoints (Step 5).

The asynchronous search contract: `POST /search` validates the request, submits it
to the job runner, and returns `202 + job_id` immediately; the client polls
`GET /search/{job_id}`. Handlers stay thin and HTTP-ignorant -- they translate the
domain's `InvalidSearchQueryError` into the application's `ValidationError`, and
otherwise raise `AppError`s (`JobNotFoundError`, `ProviderNotFoundError`, ...) that
the shared exception handler maps to the right status and envelope.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import (
    ClientScrapeBrokerDep,
    ExporterDep,
    JobLeadRepositoryDep,
    JobRepositoryDep,
    ScraperRegistryDep,
    SearchRunnerDep,
    SettingsDep,
    SubscribedPrincipalDep,
    enforce_batch_rate,
    enforce_submit_rate,
)
from app.core.config import Settings
from app.core.constants import API_V1_PREFIX
from app.core.exceptions import (
    JobAlreadyFinishedError,
    JobNotFoundError,
    ProviderNotFoundError,
    ScrapeTaskNotFoundError,
    ValidationError,
)
from app.core.logging_config import get_logger
from app.domain.auth import Principal
from app.domain.client_scrape import ScrapeTask
from app.domain.entities import RawBusiness, SearchJob, SearchQuery
from app.domain.enums import SourceType
from app.domain.errors import InvalidSearchQueryError
from app.domain.ports.client_scrape import ClientScrapeBrokerPort
from app.domain.ports.repository import JobRepositoryPort
from app.modules.scraping.registry import ScraperRegistry
from app.schemas.client_scrape import (
    ClientBusiness,
    ScrapeBatchRequest,
    ScrapeCompleteRequest,
    ScrapeTaskResponse,
)
from app.schemas.common import ErrorResponse
from app.schemas.search import (
    SearchAcceptedResponse,
    SearchListResponse,
    SearchRequest,
    SearchResultsResponse,
    SearchStatusResponse,
)

logger = get_logger(__name__)

router = APIRouter(tags=["search"])

# Largest page `/results` serves when a client asks for one.
RESULTS_PAGE_MAX = 1000
# Largest `offset` `/results` accepts. Far beyond any real job.
RESULTS_OFFSET_MAX = 2**31 - 1


@router.post(
    "/search",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SearchAcceptedResponse,
    summary="Submit an asynchronous search",
    dependencies=[Depends(enforce_submit_rate)],
    responses={
        422: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    },
)
async def submit_search(
    request: SearchRequest,
    principal: SubscribedPrincipalDep,
    runner: SearchRunnerDep,
    registry: ScraperRegistryDep,
    settings: SettingsDep,
    response: Response,
) -> SearchAcceptedResponse:
    """Accept a search, start it running, and return its job id to poll."""
    query = _to_query(request, settings)
    _ensure_providers_available(query, registry)
    job = await runner.submit(query, owner_id=principal.user_id)
    response.headers["Location"] = f"{API_V1_PREFIX}/search/{job.job_id}"
    return SearchAcceptedResponse.from_domain(job)


@router.get(
    "/search",
    response_model=SearchListResponse,
    summary="List recent searches",
)
async def list_searches(
    principal: SubscribedPrincipalDep, jobs: JobRepositoryDep, settings: SettingsDep
) -> SearchListResponse:
    """Return the requester's most recent jobs, newest first."""
    recent = await jobs.list_recent(
        limit=settings.jobs.recent_jobs_limit, owner_id=principal.user_id
    )
    return SearchListResponse.from_domain(recent)


@router.get(
    "/search/{job_id}",
    response_model=SearchStatusResponse,
    summary="Poll a search's status",
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
async def get_search(
    job_id: str, principal: SubscribedPrincipalDep, jobs: JobRepositoryDep
) -> SearchStatusResponse:
    """Return the current state of one job (must belong to the requester)."""
    job = await _require_owned_job(jobs, job_id, principal)
    return SearchStatusResponse.from_domain(job)


@router.delete(
    "/search/{job_id}",
    response_model=SearchStatusResponse,
    summary="Cancel a pending or running search",
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def cancel_search(
    job_id: str,
    principal: SubscribedPrincipalDep,
    jobs: JobRepositoryDep,
    runner: SearchRunnerDep,
    broker: ClientScrapeBrokerDep,
) -> SearchStatusResponse:
    """Request cancellation; the job stops and finalises CANCELLED shortly after."""
    await _require_owned_job(jobs, job_id, principal)
    job = await runner.cancel(job_id)
    # A client-executed scrape is waiting on a browser, not on our own code, so
    # cooperative cancellation alone would not be felt until its lease lapsed --
    # up to two minutes of a search that the user has already cancelled still
    # showing as running. Ending its tasks makes the cancel immediate.
    await broker.abort(job_id)
    return SearchStatusResponse.from_domain(job)


@router.get(
    "/search/{job_id}/results",
    response_model=SearchResultsResponse,
    summary="Read a search's leads",
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
async def get_results(
    job_id: str,
    principal: SubscribedPrincipalDep,
    jobs: JobRepositoryDep,
    job_leads: JobLeadRepositoryDep,
    limit: int | None = Query(
        default=None,
        ge=1,
        le=RESULTS_PAGE_MAX,
        description="Page size. Omit to get every lead (the default the n8n flow relies on).",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        # SQLite binds OFFSET as a signed 64-bit integer; a larger value is a 500.
        le=RESULTS_OFFSET_MAX,
        description="Leads to skip, in discovery order.",
    ),
) -> SearchResultsResponse:
    """Return the leads a job produced, in discovery order.

    Without `limit` and `offset` the whole job comes back, as before. `total` is
    the job's full lead count either way, so a client can page through it.
    """
    await _require_owned_job(jobs, job_id, principal)
    leads = await job_leads.list_for_job(job_id, limit=limit, offset=offset)
    if limit is None and offset == 0:
        total = len(leads)
    else:
        total = await job_leads.count_for_job(job_id)
    return SearchResultsResponse.from_domain(job_id, leads, total=total, offset=offset, limit=limit)


_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get(
    "/search/{job_id}/export",
    summary="Download a search's leads as an Excel workbook",
    responses={
        status.HTTP_200_OK: {"content": {_XLSX_MEDIA_TYPE: {}}},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def export_results(
    job_id: str,
    principal: SubscribedPrincipalDep,
    jobs: JobRepositoryDep,
    job_leads: JobLeadRepositoryDep,
    exporter: ExporterDep,
) -> Response:
    """Stream the job's leads as an .xlsx download (phone/pincode kept as text)."""
    await _require_owned_job(jobs, job_id, principal)
    leads = await job_leads.list_for_job(job_id)
    # openpyxl is synchronous and CPU-bound; building a large workbook on the event
    # loop would stall health probes and every other request until it finished.
    workbook = await asyncio.to_thread(exporter.to_xlsx, leads)
    return Response(
        content=workbook,
        media_type=_XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="search-{job_id}.xlsx"'},
    )


@router.get(
    "/search/{job_id}/scrape-task",
    response_model=ScrapeTaskResponse,
    summary="Ask for scraping work to run in this browser",
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "No work is ready yet; ask again shortly."},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def next_scrape_task(
    job_id: str,
    principal: SubscribedPrincipalDep,
    jobs: JobRepositoryDep,
    broker: ClientScrapeBrokerDep,
) -> Response | ScrapeTaskResponse:
    """Hand this job's waiting instruction to the caller's browser.

    `204` is an ordinary answer, not an error: an expanding search is often between
    localities, so the client is expected to keep asking. `409` says the job is
    over and the client should stop asking altogether.
    """
    job = await _require_owned_job(jobs, job_id, principal)
    if job.is_terminal:
        raise JobAlreadyFinishedError(
            details={"job_id": job_id, "status": job.status.value},
        )
    task = await broker.claim(job_id)
    if task is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return ScrapeTaskResponse.from_domain(task)


@router.post(
    "/search/{job_id}/scrape-task/{task_id}/batch",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Deliver a chunk of scraped businesses",
    dependencies=[Depends(enforce_batch_rate)],
    responses={
        422: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    },
)
async def deliver_scrape_batch(
    job_id: str,
    task_id: str,
    request: ScrapeBatchRequest,
    principal: SubscribedPrincipalDep,
    jobs: JobRepositoryDep,
    broker: ClientScrapeBrokerDep,
    settings: SettingsDep,
) -> Response:
    """Accept findings from the caller's browser while its task is still running.

    Delivered in chunks rather than once at the end, so a client that stops halfway
    leaves behind everything it had already found -- the same reason server-side
    providers stream.
    """
    task = await _require_owned_task(jobs, broker, job_id, task_id, principal)
    _ensure_batch_within_limits(request, settings)
    await broker.deliver(
        task_id, [_to_raw_business(item, task.source) for item in request.businesses]
    )
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post(
    "/search/{job_id}/scrape-task/{task_id}/complete",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Report how a scrape task ended",
    responses={
        422: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def complete_scrape_task(
    job_id: str,
    task_id: str,
    request: ScrapeCompleteRequest,
    principal: SubscribedPrincipalDep,
    jobs: JobRepositoryDep,
    broker: ClientScrapeBrokerDep,
) -> Response:
    """End a task. The outcome decides how the job itself finishes."""
    await _require_owned_task(jobs, broker, job_id, task_id, principal)
    await broker.finish(task_id, request.outcome, request.message)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _require_owned_task(
    jobs: JobRepositoryPort,
    broker: ClientScrapeBrokerPort,
    job_id: str,
    task_id: str,
    principal: Principal,
) -> ScrapeTask:
    """Return the task if the caller owns its job and it is still live, else 404.

    Two checks, both necessary. The job check stops one tenant delivering into
    another's search; the task check stops a stale client (a reopened side panel
    holding an old id) writing into a task the server has moved past. Both answer
    404 rather than 403, so neither confirms that someone else's id exists.
    """
    await _require_owned_job(jobs, job_id, principal)
    task = broker.task_for(task_id)
    if task is None or task.job_id != job_id:
        raise ScrapeTaskNotFoundError(details={"task_id": task_id})
    return task


def _ensure_batch_within_limits(request: ScrapeBatchRequest, settings: Settings) -> None:
    """Apply the operator's configured bounds to an incoming batch.

    The schema already enforces structural outer walls; these are the tunable ones,
    and they exist because this is the only endpoint whose body is written by
    someone other than us.
    """
    limits = settings.client_scrape
    if len(request.businesses) > limits.max_batch_size:
        raise ValidationError(
            "That batch carries more results than one delivery may.",
            details={"limit": limits.max_batch_size, "received": len(request.businesses)},
        )
    for item in request.businesses:
        for value in (item.name, item.address, item.raw_website, item.category):
            if value is not None and len(value) > limits.max_text_length:
                raise ValidationError(
                    "A delivered field was longer than allowed.",
                    details={"limit": limits.max_text_length},
                )


def _to_raw_business(item: ClientBusiness, source: SourceType) -> RawBusiness:
    """Turn a validated client record into the domain's raw business.

    `source` comes from the task the server issued, never from the request: a
    client that could name its own source could attribute records to any provider
    and poison deduplication, whose strongest key is namespaced by exactly that.
    """
    return RawBusiness(
        source=source,
        name=item.name,
        source_ref=item.source_ref,
        category=item.category,
        raw_phone=item.raw_phone,
        raw_website=item.raw_website,
        address=item.address,
        city=item.city,
        state=item.state,
        postal_code=item.postal_code,
        country=item.country,
        latitude=item.latitude,
        longitude=item.longitude,
        rating=item.rating,
        reviews_count=item.reviews_count,
    )


async def _require_owned_job(
    jobs: JobRepositoryPort, job_id: str, principal: Principal
) -> SearchJob:
    """Return the job if it exists and belongs to the caller, else 404.

    A job owned by another user is reported as 404 (not 403) so the endpoint never
    reveals that a job id exists for someone else.
    """
    job = await jobs.get(job_id)
    if job is None or job.owner_id != principal.user_id:
        raise JobNotFoundError(details={"job_id": job_id})
    return job


def _to_query(request: SearchRequest, settings: Settings) -> SearchQuery:
    """Turn a validated request into a domain `SearchQuery`.

    `max_results` is whatever the client asked for; when the request omits it, the
    configured `default_max_results` applies. There is no server-side upper bound --
    the caller is trusted to choose a sensible size (a very large value simply means
    a longer scrape).
    """
    max_results = request.max_results or settings.scraping.default_max_results
    country_code = request.country_code or settings.scraping.default_country_code
    try:
        if request.providers is None:
            return SearchQuery(
                category=request.category,
                location=request.location,
                max_results=max_results,
                expand=request.expand,
                country_code=country_code,
            )
        return SearchQuery(
            category=request.category,
            location=request.location,
            max_results=max_results,
            providers=_parse_providers(request.providers),
            expand=request.expand,
            country_code=country_code,
        )
    except InvalidSearchQueryError as exc:
        raise ValidationError(str(exc), details={"reason": "invalid_search_query"}) from exc


def _parse_providers(raw: list[str]) -> tuple[SourceType, ...]:
    try:
        return tuple(SourceType(value) for value in raw)
    except ValueError as exc:
        raise ValidationError(
            "One or more requested providers are not recognised.", details={"providers": raw}
        ) from exc


def _ensure_providers_available(query: SearchQuery, registry: ScraperRegistry) -> None:
    unavailable = [source.value for source in query.providers if source not in registry]
    if unavailable:
        raise ProviderNotFoundError(
            details={
                "requested": unavailable,
                "available": [source.value for source in registry.available],
            }
        )
