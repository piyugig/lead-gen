"""The scraper registry: a lookup from provider to its scraper.

The job runner is handed a `SearchQuery` whose `providers` name which sources to
scrape; it resolves each to a `ScraperPort` through this registry. That
indirection is what keeps the runner ignorant of concrete providers -- adding
JustDial in a later step means registering one adapter in the container, with no
change to the runner or this class.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.core.exceptions import ProviderNotFoundError
from app.domain.enums import SourceType
from app.domain.ports.scraper import ScraperPort


class ScraperRegistry:
    """An immutable-after-construction map of `SourceType` to `ScraperPort`."""

    def __init__(self, scrapers: Iterable[ScraperPort] = ()) -> None:
        self._by_source: dict[SourceType, ScraperPort] = {}
        for scraper in scrapers:
            self.register(scraper)

    def register(self, scraper: ScraperPort) -> None:
        """Add a scraper, keyed by its `source`.

        Raises:
            ValueError: if a scraper for that source is already registered.
                Two providers claiming the same source is a wiring mistake that
                must fail loudly at startup, not silently shadow one another.
        """
        if scraper.source in self._by_source:
            raise ValueError(
                f"A scraper for source {scraper.source.value!r} is already registered."
            )
        self._by_source[scraper.source] = scraper

    def get(self, source: SourceType) -> ScraperPort:
        """Return the scraper for `source`.

        Raises:
            ProviderNotFoundError: if no scraper is registered for it. This is a
                caller-facing error (the request named an unavailable provider),
                so it carries the stable `PROVIDER_NOT_FOUND` code and a 404.
        """
        try:
            return self._by_source[source]
        except KeyError:
            raise ProviderNotFoundError(
                f"No scraper is available for the provider {source.value!r}.",
                details={
                    "requested": source.value,
                    "available": [s.value for s in self.available],
                },
            ) from None

    def __contains__(self, source: SourceType) -> bool:
        return source in self._by_source

    @property
    def available(self) -> tuple[SourceType, ...]:
        """The sources that have a registered scraper, in registration order."""
        return tuple(self._by_source)
