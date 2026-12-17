"""In-memory client-scrape broker: routes one scrape between a job and a browser.

Implements `ClientScrapeBrokerPort` with an `asyncio.Queue` per open task. The
server side awaits that queue; the client side fills it over HTTP. Both run in the
same event loop, so no locking is needed beyond what asyncio already gives -- every
method below runs to completion between awaits.

**Single-process by design, like the rate limiter.** State lives in this process,
so a second backend instance would not see these tasks. That is correct for the
current single-container deployment and is called out in `DEPLOYMENT.md`; a
multi-instance deployment would need shared state (Redis) here and in
`common/rate_limiter.py` both.

The hard part is not delivery -- it is the cases where the client stops answering,
which are ordinary rather than exceptional: users close side panels. Two bounds
cover it:

* **claim timeout** -- nobody took the task at all (the panel was never open).
* **idle timeout** -- someone took it, then went quiet mid-scrape.

Either one ends the stream with `ClientScrapeUnavailableError` instead of leaving a
job holding a scheduler slot until the process dies.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from app.core.exceptions import (
    BlockedByTargetError,
    ClientScrapeUnavailableError,
    ConflictError,
    NoResultsError,
    ScraperError,
    ScrapeTaskNotFoundError,
    ValidationError,
)
from app.core.logging_config import get_logger
from app.domain.client_scrape import ScrapeOutcome, ScrapeTask
from app.domain.entities import RawBusiness
from app.domain.ports.client_scrape import ClientScrapeBrokerPort

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _Batch:
    """Findings delivered while the task is still running."""

    businesses: tuple[RawBusiness, ...]


@dataclass(frozen=True, slots=True)
class _End:
    """The task is over. Queued as a message rather than set as a flag, so the
    stream drains everything already delivered before it reacts -- which is what
    makes partial results survive a blocked or failed scrape."""

    outcome: ScrapeOutcome
    message: str


_Message = _Batch | _End


@dataclass(slots=True)
class _OpenTask:
    """One published task and the channel feeding its stream."""

    task: ScrapeTask
    queue: asyncio.Queue[_Message] = field(default_factory=asyncio.Queue)
    claimed: bool = False
    delivered: int = 0


class InMemoryClientScrapeBroker(ClientScrapeBrokerPort):
    """Routes scrape instructions between running jobs and users' browsers."""

    def __init__(
        self,
        *,
        claim_timeout_s: float = 60.0,
        idle_timeout_s: float = 120.0,
        max_records_multiplier: float = 3.0,
    ) -> None:
        """Build the broker.

        Args:
            claim_timeout_s: How long a published task waits to be taken before
                the job gives up on it. Sized for "the panel is closed right now",
                not for network latency.
            idle_timeout_s: How long a claimed task may go without a delivery or a
                finish. Must comfortably exceed the client's slowest single page,
                or a working scrape would be declared dead mid-run.
            max_records_multiplier: Ceiling on a task's total delivered records, as
                a multiple of the search's own `max_results`. The client is
                untrusted input: without this, one caller could stream unbounded
                records into a job's enrichment queue and its database writes.
                Above 1 because deduplication happens downstream of delivery, so an
                honest client legitimately sends more rows than the search keeps.
        """
        self._claim_timeout_s = claim_timeout_s
        self._idle_timeout_s = idle_timeout_s
        self._max_records_multiplier = max_records_multiplier
        self._tasks: dict[str, _OpenTask] = {}

    # -- Server side --------------------------------------------------------

    async def open(self, task: ScrapeTask) -> None:
        if task.task_id in self._tasks:
            raise ConflictError(
                "That scrape task is already open.",
                details={"task_id": task.task_id, "job_id": task.job_id},
            )
        self._tasks[task.task_id] = _OpenTask(task=task)
        logger.debug(
            "Scrape task published.",
            extra={"task_id": task.task_id, "job_id": task.job_id, "area": task.location},
        )

    async def stream(self, task_id: str) -> AsyncIterator[RawBusiness]:
        """Yield delivered businesses until the client finishes or falls silent."""
        entry = self._tasks.get(task_id)
        if entry is None:
            raise ScrapeTaskNotFoundError(details={"task_id": task_id})

        while True:
            # The wait is bounded by whichever phase the task is in: nobody has
            # taken it yet, or someone took it and should be reporting progress.
            timeout = self._idle_timeout_s if entry.claimed else self._claim_timeout_s
            try:
                message = await asyncio.wait_for(entry.queue.get(), timeout=timeout)
            except TimeoutError as exc:
                raise self._unavailable(entry) from exc

            if isinstance(message, _Batch):
                for business in message.businesses:
                    yield business
                continue

            self._raise_for_outcome(entry.task, message)
            return

    async def close(self, task_id: str) -> None:
        if self._tasks.pop(task_id, None) is not None:
            logger.debug("Scrape task closed.", extra={"task_id": task_id})

    # -- Client side --------------------------------------------------------

    async def claim(self, job_id: str) -> ScrapeTask | None:
        for entry in self._tasks.values():
            if entry.task.job_id == job_id and not entry.claimed:
                entry.claimed = True
                logger.debug(
                    "Scrape task claimed.",
                    extra={"task_id": entry.task.task_id, "job_id": job_id},
                )
                return entry.task
        return None

    def task_for(self, task_id: str) -> ScrapeTask | None:
        entry = self._tasks.get(task_id)
        return entry.task if entry is not None else None

    async def deliver(self, task_id: str, businesses: Sequence[RawBusiness]) -> None:
        entry = self._require(task_id)
        self._enforce_record_cap(entry, len(businesses))
        # A client that delivers without having claimed (a panel reopened mid-run)
        # is still doing the work, so treat it as claimed: the stream then waits on
        # the idle bound rather than the much shorter claim bound.
        entry.claimed = True
        entry.delivered += len(businesses)
        await entry.queue.put(_Batch(tuple(businesses)))

    async def finish(self, task_id: str, outcome: ScrapeOutcome, message: str = "") -> None:
        entry = self._require(task_id)
        await entry.queue.put(_End(outcome, message))
        logger.debug(
            "Scrape task finished by its client.",
            extra={"task_id": task_id, "outcome": outcome.value},
        )

    # -- Job control --------------------------------------------------------

    async def abort(self, job_id: str) -> None:
        for entry in list(self._tasks.values()):
            if entry.task.job_id == job_id:
                await entry.queue.put(_End(ScrapeOutcome.ERROR, "The search was cancelled."))
                logger.debug(
                    "Scrape task aborted.",
                    extra={"task_id": entry.task.task_id, "job_id": job_id},
                )

    # -- Internals ----------------------------------------------------------

    def _enforce_record_cap(self, entry: _OpenTask, incoming: int) -> None:
        """Refuse a delivery that would take a task past its record ceiling.

        The client is untrusted input. Without this, a caller holding a valid token
        could stream records without end into a job's enrichment queue and its
        database writes -- a resource-exhaustion path that no server-side provider
        has, because those are bounded by our own collector.
        """
        allowed = int(entry.task.max_results * self._max_records_multiplier)
        if entry.delivered + incoming <= allowed:
            return
        logger.warning(
            "Refusing a client delivery over the task's record ceiling.",
            extra={
                "task_id": entry.task.task_id,
                "job_id": entry.task.job_id,
                "delivered": entry.delivered,
                "incoming": incoming,
                "allowed": allowed,
            },
        )
        raise ValidationError(
            "This search has already received all the results it asked for.",
            details={"task_id": entry.task.task_id, "allowed": allowed},
        )

    def _require(self, task_id: str) -> _OpenTask:
        entry = self._tasks.get(task_id)
        if entry is None:
            raise ScrapeTaskNotFoundError(details={"task_id": task_id})
        return entry

    def _unavailable(self, entry: _OpenTask) -> ClientScrapeUnavailableError:
        """The error for a client that never arrived, or stopped answering."""
        if entry.claimed:
            # No word on leads already sent: the job's state says whether any were
            # kept (PARTIAL), and this message also lands in FAILED results.
            message = (
                "The browser running this search stopped responding "
                f"(no activity for {self._idle_timeout_s:.0f}s)."
            )
            reason = "idle"
        else:
            message = (
                f"No browser picked this search up within {self._claim_timeout_s:.0f}s. "
                "Open the extension's side panel and keep it open while a search runs."
            )
            reason = "unclaimed"
        logger.warning(
            "Client scrape task lapsed.",
            extra={"task_id": entry.task.task_id, "job_id": entry.task.job_id, "reason": reason},
        )
        return ClientScrapeUnavailableError(message, details={"reason": reason})

    def _raise_for_outcome(self, task: ScrapeTask, end: _End) -> None:
        """Turn the client's reported outcome into the runner's own vocabulary.

        Every branch raises an error the job runner already handles for
        server-side providers, which is why a client-executed scrape needed no new
        cases in the job state machine: `NO_RESULTS` finishes the job COMPLETED
        with what it has; `BLOCKED` and anything else finish PARTIAL when leads
        were already delivered (they are kept), and FAILED -- `BLOCKED_BY_TARGET`
        or the error's own code -- when nothing was.
        """
        if end.outcome is ScrapeOutcome.OK:
            return
        context = {"provider": task.source.value, "term": task.term, "area": task.location}
        if end.outcome is ScrapeOutcome.NO_RESULTS:
            raise NoResultsError(details=context)
        if end.outcome is ScrapeOutcome.BLOCKED:
            raise BlockedByTargetError(
                end.message or "The map site blocked the search in your browser.",
                details=context,
            )
        raise ScraperError(end.message or "The search failed in your browser.", details=context)
