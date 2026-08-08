"""Schema for GET /api/v1/categories (Milestone 2, F1)."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field


class CategoriesResponse(BaseModel):
    """Matching business categories for the search-form autocomplete."""

    model_config = ConfigDict(frozen=True)

    count: int
    categories: list[str] = Field(examples=[["dentist", "dental clinic"]])

    @classmethod
    def from_matches(cls, matches: Sequence[str]) -> CategoriesResponse:
        return cls(count=len(matches), categories=list(matches))
