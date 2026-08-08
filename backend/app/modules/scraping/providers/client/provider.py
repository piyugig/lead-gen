"""`ClientScraper`: a provider whose fetching happens in the user's browser.

Every other `ScraperPort` in this package answers "how do I fetch this?". This one
answers "who fetches this, and where from?" -- and the answer is the extension, on
the user's machine, from the user's IP. That single change is the whole point of
Milestone 7: a hosted deployment stops routing every tenant's Google traffic
through one address that Google can block once and take the product down for
everybody.

From the job runner's side nothing is special. It asks a registered provider to
stream businesses; it gets a stream of businesses. It never learns that the
records travelled over HTTP from a browser, which is exactly why fair scheduling,
expansion, deduplication, enrichment, persistence and the job state machine all
kept working without modification.

What this class actually does is small, and deliberately so:

1. mint a task from the query (the instructions come from an injected builder, so
   this class holds no knowledge of Google Maps or of CSS selectors);
2. publish it on the broker for the job's client to claim;
3. yield what the client delivers, until it finishes or falls silent;
4. close the task -- always.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any
from uuid import uuid4

from app.core.logging_config import get_logger
from app.domain.client_scrape import ScrapeTask
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.domain.ports.client_scrape import ClientScrapeBrokerPort
from app.domain.ports.scraper import ScraperPort

logger = get_logger(__name__)

InstructionBuilder = Callable[[SearchQuery], Mapping[str, Any]]
"""Builds the provider-specific directions a client needs to execute a query.

Injected rather than imported so this class stays free of any one site's details:
the Google Maps builder serialises that provider's URL template, selectors and
field map (design decision D4 -- selectors are delivered by the server so a Google
redesign never requires a Chrome Web Store release).
"""


class ClientScraper(ScraperPort):
    """Streams businesses that a user's browser scraped on the server's behalf."""

    def __init__(
        self,
        *,
        source: SourceType,
        broker: ClientScrapeBrokerPort,
        instructions: InstructionBuilder,
    ) -> None:
        """Build the provider.

        Args:
            source: What the resulting leads are attributed to. Passed in rather
                than hardcoded because nothing in this class is specific to one
                site -- it is the delivery mechanism, not the source.
            broker: Where tasks are published and results arrive.
            instructions: Builds the client's directions for a query.
        """
        self._source = source
        self._broker = broker
        self._instructions = instructions

    @property
    def source(self) -> SourceType:
        return self._source

    @property
    def requires_browser(self) -> bool:
        """No -- and this is the entire economics of Milestone 7.

        A browser is certainly involved, but it is *the user's*, not the server's
        single shared Chromium. Declaring True would make client-executed scrapes
        queue behind each other for a resource they never touch, throttling every
        tenant to protect a bottleneck that no longer exists. How many of these one
        user may run at once is bounded where it belongs: `max_concurrent_jobs_per_owner`.
        """
        return False

    async def scrape(self, query: SearchQuery, *, job_id: str) -> AsyncIterator[RawBusiness]:
        task = ScrapeTask(
            task_id=uuid4().hex,
            job_id=job_id,
            source=self._source,
            term=query.term,
            location=query.location,
            max_results=query.max_results,
            instructions=self._instructions(query),
        )
        await self._broker.open(task)
        logger.info(
            "Waiting for a client to run this scrape.",
            extra={
                "provider": self._source.value,
                "term": query.term,
                "area": query.location,
                "task_id": task.task_id,
            },
        )
        yielded = 0
        try:
            async for business in self._broker.stream(task.task_id):
                yielded += 1
                yield business
        finally:
            # Unconditional: a cancelled job, a failed client and a clean finish
            # must all release the task, or it would sit in memory for the life of
            # the process and a late client could still deliver into it.
            await self._broker.close(task.task_id)
            logger.info(
                "Client scrape finished.",
                extra={"task_id": task.task_id, "yielded": yielded},
            )
