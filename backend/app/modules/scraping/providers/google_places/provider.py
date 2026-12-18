"""`GooglePlacesScraper` -- the Google Places API (New) `ScraperPort`.

Thin, like the other providers. It turns a search into Text Search requests,
follows `nextPageToken` until it has `max_results` or Google has no more (at most
`max_pages`, and Google itself stops at 60 places), and streams each place as a
`RawBusiness`. Each page is retried on its own under the configured `RetryPolicy`:
a page is an idempotent read, and results already streamed are never re-fetched.

The request's country code becomes the API's `regionCode`, so "dentist in
Springfield" with country 1 resolves to the US one and national phone numbers come
back formatted for that region.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

from app.common.retry import RetryPolicy, retry_async
from app.core.exceptions import NoResultsError
from app.core.logging_config import get_logger
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.errors import InvalidFingerprintError
from app.domain.ports.scraper import ScraperPort
from app.domain.value_objects import Fingerprint
from app.modules.scraping.providers.google_places.client import (
    PAGE_SIZE_MAX,
    PlacesPage,
    PlacesTextSearchClient,
)
from app.modules.scraping.providers.google_places.parser import parse_place

logger = get_logger(__name__)

# Phone country code -> CLDR region, for the countries this tool is used in.
_REGION_BY_COUNTRY_CODE = {"91": "IN", "1": "US", "44": "GB", "971": "AE"}


class GooglePlacesScraper(ScraperPort):
    """Streams `RawBusiness` records for a search, from the Places API (New)."""

    def __init__(
        self,
        client: PlacesTextSearchClient,
        *,
        fingerprint: Callable[[RawBusiness], Fingerprint],
        retry_policy: RetryPolicy,
        max_pages: int,
    ) -> None:
        self._client = client
        self._fingerprint = fingerprint
        self._retry_policy = retry_policy
        self._max_pages = max_pages

    @property
    def source(self) -> SourceType:
        return SourceType.GOOGLE_PLACES

    @property
    def requires_browser(self) -> bool:
        """No: a JSON API, nothing to render."""
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        # Unused: this provider fetches from the server. See `ScraperPort.scrape`.
        del job_id
        context = {"provider": self.source.value, "term": query.term}
        region = _REGION_BY_COUNTRY_CODE.get(query.country_code or "")
        logger.info(
            "Starting Google Places search.",
            extra={"provider": self.source.value, "term": query.term, "max": query.max_results},
        )

        yielded = 0
        pages = 0
        seen: set[Fingerprint] = set()
        token: str | None = None
        while yielded < query.max_results and pages < self._max_pages:
            page = await self._page(query.term, region, token)
            pages += 1
            for place in page.places:
                business = parse_place(place, category=query.category)
                if business is None:
                    continue
                try:
                    fingerprint = self._fingerprint(business)
                except InvalidFingerprintError:
                    continue  # a record with no usable identity is not a lead
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                yielded += 1
                yield business
                if yielded >= query.max_results:
                    break
            token = page.next_page_token
            if not token:
                break

        if yielded == 0:
            raise NoResultsError(
                f"Google Places returned no results for {query.term!r}.", details=context
            )
        logger.info(
            "Google Places search finished.",
            extra={
                "provider": self.source.value,
                "term": query.term,
                "count": yielded,
                "requests": pages,
            },
        )

    async def _page(self, text_query: str, region: str | None, token: str | None) -> PlacesPage:
        # Always a full page: a page is billed as one request however small, and
        # follow-up pages must repeat the first request.
        return await retry_async(
            lambda: self._client.search(
                text_query, page_size=PAGE_SIZE_MAX, region_code=region, page_token=token
            ),
            policy=self._retry_policy,
            description=f"google places search for {text_query!r}",
        )
