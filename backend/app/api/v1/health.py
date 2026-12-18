"""GET /api/v1/health.

The endpoint the Chrome extension polls to decide whether the backend is up, and
the first thing anyone checks when something is wrong. It therefore reports real
probe results, not a hardcoded "ok".

Status code semantics:

* **200** -- healthy *or* degraded. The service can still do useful work, so the
  extension shows a green or amber dot and lets the user proceed.
* **503** -- unhealthy. The service cannot fulfil its purpose (nowhere to write
  leads, for instance). The extension shows a red dot and disables Search rather
  than letting the user start a scrape that is guaranteed to lose its results.

A degraded system returning 200 is deliberate: a broken export directory must
not make the extension declare the whole backend dead.
"""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.api.deps import HealthServiceDep
from app.core.logging_config import get_logger
from app.schemas.common import ErrorResponse
from app.schemas.health import HealthResponse

logger = get_logger(__name__)

router = APIRouter(tags=["system"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Report service health",
    description=(
        "Probes every registered component and returns an aggregate verdict. "
        "Returns 200 when the service is healthy or degraded, and 503 when it is "
        "unhealthy."
    ),
    responses={
        status.HTTP_200_OK: {"description": "The service is healthy or degraded."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The service is unhealthy and cannot do useful work.",
            "model": HealthResponse,
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
async def get_health(health_service: HealthServiceDep, response: Response) -> HealthResponse:
    """Probe every component and report the aggregate health."""
    health = await health_service.check()

    response.status_code = (
        status.HTTP_200_OK if health.is_serving else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    # Health must never be served from a cache -- neither the browser's nor a proxy's.
    response.headers["Cache-Control"] = "no-store"

    return HealthResponse.from_domain(health)


@router.get(
    "/health/live",
    summary="Liveness probe",
    description=(
        "Answers 200 as long as the process and its event loop are responsive. It "
        "touches no database or browser, so a busy SQLite or a crashed Chromium "
        "never gets a working process restarted. Point container liveness probes "
        "here and readiness probes at /health."
    ),
)
async def get_liveness(response: Response) -> dict[str, str]:
    """Report that the process is alive (no component checks)."""
    response.headers["Cache-Control"] = "no-store"
    return {"status": "alive"}
