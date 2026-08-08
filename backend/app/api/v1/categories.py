"""The /api/v1/categories endpoint (Milestone 2, F1).

Autocomplete over the curated business-category catalogue, so the extension's
Category field can suggest recognised categories as the user types. A blank query
returns the first page (what to show when the field is focused but empty).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CategoryCatalogueDep
from app.schemas.categories import CategoriesResponse

router = APIRouter(tags=["categories"])

_MAX_LIMIT = 50
_DEFAULT_LIMIT = 20


@router.get(
    "/categories",
    response_model=CategoriesResponse,
    summary="Autocomplete business categories",
)
async def list_categories(
    catalogue: CategoryCatalogueDep,
    q: Annotated[str, Query(description="Prefix to match; blank returns the first page.")] = "",
    limit: Annotated[int, Query(gt=0, le=_MAX_LIMIT)] = _DEFAULT_LIMIT,
) -> CategoriesResponse:
    """Return up to `limit` categories matching `q`, prefix hits ranked first."""
    return CategoriesResponse.from_matches(catalogue.search(q, limit=limit))
