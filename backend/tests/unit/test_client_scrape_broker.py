"""The in-memory client-scrape broker (Milestone 7, M7.1).

The broker is where a job waiting for leads meets a browser producing them. Its
happy path is trivial; everything interesting is what happens when the browser
does not behave -- which, since browsers are closed by people, is routine rather
than exceptional. These tests are weighted accordingly.

Timeouts are set in milliseconds throughout so lease behaviour is asserted in real
time without the suite waiting for it.
"""

from __future__ import annotations

import asyncio

import pytest

from app.core.exceptions import (
    BlockedByTargetError,
    ClientScrapeUnavailableError,
    ConflictError,
    NoResultsError,
    ScraperError,
    ScrapeTaskNotFoundError,
)
from app.domain.client_scrape import ScrapeOutcome, ScrapeTask
from app.domain.entities import RawBusiness
from app.domain.enums import SourceType
from app.infrastructure.client_scrape import InMemoryClientScrapeBroker

pytestmark = pytest.mark.unit


def _task(task_id: str = "t1", job_id: str = "j1") -> ScrapeTask:
    return ScrapeTask(
        task_id=task_id,
        job_id=job_id,
        source=SourceType.GOOGLE_MAPS_CLIENT,
        term="dentist in Jaipur",
        location="Jaipur",
        max_results=10,
        instructions={"url": "https://example.test/{query}"},
    )


def _business(name: str) -> RawBusiness:
    return RawBusiness(source=SourceType.GOOGLE_MAPS_CLIENT, name=name, source_ref=name)


def _broker(*, claim_s: float = 5.0, idle_s: float = 5.0) -> InMemoryClientScrapeBroker:
    return InMemoryClientScrapeBroker(claim_timeout_s=claim_s, idle_timeout_s=idle_s)


async def _drain(broker: InMemoryClientScrapeBroker, task_id: str) -> list[RawBusiness]:
    return [business async for business in broker.stream(task_id)]


class TestDelivery:
    async def test_a_client_delivers_businesses_to_the_waiting_stream(self) -> None:
        broker = _broker()
        await broker.open(_task())
        collected: list[RawBusiness] = []

        async def consume() -> None:
            async for business in broker.stream("t1"):
                collected.append(business)

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)  # let the stream start waiting
        await broker.claim("j1")
        await broker.deliver("t1", [_business("A"), _business("B")])
        await broker.finish("t1", ScrapeOutcome.OK)
        await consumer

        assert [business.name for business in collected] == ["A", "B"]

    async def test_batches_arriving_before_the_stream_starts_are_not_lost(self) -> None:
        # The client can be quicker off the mark than the consumer; the queue must
        # hold the batch rather than drop it.
        broker = _broker()
        await broker.open(_task())
        await broker.claim("j1")
        await broker.deliver("t1", [_business("Early")])
        await broker.finish("t1", ScrapeOutcome.OK)

        assert [business.name for business in await _drain(broker, "t1")] == ["Early"]

    async def test_a_second_task_with_the_same_id_is_a_conflict(self) -> None:
        broker = _broker()
        await broker.open(_task())

        with pytest.raises(ConflictError):
            await broker.open(_task())


class TestOutcomes:
    async def test_ok_ends_the_stream_cleanly(self) -> None:
        broker = _broker()
        await broker.open(_task())
        await broker.finish("t1", ScrapeOutcome.OK)

        assert await _drain(broker, "t1") == []

    async def test_no_results_raises_the_runners_own_no_results_error(self) -> None:
        broker = _broker()
        await broker.open(_task())
        await broker.finish("t1", ScrapeOutcome.NO_RESULTS)

        with pytest.raises(NoResultsError):
            await _drain(broker, "t1")

    async def test_blocked_raises_blocked_by_target(self) -> None:
        broker = _broker()
        await broker.open(_task())
        await broker.finish("t1", ScrapeOutcome.BLOCKED, "Unusual traffic page.")

        with pytest.raises(BlockedByTargetError) as caught:
            await _drain(broker, "t1")
        assert "Unusual traffic" in caught.value.message

    async def test_error_raises_a_scraper_error(self) -> None:
        broker = _broker()
        await broker.open(_task())
        await broker.finish("t1", ScrapeOutcome.ERROR, "The tab crashed.")

        with pytest.raises(ScraperError):
            await _drain(broker, "t1")

    async def test_findings_delivered_before_a_failure_are_still_yielded(self) -> None:
        # The PARTIAL guarantee: a scrape that dies at the end must not cost the
        # user everything it had already found.
        broker = _broker()
        await broker.open(_task())
        await broker.deliver("t1", [_business("Kept")])
        await broker.finish("t1", ScrapeOutcome.BLOCKED, "Blocked halfway.")

        collected: list[RawBusiness] = []
        with pytest.raises(BlockedByTargetError):
            async for business in broker.stream("t1"):
                collected.append(business)

        assert [business.name for business in collected] == ["Kept"]


class TestLeases:
    async def test_a_task_nobody_claims_lapses_instead_of_hanging(self) -> None:
        broker = _broker(claim_s=0.05)
        await broker.open(_task())

        with pytest.raises(ClientScrapeUnavailableError) as caught:
            await _drain(broker, "t1")
        assert caught.value.details["reason"] == "unclaimed"

    async def test_a_claimed_task_that_goes_quiet_lapses(self) -> None:
        broker = _broker(claim_s=5.0, idle_s=0.05)
        await broker.open(_task())
        await broker.claim("j1")

        with pytest.raises(ClientScrapeUnavailableError) as caught:
            await _drain(broker, "t1")
        assert caught.value.details["reason"] == "idle"

    async def test_delivering_resets_the_idle_wait(self) -> None:
        # Proves the bound is on *silence*, not on total duration: a long but
        # active scrape must not be declared dead.
        broker = _broker(claim_s=5.0, idle_s=0.15)
        await broker.open(_task())
        await broker.claim("j1")
        collected: list[RawBusiness] = []

        async def consume() -> None:
            async for business in broker.stream("t1"):
                collected.append(business)

        consumer = asyncio.create_task(consume())
        for index in range(4):  # 4 x 0.05s = longer than one idle window
            await asyncio.sleep(0.05)
            await broker.deliver("t1", [_business(f"B{index}")])
        await broker.finish("t1", ScrapeOutcome.OK)
        await consumer

        assert len(collected) == 4

    async def test_a_lapsed_lease_keeps_what_had_already_arrived(self) -> None:
        broker = _broker(claim_s=5.0, idle_s=0.05)
        await broker.open(_task())
        await broker.deliver("t1", [_business("Sent before the panel closed")])

        collected: list[RawBusiness] = []
        with pytest.raises(ClientScrapeUnavailableError):
            async for business in broker.stream("t1"):
                collected.append(business)

        assert len(collected) == 1


class TestClaiming:
    async def test_claim_returns_this_jobs_task_and_marks_it_taken(self) -> None:
        broker = _broker()
        await broker.open(_task())

        first = await broker.claim("j1")
        second = await broker.claim("j1")

        assert first is not None
        assert first.task_id == "t1"
        assert second is None, "a claimed task must not be handed out twice"

    async def test_a_client_cannot_claim_another_jobs_task(self) -> None:
        broker = _broker()
        await broker.open(_task(job_id="j1"))

        assert await broker.claim("j2") is None

    async def test_no_work_is_an_ordinary_answer_not_an_error(self) -> None:
        # The server may simply be between areas of an expanding search.
        assert await _broker().claim("j1") is None

    async def test_the_task_carries_its_instructions_to_the_client(self) -> None:
        # Design decision D4: selectors travel from the server, so a Google
        # redesign is a server change rather than an extension release.
        broker = _broker()
        await broker.open(_task())

        claimed = await broker.claim("j1")

        assert claimed is not None
        assert claimed.instructions == {"url": "https://example.test/{query}"}


class TestUnknownTasks:
    async def test_delivering_into_an_unknown_task_is_rejected(self) -> None:
        with pytest.raises(ScrapeTaskNotFoundError):
            await _broker().deliver("gone", [_business("A")])

    async def test_finishing_an_unknown_task_is_rejected(self) -> None:
        with pytest.raises(ScrapeTaskNotFoundError):
            await _broker().finish("gone", ScrapeOutcome.OK)

    async def test_a_closed_task_rejects_a_late_client(self) -> None:
        # A reopened side panel can still hold a stale task id; it must be told to
        # stop rather than left retrying forever.
        broker = _broker()
        await broker.open(_task())
        await broker.close("t1")

        with pytest.raises(ScrapeTaskNotFoundError):
            await broker.deliver("t1", [_business("Late")])

    async def test_closing_twice_is_harmless(self) -> None:
        broker = _broker()
        await broker.open(_task())
        await broker.close("t1")
        await broker.close("t1")  # the server side closes in a finally


class TestAbort:
    async def test_abort_ends_an_open_stream_immediately(self) -> None:
        # Without this, cancelling a client-executed search would appear to do
        # nothing until the lease expired.
        broker = _broker(claim_s=30.0, idle_s=30.0)
        await broker.open(_task())

        async def consume() -> None:
            with pytest.raises(ScraperError):
                await _drain(broker, "t1")

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)
        await broker.abort("j1")

        await asyncio.wait_for(consumer, timeout=1.0)

    async def test_abort_leaves_other_jobs_alone(self) -> None:
        broker = _broker()
        await broker.open(_task(task_id="t1", job_id="j1"))
        await broker.open(_task(task_id="t2", job_id="j2"))

        await broker.abort("j1")

        assert await broker.claim("j2") is not None

    async def test_aborting_a_job_with_no_tasks_is_harmless(self) -> None:
        await _broker().abort("never-existed")
