"""The result collector: rendered snapshots -> a clean stream of businesses.

This is the provider-agnostic heart of the scraping application. It sits between
the browser engine (which yields `PageSnapshot`s of rendered HTML) and a
provider, and it owns the three concerns every provider shares, so no provider
reimplements them:

* **Parse** each snapshot with the provider's own parse function (the only
  provider-specific thing it is given).
* **Deduplicate** across the whole scrape by fingerprint, using the same
  fingerprint strategy the repository stores on, so an in-scrape duplicate and a
  cross-run duplicate are judged identically.
* **Cap** the stream at `max_results` and stop -- which, because it is an async
  generator, tears the browser pagination down promptly the moment enough leads
  are in hand.

It **streams** (`AsyncIterator[RawBusiness]`): a record is yielded the instant it
survives dedup, so a mid-scroll CAPTCHA that interrupts the snapshot source still
leaves every already-yielded record with its consumer -- the PARTIAL-results
guarantee, upheld here rather than in every provider.

The fingerprint function is injected, not built here: *which* region code turns a
national phone into E.164 is configuration, and keeping it out of the collector
leaves this class free of any phone/region detail. It knows only "this callable
gives me a stable identity, and raises `InvalidFingerprintError` for a record too
empty to have one" -- which it treats as "skip this record", never as a crash.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Callable

from app.core.logging_config import get_logger
from app.domain.entities import RawBusiness
from app.domain.errors import InvalidFingerprintError
from app.domain.navigation import PageSnapshot
from app.domain.value_objects import Fingerprint

logger = get_logger(__name__)

# Turn one snapshot's HTML into the records it contains. Bound by a provider to
# its own selectors; a structural failure (stale selectors) is signalled by
# raising `ParseError`, which the collector deliberately lets propagate.
type ParseSnapshot = Callable[[str], list[RawBusiness]]

# Compute a record's stable deduplication identity, or raise
# `InvalidFingerprintError` if the record carries nothing to identify it by.
type FingerprintFn = Callable[[RawBusiness], Fingerprint]


class ResultCollector:
    """Collect deduplicated, capped `RawBusiness` records from page snapshots.

    One collector is bound to one provider's parse function and used for one
    scrape; it is **not** reentrant, because `collect` keeps per-run state
    (the running count and the set of seen fingerprints) on the instance so the
    Step-5 job runner can read `count` while the stream is live.
    """

    def __init__(self, parse: ParseSnapshot, *, fingerprint: FingerprintFn) -> None:
        self._parse = parse
        self._fingerprint = fingerprint
        self._count = 0

    @property
    def count(self) -> int:
        """How many records have been yielded so far in the current `collect`.

        Exposed for the job runner to report progress cheaply, without the
        collector having to know anything about jobs.
        """
        return self._count

    async def collect(
        self,
        snapshots: AsyncIterator[PageSnapshot],
        *,
        limit: int,
    ) -> AsyncGenerator[RawBusiness]:
        """Stream up to `limit` deduplicated `RawBusiness` records.

        Args:
            snapshots: The engine's stream of rendered page snapshots.
            limit: The maximum number of records to yield (`max_results`). Once
                reached, the generator returns and the snapshot source is closed,
                which stops the browser paginating further.

        Yields:
            Each unique, identifiable `RawBusiness`, in the order parsed.

        Raises:
            ValueError: if `limit` is less than 1.
            ParseError: propagated from the parse function on a structural
                failure (the "selectors are stale" signal).

        Any error raised by the snapshot source (a CAPTCHA or block detected
        mid-stream) propagates unchanged *after* the records found before it have
        already been yielded -- the partial-results contract.
        """
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}.")

        self._count = 0
        seen: set[str] = set()
        try:
            async for snapshot in snapshots:
                businesses = self._parse(snapshot.html)
                new = duplicates = unidentifiable = 0
                for business in businesses:
                    identity = self._identify(business)
                    if identity is None:
                        unidentifiable += 1
                        continue
                    if identity in seen:
                        duplicates += 1
                        continue
                    seen.add(identity)
                    self._count += 1
                    new += 1
                    yield business
                    if self._count >= limit:
                        logger.debug(
                            "Result limit reached; stopping collection.",
                            extra={"limit": limit, "step": snapshot.step},
                        )
                        return
                logger.debug(
                    "Snapshot collected.",
                    extra={
                        "step": snapshot.step,
                        "parsed": len(businesses),
                        "new": new,
                        "duplicates": duplicates,
                        "unidentifiable": unidentifiable,
                        "total": self._count,
                    },
                )
        finally:
            # Whether we stop at the limit, exhaust the source, or unwind on a
            # mid-stream error, close the snapshot source so the live browser
            # page and its pagination loop are torn down at once.
            await _aclose(snapshots)

    def _identify(self, business: RawBusiness) -> str | None:
        """The record's fingerprint value, or `None` if it has no usable identity."""
        try:
            return self._fingerprint(business).value
        except InvalidFingerprintError:
            logger.debug(
                "Skipping an unidentifiable record (no id, phone, or name/address).",
                extra={"source": business.source.value, "business_name": business.name},
            )
            return None


async def _aclose(snapshots: AsyncIterator[PageSnapshot]) -> None:
    """Close the snapshot source if it is a closeable async generator.

    An arbitrary `AsyncIterator` need not support `aclose`; an async *generator*
    (which is what the engine yields) does, and closing it promptly frees the
    browser page instead of waiting for garbage collection.
    """
    if isinstance(snapshots, AsyncGenerator):
        await snapshots.aclose()
