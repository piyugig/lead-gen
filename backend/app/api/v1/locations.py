"""The /api/v1/locations endpoints (Milestone 2, F2).

Read-only lookups over the India Post pincode/area catalogue, so the extension can
offer pincode<->area autofill and area autocomplete:

* ``GET /locations/pincode/{pincode}`` -- the areas registered under a pincode.
* ``GET /locations/search?q=`` -- areas whose name matches a prefix, ranked.
* ``GET /locations/cities?q=`` -- distinct cities (districts) for the city field.

The autocompletes accept an optional ``country`` (``IN``/``US``) that narrows the
result to one country's rows, inferred from pincode length -- the catalogue has no
country column, so a 6-digit pincode is India and a 5-digit one a US ZIP.

Handlers stay thin: they validate input, call the `LocationRepositoryPort`, and
map the result to the wire. A malformed pincode is the application's
`ValidationError` (422 + the standard envelope); a well-formed but unknown pincode
is simply an empty result, not an error.
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import LocationRepositoryDep
from app.core.exceptions import ValidationError
from app.schemas.common import ErrorResponse
from app.schemas.locations import LocationsResponse

router = APIRouter(tags=["locations"])

_PINCODE = re.compile(r"^\d{6}$")

# Autocomplete never needs a long page; bound it so a broad prefix can't ask the
# database for thousands of rows.
_MAX_SEARCH_LIMIT = 25
_DEFAULT_SEARCH_LIMIT = 10


@router.get(
    "/locations/pincode/{pincode}",
    response_model=LocationsResponse,
    summary="Look up the areas for a pincode",
    responses={422: {"model": ErrorResponse}},
)
async def lookup_pincode(pincode: str, locations: LocationRepositoryDep) -> LocationsResponse:
    """Return every locality registered under a six-digit pincode."""
    value = pincode.strip()
    if not _PINCODE.match(value):
        raise ValidationError("A pincode must be exactly six digits.", details={"pincode": pincode})
    found = await locations.find_by_pincode(value)
    return LocationsResponse.from_domain(found)


@router.get(
    "/locations/search",
    response_model=LocationsResponse,
    summary="Autocomplete areas by name",
)
async def search_locations(
    locations: LocationRepositoryDep,
    q: Annotated[str, Query(min_length=1, description="Area-name prefix to match.")],
    limit: Annotated[int, Query(gt=0, le=_MAX_SEARCH_LIMIT)] = _DEFAULT_SEARCH_LIMIT,
    country: Annotated[
        str | None, Query(description="Filter by country: IN or US (by pincode length).")
    ] = None,
) -> LocationsResponse:
    """Return localities whose area name matches `q`, prefix hits ranked first."""
    found = await locations.search_areas(q, limit=limit, country=country)
    return LocationsResponse.from_domain(found)


@router.get(
    "/locations/cities",
    response_model=LocationsResponse,
    summary="Autocomplete cities (districts) by name",
)
async def search_cities(
    locations: LocationRepositoryDep,
    q: Annotated[str, Query(description="City/district-name prefix to match.")] = "",
    limit: Annotated[int, Query(gt=0, le=_MAX_SEARCH_LIMIT)] = _DEFAULT_SEARCH_LIMIT,
    country: Annotated[
        str | None, Query(description="Filter by country: IN or US (by pincode length).")
    ] = None,
) -> LocationsResponse:
    """Return distinct cities (districts) matching `q`; a blank `q` browses them."""
    found = await locations.list_cities(q, limit=limit, country=country)
    return LocationsResponse.from_domain(found)
