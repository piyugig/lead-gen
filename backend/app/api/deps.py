"""FastAPI dependency providers.

A thin bridge between FastAPI's `Depends` mechanism and our container. The
container is the real DI system; this module just exposes it to route handlers.

The container is stored on `app.state` (built once, during lifespan) rather than
being a module-level global, which keeps the test suite honest: each test can
construct an app with its own container and they cannot leak into one another.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.core.config import Settings
from app.core.container import Container
from app.core.exceptions import (
    AuthenticationError,
    RateLimitError,
    ServiceUnavailableError,
    SubscriptionRequiredError,
)
from app.domain.auth import Principal
from app.domain.ports.client_scrape import ClientScrapeBrokerPort
from app.domain.ports.exporter import ExporterPort
from app.domain.ports.repository import (
    JobLeadRepositoryPort,
    JobRepositoryPort,
    LocationRepositoryPort,
)
from app.modules.scraping.categories import CategoryCatalogue
from app.modules.scraping.registry import ScraperRegistry
from app.modules.scraping.runner import SearchRunner
from app.modules.system.service import HealthService


def get_container(request: Request) -> Container:
    """Retrieve the container built during application startup."""
    container: Container | None = getattr(request.app.state, "container", None)
    if container is None:
        # Only reachable if a request is served before the lifespan hook ran,
        # which would mean the app was constructed incorrectly.
        raise ServiceUnavailableError(
            "The application is still starting up. Try again in a moment.",
            details={"reason": "container_not_initialised"},
        )
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def get_settings_dep(container: ContainerDep) -> Settings:
    """The active configuration."""
    return container.settings


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def get_health_service(container: ContainerDep) -> HealthService:
    """The health service, wired with every registered check."""
    return container.health_service


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


def get_search_runner(container: ContainerDep) -> SearchRunner:
    """The asynchronous job runner behind POST /search."""
    return container.search_runner


SearchRunnerDep = Annotated[SearchRunner, Depends(get_search_runner)]


def get_job_repository(container: ContainerDep) -> JobRepositoryPort:
    """The job store, for reading job status."""
    return container.job_repository


JobRepositoryDep = Annotated[JobRepositoryPort, Depends(get_job_repository)]


def get_scraper_registry(container: ContainerDep) -> ScraperRegistry:
    """The registry of available scraper providers."""
    return container.scraper_registry


ScraperRegistryDep = Annotated[ScraperRegistry, Depends(get_scraper_registry)]


def get_job_lead_repository(container: ContainerDep) -> JobLeadRepositoryPort:
    """The job-to-lead association store, for job-scoped results."""
    return container.job_lead_repository


JobLeadRepositoryDep = Annotated[JobLeadRepositoryPort, Depends(get_job_lead_repository)]


def get_exporter(container: ContainerDep) -> ExporterPort:
    """The exporter that renders a job's leads to a downloadable file."""
    return container.exporter


ExporterDep = Annotated[ExporterPort, Depends(get_exporter)]


def get_client_scrape_broker(container: ContainerDep) -> ClientScrapeBrokerPort:
    """The meeting point between a running job and the browser scraping for it."""
    return container.client_scrape_broker


ClientScrapeBrokerDep = Annotated[ClientScrapeBrokerPort, Depends(get_client_scrape_broker)]


def get_location_repository(container: ContainerDep) -> LocationRepositoryPort:
    """The read-only pincode/area catalogue, for location lookup and autocomplete."""
    return container.location_repository


LocationRepositoryDep = Annotated[LocationRepositoryPort, Depends(get_location_repository)]


def get_category_catalogue(container: ContainerDep) -> CategoryCatalogue:
    """The curated business-category catalogue, for category autocomplete."""
    return container.category_catalogue


CategoryCatalogueDep = Annotated[CategoryCatalogue, Depends(get_category_catalogue)]


# The identity a request runs as when authentication is disabled (the local-only
# default). Downstream code -- e.g. Milestone 6 multi-tenancy -- can treat every
# request as having a Principal without special-casing the auth-off path.
_LOCAL_USER_ID = "local"
_LOCAL_USER_EMAIL = "local@localhost"


async def require_principal(request: Request, container: ContainerDep) -> Principal:
    """Authenticate the request, returning the caller's `Principal`.

    When `auth.enabled` is false (the local-only default) every request is the
    anonymous local user, so routes stay open. When enabled, a valid
    `Authorization: Bearer <token>` is required -- a missing, malformed, or invalid
    token raises `AuthenticationError` (401). FastAPI caches this per request, so a
    handler that also needs the identity shares this one resolution.
    """
    auth = container.settings.auth
    if not auth.enabled:
        return Principal(user_id=_LOCAL_USER_ID, email=_LOCAL_USER_EMAIL)

    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthenticationError(
            "Sign in to continue.", details={"reason": "missing_bearer_token"}
        )
    principal = await container.token_validator.validate(token.strip())
    if principal is None:
        raise AuthenticationError(
            "Your session is invalid or has expired. Sign in again.",
            details={"reason": "invalid_token"},
        )
    return principal


PrincipalDep = Annotated[Principal, Depends(require_principal)]


async def require_subscription(principal: PrincipalDep, container: ContainerDep) -> Principal:
    """Require the authenticated caller to have an active subscription.

    Runs after `require_principal`, so a missing/invalid token is still a 401. When
    auth is disabled the local user is always allowed. Otherwise an inactive or
    lapsed subscription raises `SubscriptionRequiredError` (402); the reason
    (`expired` vs `inactive`) lets the extension tailor its renew-lock message.
    """
    if not container.settings.auth.enabled:
        return principal
    entitlement = await container.entitlement.entitlement_for(principal)
    if entitlement.active:
        return principal
    expired = entitlement.expires_at is not None
    raise SubscriptionRequiredError(
        (
            "Your subscription has expired. Renew it at NQD.ai to continue."
            if expired
            else "An active subscription is required. Subscribe at NQD.ai to continue."
        ),
        details={
            "reason": "expired" if expired else "inactive",
            "expires_at": (entitlement.expires_at.isoformat() if entitlement.expires_at else None),
        },
    )


SubscribedPrincipalDep = Annotated[Principal, Depends(require_subscription)]


async def enforce_submit_rate(principal: SubscribedPrincipalDep, container: ContainerDep) -> None:
    """Rate-limit search submissions per user (Milestone 6, P4.2).

    A guard dependency for `POST /search`: when enabled, one user's submissions are
    capped by a token bucket; exceeding it is a 429. No-op when disabled (the local
    default). The `local` user shares one bucket when auth is off.
    """
    if not container.settings.rate_limit.enabled:
        return
    if not container.submit_rate_limiter.allow(principal.user_id):
        raise RateLimitError(
            "You are submitting searches too quickly. Please wait a moment and try again.",
            details={"scope": "search_submit"},
        )


async def enforce_batch_rate(principal: SubscribedPrincipalDep, container: ContainerDep) -> None:
    """Rate-limit client scrape deliveries per user (Milestone 7).

    Its own bucket rather than the submission one: a single honest scrape posts
    many batches, so sharing that budget would throttle the normal case. What this
    bounds is a caller looping deliveries to burn server memory and database writes
    -- the record ceiling in the broker bounds one task, this bounds all of them.

    No-op when rate limiting is disabled (the local default).
    """
    if not container.settings.rate_limit.enabled:
        return
    if not container.batch_rate_limiter.allow(principal.user_id):
        raise RateLimitError(
            "Results are arriving too quickly. Please slow down.",
            details={"scope": "scrape_batch"},
        )
