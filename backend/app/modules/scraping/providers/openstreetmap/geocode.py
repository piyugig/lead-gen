"""Geocoding a location string via Nominatim (Module A2).

The Overpass POI query needs a geographic area, but the user gives a place *name*
("Malviya Nagar, Jaipur 302017"). Nominatim -- OpenStreetMap's official geocoder --
turns that into a point plus a bounding box, which the Overpass query then searches
inside. This module owns that one call; it is transport-thin (the shared
`HttpClientPort` does the fetching) and parses only what the query builder needs.

Per Nominatim's usage policy the caller must send a descriptive User-Agent and keep
the request rate low; both are properties of the injected HTTP client (configured in
the container), not of this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from app.core.logging_config import get_logger
from app.domain.ports.http_client import HttpClientPort
from app.modules.scraping.providers.openstreetmap._transport import NOMINATIM_THROTTLE, fetch_json

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class GeoArea:
    """A geocoded location: a centre point and the bounding box to search within.

    The bounding box is stored as its four edges. Nominatim reports them as
    ``[south, north, west, east]``; Overpass wants ``(south, west, north, east)`` --
    keeping named edges here means neither caller has to remember an ordering.
    """

    lat: float
    lon: float
    south: float
    north: float
    west: float
    east: float
    display_name: str


# The most geocodes kept in memory per geocoder.
_CACHE_MAX = 1024


class NominatimGeocoder:
    """Resolves a location string to a `GeoArea` via Nominatim."""

    def __init__(self, http_client: HttpClientPort, *, base_url: str) -> None:
        self._http_client = http_client
        self._base_url = base_url.rstrip("/")
        # An expanding sweep geocodes the same localities again and again; each
        # answer is stable, so cache it rather than spend Nominatim's 1 req/s.
        self._cache: dict[str, GeoArea | None] = {}

    async def geocode(self, location: str) -> GeoArea | None:
        """Return the best `GeoArea` for `location`, or `None` if it cannot be placed.

        A blank location, or one Nominatim returns no match for, yields `None`
        (the provider then reports no results) rather than an error. Transport and
        upstream failures propagate as the typed, retryable errors from
        `_transport.fetch_json`.
        """
        term = location.strip()
        if not term:
            return None

        key = term.casefold()
        if key in self._cache:
            return self._cache[key]
        area = await self._lookup(term)
        if len(self._cache) >= _CACHE_MAX:
            self._cache.pop(next(iter(self._cache)))  # drop the oldest entry
        self._cache[key] = area
        return area

    async def _lookup(self, term: str) -> GeoArea | None:
        query = urlencode({"q": term, "format": "jsonv2", "limit": "1", "addressdetails": "0"})
        url = f"{self._base_url}/search?{query}"
        async with NOMINATIM_THROTTLE.slot():
            payload = await fetch_json(self._http_client, url, service="nominatim")

        if not isinstance(payload, list) or not payload:
            logger.info("Nominatim found no match.", extra={"location": term})
            return None

        area = _to_area(payload[0])
        if area is None:
            logger.warning("Nominatim result was missing coordinates.", extra={"location": term})
            return None
        logger.info(
            "Geocoded a location.", extra={"location": term, "display_name": area.display_name}
        )
        return area


def _to_area(result: object) -> GeoArea | None:
    """Build a `GeoArea` from one Nominatim result, or `None` if it is unusable."""
    if not isinstance(result, dict):
        return None
    box = result.get("boundingbox")
    if not isinstance(box, list) or len(box) != 4:
        return None
    try:
        south, north, west, east = (float(edge) for edge in box)
        return GeoArea(
            lat=float(result["lat"]),
            lon=float(result["lon"]),
            south=south,
            north=north,
            west=west,
            east=east,
            display_name=str(result.get("display_name", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None
