"""The asynchronous search job runner (Step 5).

`SearchRunner` turns the finished engine into a running application. A submitted
search is persisted `PENDING`, queued behind that **owner's** own jobs, and started
by a background dispatcher as soon as a slot frees up. Submitting returns
immediately, which is what backs the `202 + job_id` contract.

Scheduling is **fair between tenants** (Milestone 6, P4.2a). Each owner gets its own
FIFO queue and the dispatcher takes turns between the owners that have work, so one
tenant queueing fifty searches cannot delay another's next search by more than one
turn. Two bounds keep that honest: `jobs.max_concurrent_jobs` caps total parallelism
(SQLite writes and container memory are finite), and
`jobs.max_concurrent_jobs_per_owner` stops a single tenant filling the pool -- at its
default of 1, a single-user deployment still runs one job at a time, exactly as this
runner always did.

Executing one job:

* resolve each requested provider and **stream**-scrape it;
* turn each raw business into a `Lead` (skipping the unbuildable);
* feed the leads to a **bounded pool** of enrichment workers that fetch websites
  concurrently, then **upsert each lead the moment it is enriched** and link it to
  the job -- so results are visible while the job runs and a CAPTCHA never loses
  what came before it;
* tick the job's `leads_found` as it goes (a single writer, so the many workers
  never race on the job row);
* finish in exactly one terminal state.

It lives in the scraping module because it orchestrates scraping internals
(`ScraperRegistry`, `build_lead`); it drives enrichment and persistence through
their ports, never their modules. It owns error *meaning*: a CAPTCHA/block ends
the job `PARTIAL` (or `FAILED` with the block's code when nothing was delivered),
an empty search `COMPLETED`, any other scraper failure `FAILED`.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum, auto
from functools import partial

from app.core.config import JobsSection
from app.core.context import job_context
from app.core.exceptions import (
    AppError,
    BlockedByTargetError,
    CaptchaDetectedError,
    ClientScrapeUnavailableError,
    ErrorCode,
    JobAlreadyFinishedError,
    JobNotFoundError,
    NoResultsError,
)
from app.core.logging_config import get_logger
from app.domain.entities import GeoPoint, Lead, Location, RawBusiness, SearchJob, SearchQuery
from app.domain.enums import JobStatus, SourceType
from app.domain.errors import InvalidFingerprintError, InvalidLeadError
from app.domain.ports.enricher import EnricherPort
from app.domain.ports.repository import (
    JobLeadRepositoryPort,
    JobRepositoryPort,
    LeadRepositoryPort,
    LocationRepositoryPort,
)
from app.domain.ports.scraper import ScraperPort
from app.domain.value_objects import Fingerprint
from app.modules.scraping.lead_builder import build_lead
from app.modules.scraping.registry import ScraperRegistry

logger = get_logger(__name__)

# How many times the terminal job-state write is attempted before giving up.
_FINALIZE_ATTEMPTS = 3

# Errors meaning "this provider cannot go on from here": an anti-bot wall, or a
# client-executed provider whose browser went away. Per provider, never per area.
_WALL_ERRORS = (CaptchaDetectedError, BlockedByTargetError, ClientScrapeUnavailableError)

# Walls that end a job FAILED (with the wall's own error code) when they stopped it
# before a single lead was delivered -- a revoked API key or an exhausted quota
# would otherwise read as a PARTIAL success with nothing in it. A client scrape
# whose browser went away is left PARTIAL: nobody ran the search, it did not fail.
_FAIL_WHEN_EMPTY = (CaptchaDetectedError, BlockedByTargetError)

# The per-search phone region ("91"/"1") also tells the location catalogue which
# country's rows to expand over -- there is no country column, so it is inferred
# from pincode length (5 = US, 6 = India). Anything else leaves the catalogue
# unconstrained by country.
_COUNTRY_BY_CODE = {"1": "US", "91": "IN"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _area_term(area: Location) -> str:
    """Anchor a locality to its district so the provider searches the right city."""
    return f"{area.area}, {area.district}"


class _AreaOutcome(Enum):
    """How scraping one locality ended, from the sweep's point of view."""

    SCRAPED = auto()  # covered (leads added, or cleanly empty)
    SKIPPED = auto()  # a scrape error -- that one area only
    BLOCKED = auto()  # an anti-bot wall: every further area would hit it too
    CANCELLED = auto()


class _Stop(Enum):
    """Why an expanding sweep stopped -- folded into the job's terminal state."""

    TARGET_MET = auto()  # reached the requested lead count
    EXHAUSTED = auto()  # ran out of reachable areas
    TIME_BUDGET = auto()  # hit the wall-clock safety stop
    AREA_CAP = auto()  # hit the absolute area ceiling
    BLOCKED = auto()  # the target (Google) blocked us; more areas only deepen it
    CANCELLED = auto()


@dataclass(slots=True)
class _SweepStats:
    """Mutable tallies threaded through an expanding sweep's phases."""

    skipped: int = 0
    # Provider searches that failed in an area another provider still covered.
    provider_failures: int = 0
    # Providers that hit an anti-bot wall, with the wall's message. A wall is
    # per-provider and per-IP: that provider sits out every later area, while the
    # others keep sweeping.
    blocked: dict[SourceType, str] = field(default_factory=dict)
    # The wall error behind each `blocked` entry, for the job's error_code when a
    # sweep is walled before it delivers anything.
    walls: dict[SourceType, AppError] = field(default_factory=dict)
    # The first non-wall provider error, so a sweep that never got through
    # anywhere fails with the same code a single-area search would. Only the first
    # is kept, and only its code and message (`_RecordedFailure`): holding every
    # area's exception would pin its traceback -- and the page HTML in its frames'
    # locals -- until the job ends. Every later non-wall error ranks the same.
    first_error: AppError | None = None
    # Whether any provider got through in any area (leads, or a clean "nothing
    # here"). A sweep that was never covered anywhere is a failure, not a PARTIAL.
    covered: bool = False


class _Counter:
    """A mutable lead tally shared between the enrichment workers and the ticker."""

    def __init__(self) -> None:
        self.value = 0

    def increment(self) -> None:
        self.value += 1


@dataclass(slots=True)
class _ActiveJob:
    """A job currently executing: its owner (for the per-owner cap) and its task."""

    owner_id: str
    task: asyncio.Task[None]


@dataclass(frozen=True, slots=True)
class _RunResult:
    """How a job's execution ended, before the count is folded in at finalisation."""

    status: JobStatus
    message: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class _RecordedFailure(AppError):
    """A provider failure's code and message, without its traceback, locals or cause.

    What an expanding sweep keeps of its first non-wall error: enough to fail the
    job with the right code and message, and nothing that pins memory. Not a wall
    and not `ClientScrapeUnavailableError`, so it ranks as the failure it records
    (`_rank_errors`); a sweep only ever records non-wall errors here.
    """

    def __init__(self, error: AppError) -> None:
        super().__init__(error.message)
        self.code = error.code


class _ProvidersPartlyFailed(Exception):
    """A single-area search where some providers got through and others failed."""

    def __init__(self, errors: list[tuple[SourceType, AppError]]) -> None:
        failed = "; ".join(f"{provider.value}: {error.message}" for provider, error in errors)
        super().__init__(f"Some providers failed, so results may be incomplete ({failed}).")


class SearchRunner:
    """Runs search jobs with per-tenant fairness, enriching each job's leads concurrently."""

    def __init__(
        self,
        *,
        job_repository: JobRepositoryPort,
        lead_repository: LeadRepositoryPort,
        job_lead_repository: JobLeadRepositoryPort,
        location_repository: LocationRepositoryPort,
        scraper_registry: ScraperRegistry,
        enricher: EnricherPort,
        config: JobsSection,
        default_country_code: str,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._job_repository = job_repository
        self._lead_repository = lead_repository
        self._job_lead_repository = job_lead_repository
        self._location_repository = location_repository
        self._scraper_registry = scraper_registry
        self._enricher = enricher
        self._config = config
        self._default_country_code = default_country_code
        self._clock = clock
        self._sleep = sleep
        self._monotonic = monotonic

        # Fair scheduling state: one FIFO queue per owner, plus a rotation over the
        # owners that have work. An owner is in `_owner_turns` exactly while it has a
        # queue in `_pending`; both are dropped together when its queue empties, so a
        # returning owner joins at the back of the line rather than keeping a stale turn.
        self._pending: dict[str, deque[str]] = {}
        self._owner_turns: deque[str] = deque()
        self._active: dict[str, _ActiveJob] = {}
        # Wakes the dispatcher on a submission or a completion -- the only two events
        # that can make a queued job startable. Avoids polling for free slots.
        self._work_ready = asyncio.Event()
        self._dispatcher: asyncio.Task[None] | None = None
        self._cancelled: set[str] = set()

        # Resource pools shared by every running job (Milestone 6, P4.2a). Scrapes
        # are bounded per *kind* -- browser scrapes share one Chromium and one IP,
        # HTTP scrapes only owe the endpoint politeness -- and enrichment is bounded
        # globally so J parallel jobs cannot multiply into J x
        # `lead_enrichment_concurrency` outbound fetches. Enrichment never waits on a
        # scrape slot, so a scrape holding one while its queue drains cannot deadlock.
        self._browser_slots = asyncio.Semaphore(config.browser_scrape_concurrency)
        self._browserless_slots = asyncio.Semaphore(config.browserless_scrape_concurrency)
        self._enrichment_slots = asyncio.Semaphore(config.global_enrichment_concurrency)

    # -- Lifecycle ----------------------------------------------------------
    def start(self) -> None:
        """Start the background dispatcher. Idempotent."""
        if self._dispatcher is None:
            self._dispatcher = asyncio.create_task(self._dispatch_loop())
            logger.info(
                "Search runner started.",
                extra={
                    "max_concurrent_jobs": self._config.max_concurrent_jobs,
                    "max_concurrent_jobs_per_owner": self._config.max_concurrent_jobs_per_owner,
                    "browser_scrapes": self._config.browser_scrape_concurrency,
                    "browserless_scrapes": self._config.browserless_scrape_concurrency,
                    "enrichment_budget": self._config.global_enrichment_concurrency,
                },
            )

    async def recover_interrupted(self) -> int:
        """Close out jobs a previous process left `PENDING`/`RUNNING`. Call before `start`.

        The run queue is in memory, so after a crash, an OOM kill or a restart those
        rows have no task behind them and would otherwise poll as "running" forever.
        A job that already found leads ends `PARTIAL` (its leads are stored and
        real); one that found none ends `FAILED` with `JOB_INTERRUPTED`.

        The count is the larger of the stored progress and the leads actually linked
        to the job: progress is flushed on a timer, so leads saved after the last
        tick would otherwise be listed by `/results` but missing from the count.

        Returns how many jobs this call actually closed; one another process closed
        or finished in the meantime is left as is and not counted.
        """
        try:
            stale = await self._job_repository.list_unfinished()
        except Exception:  # never block startup on this cleanup
            logger.exception("Could not read unfinished jobs; skipping recovery.")
            return 0
        now = self._clock()
        message = "Interrupted by a service restart."
        closed = 0
        for job in stale:
            # The job id goes through the correlation context, not `extra`: the
            # logging filter stamps `job_id` on every record and would overwrite it.
            with job_context(job.job_id):
                if await self._close_interrupted(job, now, message):
                    closed += 1
        if closed:
            logger.warning("Closed jobs interrupted by a restart.", extra={"count": closed})
        return closed

    async def _close_interrupted(self, job: SearchJob, now: datetime, message: str) -> bool:
        """Close one job a previous process left unfinished, unless it moved on since.

        Returns whether this call closed it: False when another process closed or
        finished the job first, or the write failed.
        """
        running = job if job.status is JobStatus.RUNNING else job.start(now)
        found = running.leads_found
        try:
            found = max(found, await self._job_lead_repository.count_for_job(job.job_id))
        except Exception:
            logger.exception("Could not count an interrupted job's leads.")
        if found > 0:
            final = running.complete_partial(now, leads_found=found, message=message)
        else:
            final = running.fail(
                now, error_code=ErrorCode.JOB_INTERRUPTED.value, error_message=message
            )
        try:
            # Conditional on the status read above: if the old process finished
            # (or started) the job in the meantime, its write stands.
            if not await self._job_repository.transition(final, expected=job.status):
                logger.warning(
                    "An interrupted job was already closed elsewhere; left as is.",
                    extra={"status": job.status.value},
                )
                return False
        except Exception:
            logger.exception("Could not close an interrupted job.")
            return False
        return True

    async def stop(self) -> None:
        """Stop the dispatcher and cancel every in-flight job. A shutdown hook.

        The dispatcher is stopped first so no new job can start while the running
        ones are being torn down. A cancelled job's row is left as it was (`RUNNING`)
        -- unchanged from the single-worker behaviour; shutdown is not a job outcome.
        """
        if self._dispatcher is None:
            return
        self._dispatcher.cancel()
        with suppress(asyncio.CancelledError):
            await self._dispatcher
        self._dispatcher = None
        running = [entry.task for entry in self._active.values()]
        for task in running:
            task.cancel()
        for task in running:
            with suppress(asyncio.CancelledError):
                await task
        self._active.clear()
        logger.info("Search runner stopped.", extra={"cancelled_jobs": len(running)})

    # -- Public API ---------------------------------------------------------
    async def submit(self, query: SearchQuery, *, owner_id: str = "local") -> SearchJob:
        """Persist a new PENDING job, enqueue it, and return it immediately.

        `owner_id` is the authenticated submitter; results/list/export are scoped by
        it (Milestone 6). It defaults to the anonymous ``"local"`` owner used when
        authentication is disabled.
        """
        job = SearchJob(
            job_id=uuid.uuid4().hex,
            query=query,
            status=JobStatus.PENDING,
            created_at=self._clock(),
            owner_id=owner_id,
        )
        await self._job_repository.create(job)
        self._enqueue(owner_id, job.job_id)
        with job_context(job.job_id):
            logger.info(
                "Search submitted.",
                extra={
                    "term": query.term,
                    "owner_id": owner_id,
                    "queued": self._queued_total(),
                },
            )
        return job

    async def cancel(self, job_id: str) -> SearchJob:
        """Request cancellation of a pending or running job.

        The actual CANCELLED transition is made by the runner (a queued job is
        skipped, a running one stops between leads), so this only records the
        intent and returns the job as it currently stands.
        """
        job = await self._job_repository.get(job_id)
        if job is None:
            raise JobNotFoundError(details={"job_id": job_id})
        if job.is_terminal:
            raise JobAlreadyFinishedError(details={"job_id": job_id, "status": job.status.value})
        self._cancelled.add(job_id)
        with job_context(job_id):
            logger.info("Cancellation requested.", extra={"status": job.status.value})
        return job

    # -- Scheduler ----------------------------------------------------------
    def _enqueue(self, owner_id: str, job_id: str) -> None:
        """Queue a job behind that owner's own jobs, giving the owner a turn."""
        queue = self._pending.get(owner_id)
        if queue is None:
            queue = deque()
            self._pending[owner_id] = queue
            self._owner_turns.append(owner_id)
        queue.append(job_id)
        self._work_ready.set()

    async def _dispatch_loop(self) -> None:
        """Start queued jobs whenever a slot frees, taking turns between owners."""
        while True:
            await self._work_ready.wait()
            self._work_ready.clear()
            self._dispatch_ready()

    def _dispatch_ready(self) -> None:
        """Fill every free slot with the next startable job, or stop trying."""
        while len(self._active) < self._config.max_concurrent_jobs:
            nxt = self._next_dispatchable()
            if nxt is None:
                return  # nothing queued, or every waiting owner is at its cap
            owner_id, job_id = nxt
            task = asyncio.create_task(self._run_job_guarded(job_id))
            self._active[job_id] = _ActiveJob(owner_id=owner_id, task=task)
            task.add_done_callback(partial(self._job_finished, job_id))
            with job_context(job_id):
                logger.debug(
                    "Job dispatched.",
                    extra={
                        "owner_id": owner_id,
                        "active": len(self._active),
                        "queued": self._queued_total(),
                    },
                )

    def _next_dispatchable(self) -> tuple[str, str] | None:
        """The next (owner, job) to start under round-robin, or None if none can.

        Scans the rotation at most once. An owner already at its own cap is passed
        over -- its turn is kept, not consumed, so it starts next when a slot frees.
        An owner with nothing queued leaves the rotation entirely.
        """
        for _ in range(len(self._owner_turns)):
            owner_id = self._owner_turns[0]
            queue = self._pending.get(owner_id)
            if not queue:
                self._forget_owner(owner_id)
                continue
            if self._active_for(owner_id) >= self._config.max_concurrent_jobs_per_owner:
                self._owner_turns.rotate(-1)
                continue
            job_id = queue.popleft()
            if queue:
                self._owner_turns.rotate(-1)  # still has work: back of the line
            else:
                self._forget_owner(owner_id)
            return owner_id, job_id
        return None

    def _forget_owner(self, owner_id: str) -> None:
        """Drop an owner with nothing queued from the rotation."""
        self._pending.pop(owner_id, None)
        with suppress(ValueError):
            self._owner_turns.remove(owner_id)

    def _active_for(self, owner_id: str) -> int:
        """How many of this owner's jobs are executing right now."""
        return sum(1 for entry in self._active.values() if entry.owner_id == owner_id)

    def _queued_total(self) -> int:
        """Jobs waiting across every owner -- for the log lines."""
        return sum(len(queue) for queue in self._pending.values())

    async def _run_job_guarded(self, job_id: str) -> None:
        """Run one job, containing its failure so the scheduler survives it."""
        try:
            await self._run_job(job_id)
        except asyncio.CancelledError:
            raise  # shutdown: the caller is waiting on this, never swallow it
        except Exception:  # a job blowing up must not stop the others
            with job_context(job_id):
                logger.exception("The job runner caught an unexpected error.")
        finally:
            self._cancelled.discard(job_id)

    def _job_finished(self, job_id: str, _task: asyncio.Task[None]) -> None:
        """Free the job's slot and wake the dispatcher (a task done-callback)."""
        self._active.pop(job_id, None)
        self._work_ready.set()

    async def _run_job(self, job_id: str) -> None:
        job = await self._job_repository.get(job_id)
        if job is None:
            with job_context(job_id):
                logger.warning("A queued job was not found; skipping.")
            return
        if job.is_terminal:
            return
        with job_context(job_id):
            # Both writes are conditional on the row still being PENDING: restart
            # recovery in another process may have closed it meanwhile, and a
            # start must never reopen a closed job.
            if job_id in self._cancelled:
                if await self._job_repository.transition(
                    job.cancel(self._clock()), expected=JobStatus.PENDING
                ):
                    logger.info("Job cancelled before it started.")
                else:
                    logger.warning(
                        "A job cancelled before it started was already closed elsewhere; "
                        "left as is."
                    )
                return
            job = job.start(self._clock())
            if not await self._job_repository.transition(job, expected=JobStatus.PENDING):
                logger.warning("The job was closed elsewhere before it started; skipping.")
                return
            logger.info(
                "Job started.", extra={"term": job.query.term, "max": job.query.max_results}
            )
            await self._execute(job)

    async def _execute(self, job: SearchJob) -> None:
        counter = _Counter()
        work_queue: asyncio.Queue[Lead] = asyncio.Queue(maxsize=self._config.enrichment_queue_size)
        workers = [
            asyncio.create_task(self._enrichment_worker(job.job_id, work_queue, counter))
            for _ in range(self._config.lead_enrichment_concurrency)
        ]
        ticker = asyncio.create_task(self._progress_ticker(job, counter))
        try:
            result = await self._produce(job, work_queue)
            await work_queue.join()  # let the workers drain everything already found
        finally:
            for worker in workers:
                worker.cancel()
            for worker in workers:
                with suppress(asyncio.CancelledError):
                    await worker
            ticker.cancel()
            with suppress(asyncio.CancelledError):
                await ticker
        await self._finalize(job, result, counter.value)

    async def _produce(self, job: SearchJob, work_queue: asyncio.Queue[Lead]) -> _RunResult:
        """Stream-scrape the job, feeding built leads to the enrichment workers.

        An expanding search (the default) grows outward across the nearest
        localities until it reaches the requested lead count, merging and
        deduplicating their leads into this one job; a non-expanding search scrapes
        only the one requested location (the explicit "just this spot" mode).
        """
        if job.query.expand:
            return await self._produce_expanding(job, work_queue)
        return await self._produce_single_area(job, work_queue)

    async def _produce_single_area(
        self, job: SearchJob, work_queue: asyncio.Queue[Lead]
    ) -> _RunResult:
        """Scrape the single requested location, mapping each outcome to a state."""
        # Every provider that failed, so a FAILED message can still name the
        # providers that were walled or unavailable next to the one it reports
        # (the side-panel hint of an unclaimed client scrape, say).
        failed: list[tuple[SourceType, AppError]] = []
        try:
            cancelled = await self._scrape_query_into(
                job, job.query, work_queue, seen=None, failed=failed
            )
        except NoResultsError:
            return _RunResult(JobStatus.COMPLETED)
        except _ProvidersPartlyFailed as exc:
            logger.warning("Some providers failed; finishing PARTIAL.", extra={"reason": str(exc)})
            return _RunResult(JobStatus.PARTIAL, message=str(exc))
        except _FAIL_WHEN_EMPTY as exc:
            # Reaching here means no provider delivered anything (a provider that
            # did would have raised `_ProvidersPartlyFailed`), so there is nothing
            # to keep: a revoked key or a wall on the first page is a failure. The
            # message is the runner's own: the wall's default text describes the
            # PARTIAL case and must not claim results were kept.
            logger.warning(
                "Scrape was blocked before any lead; failing.", extra={"reason": exc.code.value}
            )
            return _RunResult(
                JobStatus.FAILED,
                error_code=exc.code.value,
                error_message=(
                    f"The search was blocked before any lead was found: {exc.message}"
                    f"{_other_walls_note(failed, exc)}"
                ),
            )
        except ClientScrapeUnavailableError as exc:
            # "We stopped early, keep what we have". A client that
            # went away (its side panel was closed) is not a failure of the search
            # any more than an anti-bot wall is -- the leads already delivered are
            # real, and reporting FAILED would imply they are not.
            logger.warning(
                "Scrape stopped early; finishing PARTIAL.", extra={"reason": exc.code.value}
            )
            return _RunResult(JobStatus.PARTIAL, message=exc.message)
        except AppError as exc:
            logger.warning("Scrape failed.", extra={"code": exc.code.value, "reason": exc.message})
            return _RunResult(
                JobStatus.FAILED,
                error_code=exc.code.value,
                error_message=f"{exc.message}{_other_walls_note(failed, exc)}",
            )
        except Exception:  # an unexpected bug fails the job rather than hanging it
            logger.exception("Unexpected error during scrape.")
            return _RunResult(
                JobStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR.value,
                error_message="An unexpected error occurred during the search.",
            )
        if cancelled:
            return _RunResult(JobStatus.CANCELLED)
        return _RunResult(JobStatus.COMPLETED)

    async def _produce_expanding(
        self, job: SearchJob, work_queue: asyncio.Queue[Lead]
    ) -> _RunResult:
        """Grow a search outward until it reaches its requested lead count.

        The exact requested location is scraped first; then the sweep pulls the
        nearest not-yet-searched localities and scrapes them, deduplicating leads by
        fingerprint across every area, until it has `max_results` unique leads. This
        is the real fix for a single query's ~100-result ceiling: coverage is the
        union of many nearby areas, not one list.

        Coverage is *city-first*: Phase 1 exhausts the origin's own district
        (nearest-first within it); only if still short does Phase 2 spill into
        nearby districts/cities, out to `max_expansion_radius_km`. Both phases are
        bounded by a wall-clock budget and an absolute area ceiling, so the search
        always terminates; an area that errors or hits an anti-bot wall is skipped
        and the sweep goes on.

        Terminal state: COMPLETED if the target is met or every reachable area was
        searched cleanly; PARTIAL if a limit cut it short, or areas were skipped
        before the target was met; CANCELLED on request. A sweep that found no lead
        at all ends FAILED instead (`_failed_before_any_lead`) when no provider got
        through in any area and one of them failed or was walled (an unavailable
        client scrape alone stays PARTIAL), or when every provider was walled out by
        a CAPTCHA or a block -- the same outcome a single-area search would have.
        """
        query = job.query
        target = query.max_results
        country = _COUNTRY_BY_CODE.get(query.country_code)
        seen: set[Fingerprint] = set()
        searched: set[str] = set()
        stats = _SweepStats()
        started = self._monotonic()

        if job.job_id in self._cancelled:
            return _RunResult(JobStatus.CANCELLED)

        # The exact requested location first -- its own query, not an area anchor.
        origin_outcome = await self._scrape_area(job, query, work_queue, seen, stats, target)
        if origin_outcome is _AreaOutcome.CANCELLED:
            return _RunResult(JobStatus.CANCELLED)
        if origin_outcome is _AreaOutcome.BLOCKED:
            return self._expansion_result(len(seen), target, _Stop.BLOCKED, stats)

        origin = await self._resolve_origin(query, country)
        if origin is None:
            # No coordinate to expand from: the single origin scrape is all we can do.
            logger.info("No origin coordinate; finishing with the single-location scrape.")
            return self._expansion_result(len(seen), target, _Stop.EXHAUSTED, stats)

        logger.info(
            "Expanding a search outward.",
            extra={"district": origin.district, "state": origin.state, "target": target},
        )
        stop = _Stop.EXHAUSTED
        for same_district, radius in (
            (origin.district, None),  # Phase 1: the origin's own city, unbounded
            (None, self._config.max_expansion_radius_km),  # Phase 2: nearby cities
        ):
            if len(seen) >= target:
                stop = _Stop.TARGET_MET
                break
            stop = await self._sweep_phase(
                job,
                query,
                work_queue,
                seen=seen,
                searched=searched,
                stats=stats,
                origin=origin,
                same_district=same_district,
                max_radius_km=radius,
                country=country,
                started=started,
            )
            if stop is not _Stop.EXHAUSTED:
                break

        logger.info(
            "Expanding search finished.",
            extra={"found": len(seen), "areas": len(searched), "stop": stop.name},
        )
        return self._expansion_result(len(seen), target, stop, stats)

    async def _resolve_origin(self, query: SearchQuery, country: str | None) -> GeoPoint | None:
        """Resolve the search's geographic origin, or `None` if it cannot be placed."""
        try:
            return await self._location_repository.origin_of(query.location, country=country)
        except Exception:  # a catalogue read failing must not hang the job RUNNING
            logger.exception("Failed to resolve a search origin; expansion skipped.")
            return None

    async def _sweep_phase(
        self,
        job: SearchJob,
        query: SearchQuery,
        work_queue: asyncio.Queue[Lead],
        *,
        seen: set[Fingerprint],
        searched: set[str],
        stats: _SweepStats,
        origin: GeoPoint,
        same_district: str | None,
        max_radius_km: float | None,
        country: str | None,
        started: float,
    ) -> _Stop:
        """Scrape nearest-first localities for one phase until a stop condition.

        Pulls the next-nearest batch of not-yet-searched areas, scrapes each into
        the shared `seen` set, and stops on the target, an empty batch (this phase
        exhausted), a time/area limit, or cancellation.
        """
        target = query.max_results
        while len(seen) < target:
            limit_stop = self._limit_stop(job, searched, started)
            if limit_stop is not None:
                return limit_stop
            try:
                batch = await self._location_repository.nearest_areas(
                    origin,
                    limit=self._config.nearest_batch_size,
                    exclude=searched,
                    same_district=same_district,
                    max_radius_km=max_radius_km,
                    country=country,
                )
            except Exception:  # a catalogue read failing ends the phase, not the job
                logger.exception("Failed to read nearby areas; ending the phase.")
                return _Stop.EXHAUSTED
            if not batch:
                return _Stop.EXHAUSTED
            for area in batch:
                if len(seen) >= target:
                    return _Stop.TARGET_MET
                limit_stop = self._limit_stop(job, searched, started)
                if limit_stop is not None:
                    return limit_stop
                searched.add(area.key)
                # Each area keeps the full result count: nearby areas overlap, so
                # many results are duplicates already in `seen`. The sweep instead
                # stops the area's stream the moment the target is reached.
                area_query = replace(query, location=_area_term(area), expand=False)
                outcome = await self._scrape_area(job, area_query, work_queue, seen, stats, target)
                if outcome is _AreaOutcome.CANCELLED:
                    return _Stop.CANCELLED
                if outcome is _AreaOutcome.BLOCKED:
                    return _Stop.BLOCKED
        return _Stop.TARGET_MET

    def _limit_stop(self, job: SearchJob, searched: set[str], started: float) -> _Stop | None:
        """The stop reason if cancellation or a safety bound has been reached, else None."""
        if job.job_id in self._cancelled:
            return _Stop.CANCELLED
        if self._monotonic() - started >= self._config.max_area_time_budget_s:
            return _Stop.TIME_BUDGET
        if len(searched) >= self._config.max_expansion_areas:
            return _Stop.AREA_CAP
        return None

    async def _scrape_area(
        self,
        job: SearchJob,
        query: SearchQuery,
        work_queue: asyncio.Queue[Lead],
        seen: set[Fingerprint],
        stats: _SweepStats,
        target: int,
    ) -> _AreaOutcome:
        """Scrape one location, folding its unique leads into `seen`.

        An empty area still counts as covered, and a scrape error only skips that
        area (tallied in `stats`), so one bad locality never sinks the whole sweep.
        An anti-bot wall is different: it is per-IP, not per-area, so the provider
        that hit it sits out every later area (recorded in `stats.blocked`) while
        the other providers carry on. Only once every provider of the search is
        walled does the sweep stop (BLOCKED).
        """
        try:
            cancelled = await self._scrape_query_into(
                job, query, work_queue, seen=seen, target=target, sweep=stats
            )
        except NoResultsError:
            cancelled = False  # covered, just empty
        except AppError as exc:
            logger.warning(
                "Skipping an area after a scrape error.",
                extra={"area": query.location, "code": exc.code.value},
            )
            stats.skipped += 1
            return _AreaOutcome.SKIPPED
        except Exception:
            logger.exception(
                "Skipping an area after an unexpected error.", extra={"area": query.location}
            )
            stats.skipped += 1
            return _AreaOutcome.SKIPPED
        if cancelled:
            return _AreaOutcome.CANCELLED
        if all(provider in stats.blocked for provider in query.providers):
            return _AreaOutcome.BLOCKED
        return _AreaOutcome.SCRAPED

    def _expansion_result(
        self, found: int, target: int, stop: _Stop, stats: _SweepStats
    ) -> _RunResult:
        """Fold an expanding sweep's stop reason into a terminal job state.

        A met target wins over every stop reason but cancellation: whatever ended
        the sweep (no origin to expand from, a wall after the last lead), the user
        got what they asked for. A provider wall is mentioned on every path, so the
        reason is never lost. A sweep that found nothing fails the way a
        single-area search would (`_failed_before_any_lead`), whatever order its
        providers ran in.
        """
        if stop is _Stop.CANCELLED:
            return _RunResult(JobStatus.CANCELLED)
        if stop is _Stop.TARGET_MET or found >= target:
            note = (
                f"Search completed; some providers were blocked ({_blocked_summary(stats)})."
                if stats.blocked
                else None
            )
            return _RunResult(JobStatus.COMPLETED, message=note)
        if found == 0:
            failed = _failed_before_any_lead(stop, stats)
            if failed is not None:
                return failed
        if stop is _Stop.BLOCKED:
            return _RunResult(
                JobStatus.PARTIAL,
                message=(
                    f"Found {found} of {target} requested leads before the search was "
                    f"blocked ({_blocked_summary(stats)}); stopped early."
                ),
            )
        if stop in (_Stop.TIME_BUDGET, _Stop.AREA_CAP):
            reason = "time budget" if stop is _Stop.TIME_BUDGET else "area limit"
            walled = (
                f" Some providers were blocked ({_blocked_summary(stats)})."
                if stats.blocked
                else ""
            )
            return _RunResult(
                JobStatus.PARTIAL,
                message=(
                    f"Found {found} of {target} requested leads before the {reason} "
                    f"was reached; searched every nearby area it could in the time.{walled}"
                ),
            )
        # EXHAUSTED: every reachable area was searched. Clean -> COMPLETED (there
        # were simply no more businesses to find); with skips -> PARTIAL (coverage
        # was incomplete because some areas were blocked).
        if stats.blocked:
            return _RunResult(
                JobStatus.PARTIAL,
                message=(
                    f"Found {found} leads; some providers were blocked part-way "
                    f"({_blocked_summary(stats)}), so coverage is incomplete."
                ),
            )
        if stats.skipped or stats.provider_failures:
            return _RunResult(
                JobStatus.PARTIAL,
                message=(
                    f"Found {found} leads; {stats.skipped} localities were skipped and "
                    f"{stats.provider_failures} provider searches failed after errors or "
                    f"anti-bot blocks, so coverage is incomplete."
                ),
            )
        return _RunResult(JobStatus.COMPLETED)

    async def _scrape_query_into(
        self,
        job: SearchJob,
        query: SearchQuery,
        work_queue: asyncio.Queue[Lead],
        *,
        seen: set[Fingerprint] | None,
        target: int | None = None,
        sweep: _SweepStats | None = None,
        failed: list[tuple[SourceType, AppError]] | None = None,
    ) -> bool:
        """Scrape every provider for one query, enqueuing each newly-built lead.

        Returns True if cancellation was observed mid-scrape. When `seen` is given,
        leads are deduplicated by fingerprint across calls -- how a whole-city
        search avoids counting a business found in two adjacent areas twice.

        A single-area search (`sweep` None) also isolates providers: one provider's
        error (no results, a failed request, an anti-bot wall, an unexpected bug
        recorded as INTERNAL_ERROR) never stops the
        providers after it. If none got through, the error propagates for the
        caller to map (the error `_rank_errors` picks, else `NoResultsError`); if
        some did and others failed, `_ProvidersPartlyFailed` says which, so the job
        ends PARTIAL instead of hiding the gap. `failed`, when given, collects
        every provider error, for the caller's message.

        In an expanding sweep (`sweep` given) each provider is isolated instead: an
        anti-bot wall benches that provider for the rest of the sweep, and any other
        error (no results, a failed or rejected request, an unexpected bug recorded
        as INTERNAL_ERROR) only ends that provider's turn in this area -- the next
        provider still runs. Only when no provider got through is an error raised:
        a real failure if there was one (the area is skipped), else
        `NoResultsError` (the area is covered, just empty).
        """
        # Cancellation is checked before each provider and after each failure: a
        # cancel can surface as a provider error (the client broker aborting its
        # task), and must neither start the next provider -- possibly a billed
        # request -- nor be reported as that provider failing.
        if sweep is None:
            delivered = False
            no_results: NoResultsError | None = None
            errors: list[tuple[SourceType, AppError]] = []
            for provider in query.providers:
                if job.job_id in self._cancelled:
                    return True
                enqueued = _Counter()
                try:
                    cancelled = await self._stream_provider(
                        job,
                        self._scraper_registry.get(provider),
                        query,
                        work_queue,
                        seen=seen,
                        target=target,
                        enqueued=enqueued,
                    )
                except NoResultsError as exc:
                    if job.job_id in self._cancelled:
                        return True
                    no_results = exc
                    delivered = delivered or enqueued.value > 0
                    continue
                except AppError as exc:
                    if job.job_id in self._cancelled:
                        return True
                    logger.warning(
                        "A provider failed; trying the next one.",
                        extra={"provider": provider.value, "code": exc.code.value},
                    )
                    errors.append((provider, exc))
                    if failed is not None:
                        failed.append((provider, exc))
                    # Leads streamed before the failure are real and already queued.
                    delivered = delivered or enqueued.value > 0
                    continue
                except Exception:
                    # A bug in one provider is that provider's failure, like any
                    # other: the providers after it still run, leads it already
                    # queued still count, and the job's message keeps the others'
                    # notes (an unclaimed client scrape's side-panel hint).
                    if job.job_id in self._cancelled:
                        return True
                    logger.exception(
                        "A provider failed unexpectedly; trying the next one.",
                        extra={"provider": provider.value},
                    )
                    internal = AppError("An unexpected error occurred during the search.")
                    errors.append((provider, internal))
                    if failed is not None:
                        failed.append((provider, internal))
                    delivered = delivered or enqueued.value > 0
                    continue
                if cancelled:
                    return True
                delivered = True
            if errors and (delivered or no_results is not None):
                raise _ProvidersPartlyFailed(errors)
            if errors:
                # Nothing got through: raise the most telling error, whatever order
                # the providers ran in (see `_rank_errors`).
                raise _rank_errors(error for _, error in errors) or errors[0][1]
            if no_results is not None and not delivered:
                raise no_results
            return False

        succeeded = False
        empty: NoResultsError | None = None
        failures: list[AppError] = []
        for provider in query.providers:
            if job.job_id in self._cancelled:
                return True
            if provider in sweep.blocked:
                continue
            scraper = self._scraper_registry.get(provider)
            try:
                cancelled = await self._stream_provider(
                    job, scraper, query, work_queue, seen=seen, target=target
                )
            except _WALL_ERRORS as exc:
                if job.job_id in self._cancelled:
                    return True
                logger.warning(
                    "A provider was blocked while sweeping; it sits out the rest.",
                    extra={
                        "provider": provider.value,
                        "area": query.location,
                        "code": exc.code.value,
                    },
                )
                sweep.blocked[provider] = exc.message
                sweep.walls[provider] = exc
                continue
            except NoResultsError as exc:
                if job.job_id in self._cancelled:
                    return True
                empty = exc  # covered for this provider, just nothing there
                sweep.covered = True
                continue
            except AppError as exc:
                if job.job_id in self._cancelled:
                    return True
                logger.warning(
                    "A provider failed in this area; trying the next one.",
                    extra={
                        "provider": provider.value,
                        "area": query.location,
                        "code": exc.code.value,
                    },
                )
                failures.append(exc)
                if sweep.first_error is None:
                    sweep.first_error = _RecordedFailure(exc)
                continue
            except Exception:
                # A bug in one provider must not decide the area's outcome by
                # running first: like any other failure, it ends only its own turn.
                if job.job_id in self._cancelled:
                    return True
                logger.exception(
                    "A provider failed unexpectedly in this area; trying the next one.",
                    extra={"provider": provider.value, "area": query.location},
                )
                internal = AppError("An unexpected error occurred during the search.")
                failures.append(internal)
                if sweep.first_error is None:
                    # Recorded, not kept: `internal` gains a traceback once the area
                    # re-raises it, which would pin the area's frames for the job.
                    sweep.first_error = _RecordedFailure(internal)
                continue
            succeeded = True
            sweep.covered = True
            if cancelled is not None:
                return cancelled

        if failures and (succeeded or empty is not None):
            # Another provider covered the area; the failed search still left a gap.
            sweep.provider_failures += len(failures)
            return False
        if failures:
            raise failures[0]
        if not succeeded and empty is not None:
            raise empty
        return False

    async def _stream_provider(
        self,
        job: SearchJob,
        scraper: ScraperPort,
        query: SearchQuery,
        work_queue: asyncio.Queue[Lead],
        *,
        seen: set[Fingerprint] | None,
        target: int | None,
        enqueued: _Counter | None = None,
    ) -> bool | None:
        """Stream one provider into the queue.

        Returns True on cancellation, False once the sweep target is reached (stop
        every provider), or None when this provider simply ran out. `enqueued`,
        when given, counts the leads queued -- still readable if the stream raises.
        """
        # Held for this provider's stream only, then released before the next
        # provider -- so a job scraping [google_maps, open_street_map] does not
        # sit on the scarce browser slot while doing browser-free work. An
        # expanding sweep calls this once per locality, so two expanding jobs
        # interleave area by area instead of one waiting out the other's sweep.
        async with self._scrape_slot(scraper):
            stream = scraper.scrape(query, job_id=job.job_id)
            try:
                async for business in stream:
                    if job.job_id in self._cancelled:
                        return True
                    lead = self._build(business, query.country_code)
                    if lead is None:
                        continue
                    if seen is not None:
                        if lead.fingerprint in seen:
                            continue
                        seen.add(lead.fingerprint)
                    await work_queue.put(lead)
                    if enqueued is not None:
                        enqueued.increment()
                    if target is not None and seen is not None and len(seen) >= target:
                        # The sweep has what it asked for: stop this provider
                        # now rather than paginating the rest of the area.
                        return False
            finally:
                # Close the provider's stream deterministically so its browser
                # page is released now, not whenever the generator is collected.
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    await aclose()
        return None

    def _scrape_slot(self, scraper: ScraperPort) -> asyncio.Semaphore:
        """The concurrency pool this provider must hold a slot in while it streams.

        The provider declares its own kind (`requires_browser`), so adding a
        provider never touches the runner -- it only has to say what it costs.
        """
        return self._browser_slots if scraper.requires_browser else self._browserless_slots

    async def _enrichment_worker(
        self, job_id: str, work_queue: asyncio.Queue[Lead], counter: _Counter
    ) -> None:
        """Enrich, persist and link one lead at a time; a bad lead is skipped."""
        while True:
            lead = await work_queue.get()
            try:
                # The global slot covers the website fetch only: that is the part
                # that leaves the machine and multiplies across parallel jobs.
                async with self._enrichment_slots:
                    enriched = await self._enricher.enrich(lead)
                persisted = await self._lead_repository.upsert(enriched)
                if persisted.lead_id is not None:
                    await self._job_lead_repository.link(job_id, persisted.lead_id)
                counter.increment()
            except Exception:  # one lead's failure must not stop the others
                logger.exception("Failed to enrich/persist a lead; skipping it.")
            finally:
                work_queue.task_done()

    async def _progress_ticker(self, job: SearchJob, counter: _Counter) -> None:
        """The sole writer of the job row while RUNNING: flush the live count."""
        last = -1
        while True:
            await self._sleep(self._config.progress_interval_s)
            current = counter.value
            if current != last:
                last = current
                try:
                    # Conditional: if another process already closed this job (restart
                    # recovery during a rolling deploy), a tick must not reopen it.
                    await self._job_repository.update_progress(job.report_progress(current))
                except Exception:  # a transient write must not kill progress reporting
                    logger.exception("Progress update failed.")

    async def _finalize(self, job: SearchJob, result: _RunResult, count: int) -> None:
        now = self._clock()
        running = job.report_progress(count)  # fold the final count in before the transition
        if result.status is JobStatus.COMPLETED:
            final = running.complete(now, leads_found=count, message=result.message)
        elif result.status is JobStatus.PARTIAL:
            final = running.complete_partial(
                now, leads_found=count, message=result.message or "Search stopped early."
            )
        elif result.status is JobStatus.FAILED:
            final = running.fail(
                now,
                error_code=result.error_code or ErrorCode.INTERNAL_ERROR.value,
                error_message=result.error_message or "The search failed.",
            )
        else:  # CANCELLED
            final = running.cancel(now)
        # The terminal write must land: a job left RUNNING is polled forever. A
        # locked SQLite (busy past its timeout) is transient, so retry briefly.
        # It is conditional on the row still being RUNNING: if another process
        # already closed this job (restart recovery during a rolling deploy), that
        # outcome stands.
        for attempt in range(1, _FINALIZE_ATTEMPTS + 1):
            try:
                if not await self._job_repository.finish(final):
                    logger.warning(
                        "The job was already closed elsewhere; its final state was not written.",
                        extra={"status": final.status.value, "leads_found": count},
                    )
                    return
                break
            except Exception:
                if attempt == _FINALIZE_ATTEMPTS:
                    raise
                logger.warning(
                    "Writing the job's final state failed; retrying.",
                    extra={"attempt": attempt},
                    exc_info=True,
                )
                await self._sleep(attempt * 2.0)
        logger.info(
            "Job finished.",
            extra={"status": final.status.value, "leads_found": count},
        )

    def _build(self, business: RawBusiness, country_code: str | None = None) -> Lead | None:
        # The per-search country_code decides how a national phone parses into
        # E.164; it falls back to the configured default when a caller omits it.
        code = country_code or self._default_country_code
        try:
            return build_lead(business, default_country_code=code)
        except (InvalidFingerprintError, InvalidLeadError):
            # ``name`` is a reserved LogRecord attribute; using it as an extra key
            # makes logging raise, so the business name is logged as ``business``.
            logger.debug("Skipping an unbuildable business.", extra={"business": business.name})
            return None


def _rank_errors(errors: Iterable[AppError]) -> AppError | None:
    """The error that best explains a search that got nothing through, or None.

    Order-independent ranking, shared by single-area and expanding searches: a
    wall that fails an empty job (`_FAIL_WHEN_EMPTY` -- a CAPTCHA, a revoked key)
    first, then any non-wall failure, and only then a client scrape nobody ran
    (`ClientScrapeUnavailableError`), which on its own is not a failure.
    """
    wall: AppError | None = None
    failure: AppError | None = None
    unavailable: AppError | None = None
    for error in errors:
        if isinstance(error, _FAIL_WHEN_EMPTY):
            wall = wall or error
        elif isinstance(error, ClientScrapeUnavailableError):
            unavailable = unavailable or error
        else:
            failure = failure or error
    return wall or failure or unavailable


def _failed_before_any_lead(stop: _Stop, stats: _SweepStats) -> _RunResult | None:
    """The FAILED result for a sweep that found nothing, or None to finish otherwise.

    Mirrors a single-area search: when no provider got through in any area, the
    sweep fails with the error `_rank_errors` picks (a client scrape nobody ran
    alone stays PARTIAL). When some provider did get through, only a sweep that
    every provider was walled out of fails -- the existing wall rule.
    """
    if not stats.covered:
        recorded = [] if stats.first_error is None else [stats.first_error]
        ranked = _rank_errors([*stats.walls.values(), *recorded])
    elif stop is _Stop.BLOCKED:
        ranked = _rank_errors(stats.walls.values())
    else:
        return None
    if ranked is None or isinstance(ranked, ClientScrapeUnavailableError):
        return None
    if isinstance(ranked, _FAIL_WHEN_EMPTY):
        message = f"The search was blocked before any lead was found ({_blocked_summary(stats)})."
    else:
        message = f"The search failed before any lead was found: {ranked.message}"
        if stats.blocked:
            message += f" Some providers were blocked ({_blocked_summary(stats)})."
    return _RunResult(JobStatus.FAILED, error_code=ranked.code.value, error_message=message)


def _other_walls_note(failed: list[tuple[SourceType, AppError]], reported: AppError) -> str:
    """A note naming the walled or unavailable providers besides the one reported.

    A single-area FAILED message reports one error; without this, the hint another
    provider left (an unclaimed client scrape's "open the side panel") is lost.
    """
    others = [
        f"{provider.value}: {error.message}"
        for provider, error in failed
        if error is not reported and isinstance(error, _WALL_ERRORS)
    ]
    if not others:
        return ""
    return f" Some providers were blocked ({'; '.join(others)})."


def _blocked_summary(stats: _SweepStats) -> str:
    """The walled providers and their messages, for a job's final message."""
    if not stats.blocked:
        return "anti-bot wall"
    return "; ".join(f"{provider.value}: {message}" for provider, message in stats.blocked.items())
