"""Schemas for the /api/v1/locations endpoints (Milestone 2, F2).

The wire shape of a pincode/area lookup. `from_domain` keeps the mapping from the
`Location` entity to the wire in one place, and every model is frozen.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.entities import Location


class LocationResponse(BaseModel):
    """One postal locality: a pincode and the area it names, with its district."""

    model_config = ConfigDict(frozen=True)

    pincode: str = Field(examples=["302017"])
    area: str = Field(examples=["Malviya Nagar"])
    district: str = Field(examples=["Jaipur"])
    state: str = Field(examples=["Rajasthan"])

    @classmethod
    def from_domain(cls, location: Location) -> LocationResponse:
        return cls(
            pincode=location.pincode,
            area=location.area,
            district=location.district,
            state=location.state,
        )


class LocationsResponse(BaseModel):
    """A set of localities -- a pincode's areas, or an autocomplete result page."""

    model_config = ConfigDict(frozen=True)

    count: int
    locations: list[LocationResponse]

    @classmethod
    def from_domain(cls, locations: Sequence[Location]) -> LocationsResponse:
        return cls(
            count=len(locations),
            locations=[LocationResponse.from_domain(location) for location in locations],
        )
