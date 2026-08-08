"""`ClientScraper` -- the provider whose fetching happens in the user's browser
(Milestone 7, M7.1).

Two things matter here and nothing else does:

* it behaves like any other `ScraperPort`, so the job runner needed no changes;
* it always releases its task, including on the paths that are easy to forget --
  a failure mid-stream, and a caller that abandons the generator early.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from typing import Any

import pytest

from app.core.exceptions import BlockedByTargetError
from app.domain.client_scrape import ScrapeOutcome
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.enums import SourceType
from app.infrastructure.client_scrape import InMemoryClientScrapeBroker
from app.modules.scraping.providers.client import ClientScraper

pytestmark = pytest.mark.unit

_JOB = "job-1"


def _query(*, location: str = "Jaipur", max_results: int = 10) -> SearchQuery:
    return SearchQuery(
        category="dentist",
        location=location,
        max_results=max_results,
        providers=(SourceType.GOOGLE_MAPS_CLIENT,),
        expand=False,
    )


def _instructions(query: SearchQuery) -> Mapping[str, Any]:
    return {"card": "div.result", "term": query.term}


def _scraper(broker: InMemoryClientScrapeBroker) -> ClientScraper:
    return ClientScraper(
        source=SourceType.GOOGLE_MAPS_CLIENT,
        broker=broker,
        instructions=_instructions,
    )


def _business(name: str) -> RawBusiness:
    return RawBusiness(source=SourceType.GOOGLE_MAPS_CLIENT, name=name, source_ref=name)


async def _claimed_task_id(broker: InMemoryClientScrapeBroker) -> str:
    """Wait for the scraper to publish a task, then claim it as a client would."""
    for _ in range(100):
        task = await broker.claim(_JOB)
        if task is not None:
            return task.task_id
        await asyncio.sleep(0.01)
    raise AssertionError("The scraper never published a task.")


class TestPortContract:
    def test_it_reports_the_source_it_was_built_for(self) -> None:
        assert _scraper(InMemoryClientScrapeBroker()).source is SourceType.GOOGLE_MAPS_CLIENT

    def test_it_does_not_require_the_servers_browser(self) -> None:
        # The browser involved is the *user's*. Declaring True would queue these
        # scrapes behind a server-side bottleneck they never touch.
        assert _scraper(InMemoryClientScrapeBroker()).requires_browser is False


class TestStreaming:
    async def test_it_streams_what_the_client_delivers(self) -> None:
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = _scraper(broker)
        collected: list[RawBusiness] = []

        async def consume() -> None:
            async for business in scraper.scrape(_query(), job_id=_JOB):
                collected.append(business)

        consumer = asyncio.create_task(consume())
        task_id = await _claimed_task_id(broker)
        await broker.deliver(task_id, [_business("A"), _business("B")])
        await broker.finish(task_id, ScrapeOutcome.OK)
        await consumer

        assert [business.name for business in collected] == ["A", "B"]

    async def test_the_published_task_describes_the_query(self) -> None:
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = _scraper(broker)

        consumer = asyncio.create_task(
            _collect(scraper.scrape(_query(location="Udaipur", max_results=25), job_id=_JOB))
        )
        for _ in range(100):
            task = await broker.claim(_JOB)
            if task is not None:
                break
            await asyncio.sleep(0.01)
        assert task is not None

        assert task.job_id == _JOB
        assert task.location == "Udaipur"
        assert task.max_results == 25
        assert task.source is SourceType.GOOGLE_MAPS_CLIENT
        # Built by the injected builder -- the provider itself knows no selectors.
        assert task.instructions["card"] == "div.result"

        await broker.finish(task.task_id, ScrapeOutcome.OK)
        await consumer

    async def test_each_scrape_gets_its_own_task(self) -> None:
        # An expanding search calls scrape() once per locality; reusing an id
        # would collide on the broker and let one area's results land in another.
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = _scraper(broker)
        seen: set[str] = set()

        for location in ("Jaipur", "Ajmer"):
            consumer = asyncio.create_task(
                _collect(scraper.scrape(_query(location=location), job_id=_JOB))
            )
            task_id = await _claimed_task_id(broker)
            seen.add(task_id)
            await broker.finish(task_id, ScrapeOutcome.OK)
            await consumer

        assert len(seen) == 2


class TestCleanup:
    async def test_the_task_is_released_after_a_clean_finish(self) -> None:
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = _scraper(broker)

        consumer = asyncio.create_task(_collect(scraper.scrape(_query(), job_id=_JOB)))
        task_id = await _claimed_task_id(broker)
        await broker.finish(task_id, ScrapeOutcome.OK)
        await consumer

        assert await broker.claim(_JOB) is None

    async def test_the_task_is_released_after_a_failure(self) -> None:
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = _scraper(broker)

        async def consume() -> None:
            with pytest.raises(BlockedByTargetError):
                await _collect(scraper.scrape(_query(), job_id=_JOB))

        consumer = asyncio.create_task(consume())
        task_id = await _claimed_task_id(broker)
        await broker.finish(task_id, ScrapeOutcome.BLOCKED, "Blocked.")
        await consumer

        assert await broker.claim(_JOB) is None

    async def test_the_task_is_released_when_the_caller_stops_early(self) -> None:
        # The collector caps at max_results by closing the generator; without the
        # finally, that path would leak a task for the life of the process.
        broker = InMemoryClientScrapeBroker(claim_timeout_s=2.0, idle_timeout_s=2.0)
        scraper = _scraper(broker)
        stream = scraper.scrape(_query(), job_id=_JOB)

        consumer = asyncio.create_task(_first(stream))
        task_id = await _claimed_task_id(broker)
        await broker.deliver(task_id, [_business("Only one")])
        await consumer
        # Narrowed the way `ResultCollector` does it in production: the port
        # promises only an AsyncIterator, so closing is conditional on the object
        # actually being a generator.
        assert isinstance(stream, AsyncGenerator)
        await stream.aclose()

        assert await broker.claim(_JOB) is None


async def _collect(stream: Any) -> list[RawBusiness]:
    return [business async for business in stream]


async def _first(stream: Any) -> RawBusiness:
    async for business in stream:
        return business  # type: ignore[no-any-return]
    raise AssertionError("The stream yielded nothing.")
