"""Client-executed scraping: the vocabulary shared by the server and the extension.

Milestone 7 moves the Google Maps fetch off the server and into the user's own
browser, so that a hosted deployment no longer sends every tenant's traffic from
one IP. The server still decides *what* to scrape; the extension only executes
one instruction at a time and reports what it saw.

That conversation needs exactly three pieces of vocabulary, and they live here --
in the domain, importing nothing but the standard library -- because both sides of
the protocol and the runner all depend on them:

* `ScrapeTask`  -- one unit of work handed to a client.
* `ScrapeOutcome` -- how the client says that unit ended.
* `ScrapeBatch` -- a chunk of what it found, delivered while it is still working.

Deliberately *not* here: how a task reaches the client (HTTP, in M7.2), how long a
client may hold one (configuration), and what the instructions mean (the
extension's problem). The domain describes the contract, not the transport.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.domain.entities import RawBusiness
from app.domain.enums import SourceType


class ScrapeOutcome(StrEnum):
    """How a client-executed scrape ended.

    These four are chosen to map cleanly onto outcomes the job runner already
    understands from server-side providers, so a client-executed scrape needs no
    new branches in the job state machine:

    * `OK` -- the client finished the instruction normally.
    * `NO_RESULTS` -- the page loaded and genuinely matched nothing (an empty
      search, not a failure).
    * `BLOCKED` -- an anti-bot wall the user could not get past. Note this is
      *rarer* than server-side: the scrape runs in a visible tab, so a CAPTCHA is
      usually solved by the user and never reaches us.
    * `ERROR` -- anything else went wrong on the client.
    """

    OK = "ok"
    NO_RESULTS = "no_results"
    BLOCKED = "blocked"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ScrapeTask:
    """One instruction for a client to execute.

    Attributes:
        task_id: Identity of this instruction. A client must quote it back, so a
            stale client (a reopened panel, a duplicated tab) cannot deliver
            results into a task that has already moved on.
        job_id: The search this belongs to. Every client call is scoped by it, so
            authorisation is checked against a job the caller already owns.
        source: Which provider the client is acting as -- what the resulting
            businesses will be attributed to.
        term: What to search for.
        location: Where to search. An expanding search issues one task per
            locality, so this is *not* necessarily the location the user typed.
        max_results: How many records this instruction should stop at.
        instructions: Opaque, provider-specific directions -- for Google Maps, the
            search URL template, the structural selectors and the field map.

            This mapping is the mechanism behind design decision **D4**: the
            extension ships the *algorithm* (scroll, read, report) while the
            *selectors* arrive from the server at run time. A Google redesign then
            stays a server-side change instead of an extension release waiting on
            Chrome Web Store review. It is deliberately untyped here because the
            domain must not learn what a CSS selector is; the provider that builds
            the task and the client that executes it share that knowledge.
    """

    task_id: str
    job_id: str
    source: SourceType
    term: str
    location: str
    max_results: int
    instructions: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ScrapeBatch:
    """A chunk of businesses delivered while a task is still running.

    Batched rather than posted whole at the end for the same reason `ScraperPort`
    streams: a client that stops halfway (the user closed the panel, the browser
    crashed) must leave behind everything it had already found. Losing a
    twenty-minute scrape because its last second failed is exactly what the
    streaming design exists to prevent.
    """

    task_id: str
    businesses: Sequence[RawBusiness]
