"""GET /api/v1/providers.

Lists the scraper source types the backend has registered, so the Chrome
extension can offer only providers that will actually run.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import ScraperRegistryDep
from app.schemas.providers import ProvidersResponse

router = APIRouter(tags=["providers"])


@router.get(
    "/providers",
    response_model=ProvidersResponse,
    summary="List available scraper providers",
)
async def list_providers(registry: ScraperRegistryDep) -> ProvidersResponse:
    """Return the registered scraper sources, in registration order."""
    return ProvidersResponse.from_sources(registry.available)
