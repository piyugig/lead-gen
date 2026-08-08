"""The client-scrape broker port.

The broker is the meeting point between two halves of one scrape that run in
different processes on different machines: the **server side** (a `ScraperPort`
adapter inside a running job, which needs a stream of businesses) and the
**client side** (HTTP calls from the user's extension, which has the businesses).

Neither half knows about the other. The job runner never learns that a browser
somewhere is doing its fetching; the API layer never learns which job is waiting.
They only share this port, which is why the runner needed no restructuring to
gain a whole new execution model.

Lifecycle of one task
---------------------
    server: open(task)                  -- publish the instruction
    client: claim(job_id)      -> task  -- take it
    client: deliver(batch)     xN       -- report findings as they are found
    server: stream(task_id)             -- receives them, yields them onward
    client: finish(task_id, outcome)    -- say how it ended
    server: close(task_id)              -- always, in a finally

Two rules make it safe rather than merely workable:

**A task must never outlive its client.** If the extension is closed, the browser
crashes or the machine sleeps, nothing will ever call `finish`. An implementation
must therefore bound the wait and end the stream itself -- see `stream`. A job
that hangs forever on a vanished client would hold a scheduler slot for as long as
the process lives.

**A cancelled search must not wait for a lease to lapse.** `abort` exists so the
API's cancel endpoint can end an in-flight stream immediately; without it,
cancelling a client-executed search would appear to do nothing until the lease
timed out.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence

from app.domain.client_scrape import ScrapeOutcome, ScrapeTask
from app.domain.entities import RawBusiness


class ClientScrapeBrokerPort(ABC):
    """Routes one scrape instruction between a running job and a remote client."""

    # -- Server side --------------------------------------------------------

    @abstractmethod
    async def open(self, task: ScrapeTask) -> None:
        """Publish a task so the job's client can claim it.

        Raises:
            ConflictError: if this task id is already open. Ids are generated per
                task, so a collision means a bug rather than a race.
        """

    @abstractmethod
    def stream(self, task_id: str) -> AsyncIterator[RawBusiness]:
        """Yield businesses as the client delivers them, until the task ends.

        Implementations are async generators. The stream ends normally when the
        client finishes with `ScrapeOutcome.OK`. Any other outcome raises **after**
        everything already delivered has been yielded, so partial findings survive
        -- the same contract `ScraperPort.scrape` states, for the same reason.

        A client that stops answering must not hang the job: an implementation
        bounds the wait (for the claim, and between deliveries) and raises when
        that bound is exceeded, so a closed browser ends the task rather than
        holding a scheduler slot indefinitely.
        """

    @abstractmethod
    async def close(self, task_id: str) -> None:
        """Forget a task. Idempotent, and safe to call on an unknown id.

        The server side must call this in a `finally`: without it a task whose job
        died would sit in memory forever, and a late client could still deliver
        into it.
        """

    # -- Client side --------------------------------------------------------

    @abstractmethod
    async def claim(self, job_id: str) -> ScrapeTask | None:
        """Take this job's waiting task, or None if it has no work right now.

        None is an ordinary answer, not an error: the server may be between areas
        of an expanding search, so the client is expected to ask again.
        """

    @abstractmethod
    def task_for(self, task_id: str) -> ScrapeTask | None:
        """The open task with this id, or None if it is unknown or already over.

        A read-only lookup, so the API layer can authorise a delivery *before*
        accepting its body: the caller must own the job the task belongs to. It is
        deliberately not part of `deliver`, because "who may write here" is an
        authorisation question and belongs in the API, not in the broker.
        """

    @abstractmethod
    async def deliver(self, task_id: str, businesses: Sequence[RawBusiness]) -> None:
        """Hand a batch of findings to the waiting stream.

        Raises:
            NotFoundError: if the task is unknown, already finished, or was
                aborted. The API layer turns this into a 404 so a stale client
                learns to stop rather than retrying forever.
        """

    @abstractmethod
    async def finish(self, task_id: str, outcome: ScrapeOutcome, message: str = "") -> None:
        """End a task, telling the stream how it went.

        `message` is surfaced to the user when the outcome is not `OK`, so it
        should explain what the client saw, not merely restate the outcome.

        Raises:
            NotFoundError: as for `deliver`.
        """

    # -- Job control --------------------------------------------------------

    @abstractmethod
    async def abort(self, job_id: str) -> None:
        """End every open task for a job at once. Idempotent.

        Called when a search is cancelled, so the waiting stream stops immediately
        instead of lingering until its lease expires. Safe on a job with no tasks.
        """
