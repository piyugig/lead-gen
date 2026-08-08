"""The scraper port.

A scraper takes a `SearchQuery` and yields the businesses it finds. The single
most important thing about this interface is that it **streams**: `scrape`
returns an async iterator, not a list. A Google Maps scrape can be interrupted
by a CAPTCHA halfway through, and streaming is what lets the job runner keep
every lead produced before the interruption and finalise the job as `PARTIAL`
rather than losing the whole run.

Each provider (Google Maps, later JustDial) is an adapter implementing this port
and living in `app.modules.scraping.providers`. The job runner selects one by
its `source` through the `ScraperRegistry`, so adding a provider never touches
the runner.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType


class ScraperPort(ABC):
    """Streams raw businesses for a search query from one provider."""

    @property
    @abstractmethod
    def source(self) -> SourceType:
        """The provider this scraper represents. Its key in the registry."""

    @property
    @abstractmethod
    def requires_browser(self) -> bool:
        """Whether a scrape drives the shared browser.

        The job runner bounds how many scrapes of each kind run at once
        (Milestone 6, P4.2a): browser scrapes share one Chromium and, when the
        target is a search engine, one IP -- so a handful in parallel multiplies
        both memory use and anti-bot exposure. A browser-free provider (an HTTP
        API) is limited instead by that endpoint's politeness policy, which is a
        much wider bound.

        Deliberately abstract with no default: a new provider must state its own
        cost, because the runner must never carry a hardcoded list of sources.
        """

    @abstractmethod
    def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        """Yield businesses matching the query, one at a time.

        Implementations are async generators. They must yield results as they
        are found rather than accumulating them, so an interruption leaves the
        already-yielded leads intact. When the target blocks the scrape partway
        (a CAPTCHA, an IP ban), raise the matching `ScraperError` *after*
        yielding what was gathered -- the job runner turns that into a `PARTIAL`
        job, keeping the partial results.

        Args:
            query: What to search for. An expanding search calls this once per
                locality with the same term and a different location, so a
                provider must not assume one call per job.
            job_id: Which search this scrape belongs to. Most providers ignore it
                -- they simply fetch and parse. A **client-executed** provider
                (Milestone 7) cannot: the work happens in a specific user's
                browser, and the job is how the two halves find each other.

                Required rather than optional because the runner already has it at
                every call site, and because the alternative -- the runner
                inspecting the provider's type to decide what to pass -- would put
                provider knowledge back into the runner that `requires_browser`
                deliberately took out.
        """
