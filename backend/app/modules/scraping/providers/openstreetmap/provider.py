"""`OpenStreetMapScraper` -- the OpenStreetMap `ScraperPort` (Module A3).

Thin, like the Google Maps provider, but over HTTP+JSON instead of a browser: it
geocodes the query's location, asks Overpass for the matching POIs inside that
area, and streams the parsed businesses. It owns only what is OSM-specific -- the
category->tag choice and the "no match / empty" -> `NoResultsError` meaning -- and
delegates geocoding, query building and parsing to the A2 modules.

The geocode+query pair is idempotent (a read with no side effects), so it is
wrapped in the configured `RetryPolicy`: a transient upstream blip (a 5xx, a rate
limit) is ridden out, while a bad request or malformed body fails at once. Because
Overpass answers in a single response there is no mid-stream interruption to
preserve -- the results are materialised, then streamed and deduplicated by
fingerprint like every other provider.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

from app.common.retry import RetryPolicy, retry_async
from app.core.exceptions import NoResultsError
from app.core.logging_config import get_logger
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.errors import InvalidFingerprintError
from app.domain.ports.scraper import ScraperPort
from app.domain.value_objects import Fingerprint
from app.modules.scraping.providers.openstreetmap.categories import tags_for_category
from app.modules.scraping.providers.openstreetmap.geocode import NominatimGeocoder
from app.modules.scraping.providers.openstreetmap.overpass import (
    OverpassClient,
    build_overpass_query,
)
from app.modules.scraping.providers.openstreetmap.parser import parse_elements

logger = get_logger(__name__)


class OpenStreetMapScraper(ScraperPort):
    """Streams `RawBusiness` records for a search, from OpenStreetMap."""

    def __init__(
        self,
        geocoder: NominatimGeocoder,
        overpass_client: OverpassClient,
        *,
        fingerprint: Callable[[RawBusiness], Fingerprint],
        retry_policy: RetryPolicy,
        max_elements: int,
        query_timeout_s: int,
    ) -> None:
        self._geocoder = geocoder
        self._overpass_client = overpass_client
        self._fingerprint = fingerprint
        self._retry_policy = retry_policy
        self._max_elements = max_elements
        self._query_timeout_s = query_timeout_s

    @property
    def source(self) -> SourceType:
        return SourceType.OPEN_STREET_MAP

    @property
    def requires_browser(self) -> bool:
        """No: Nominatim and Overpass are plain HTTP APIs, no page to render."""
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        # Unused: this provider fetches from the server. See `ScraperPort.scrape`.
        del job_id
        context = {"provider": self.source.value, "term": query.term}
        logger.info(
            "Starting OpenStreetMap scrape.",
            extra={"provider": self.source.value, "term": query.term, "max": query.max_results},
        )

        # Geocode + Overpass are idempotent, so the whole fetch is retried as a unit
        # (only transient, retryable failures; a bad query fails immediately).
        elements = await retry_async(
            lambda: self._geocode_and_query(query),
            policy=self._retry_policy,
            description=f"openstreetmap scrape for {query.term!r}",
        )

        yielded = 0
        seen: set[Fingerprint] = set()
        for business in parse_elements(elements):
            if yielded >= query.max_results:
                break
            try:
                fingerprint = self._fingerprint(business)
            except InvalidFingerprintError:
                continue  # a record with no usable identity is not a lead
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            yielded += 1
            yield business

        if yielded == 0:
            # A clean run that placed nowhere or matched nothing: a distinct outcome
            # from a failure, exactly as the Google Maps provider treats it.
            raise NoResultsError(
                f"OpenStreetMap returned no results for {query.term!r}.", details=context
            )
        logger.info(
            "OpenStreetMap scrape finished.",
            extra={"provider": self.source.value, "term": query.term, "count": yielded},
        )

    async def _geocode_and_query(self, query: SearchQuery) -> list[dict[str, Any]]:
        """Geocode the location and fetch the matching Overpass elements.

        Returns an empty list when the location cannot be geocoded, so "nowhere"
        becomes a clean `NoResultsError` rather than surfacing as a retryable error.
        A mapped category becomes a tag filter; an unmapped one falls back to a
        name search so the query is never silently empty.
        """
        area = await self._geocoder.geocode(query.location)
        if area is None:
            return []
        tags = tags_for_category(query.category)
        name_query = None if tags else query.category
        overpass_query = build_overpass_query(
            area,
            tags,
            name_query=name_query,
            max_elements=self._max_elements,
            timeout_s=self._query_timeout_s,
        )
        return await self._overpass_client.fetch_elements(overpass_query)
