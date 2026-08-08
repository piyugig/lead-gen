"""Schema for GET /api/v1/providers."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import SourceType


class ProvidersResponse(BaseModel):
    """The scraper source types a search may target."""

    model_config = ConfigDict(frozen=True)

    providers: list[str] = Field(
        description="Available scraper source types.", examples=[["google_maps"]]
    )

    @classmethod
    def from_sources(cls, sources: Sequence[SourceType]) -> ProvidersResponse:
        return cls(providers=[source.value for source in sources])
