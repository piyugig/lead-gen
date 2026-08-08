"""Tests for the scraper registry.

The registry is a small lookup, but two behaviours matter: an unknown provider
must raise the caller-facing `ProviderNotFoundError` (not a bare `KeyError`), and
registering two scrapers for one source must fail loudly rather than silently
shadowing one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from app.core.exceptions import ProviderNotFoundError
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.scraper import ScraperPort
from app.modules.scraping.registry import ScraperRegistry

pytestmark = pytest.mark.unit


class FakeScraper(ScraperPort):
    def __init__(self, source: SourceType) -> None:
        self._source = source

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        yield RawBusiness(source=self._source, name="Example")


class TestRegistration:
    def test_a_registered_scraper_is_returned_by_its_source(self) -> None:
        scraper = FakeScraper(SourceType.GOOGLE_MAPS)
        registry = ScraperRegistry([scraper])

        assert registry.get(SourceType.GOOGLE_MAPS) is scraper
        assert SourceType.GOOGLE_MAPS in registry

    def test_available_lists_registered_sources_in_order(self) -> None:
        registry = ScraperRegistry(
            [FakeScraper(SourceType.GOOGLE_MAPS), FakeScraper(SourceType.JUST_DIAL)]
        )

        assert registry.available == (SourceType.GOOGLE_MAPS, SourceType.JUST_DIAL)

    def test_registering_two_scrapers_for_one_source_is_rejected(self) -> None:
        registry = ScraperRegistry([FakeScraper(SourceType.GOOGLE_MAPS)])

        with pytest.raises(ValueError, match="already registered"):
            registry.register(FakeScraper(SourceType.GOOGLE_MAPS))


class TestLookupFailure:
    def test_an_unknown_provider_raises_provider_not_found(self) -> None:
        registry = ScraperRegistry([FakeScraper(SourceType.GOOGLE_MAPS)])

        with pytest.raises(ProviderNotFoundError) as excinfo:
            registry.get(SourceType.JUST_DIAL)

        assert excinfo.value.details["requested"] == "just_dial"
        assert excinfo.value.details["available"] == ["google_maps"]

    def test_an_empty_registry_reports_nothing_available(self) -> None:
        registry = ScraperRegistry()

        assert registry.available == ()
        assert SourceType.GOOGLE_MAPS not in registry
