"""Request/response schemas for client-executed scraping (Milestone 7).

Every other schema in this package describes data **we** produced. These describe
data an outside caller produced, which changes what the schema is for: it stops
being documentation and becomes the boundary that keeps untrusted input out of the
pipeline.

Two rules therefore apply here and nowhere else in this package:

**Nothing unknown gets through.** Every model forbids extra fields, so a client
cannot smuggle attributes we never asked for into a record that is about to be
persisted. This is design decision D3 (client data is untrusted) and, since
2026-08-01, also Chrome Web Store policy: an extension may collect only what its
single declared purpose requires, so accepting arbitrary fields would be a policy
violation as well as a security one.

**Nothing is unbounded.** Every string has a length limit and every collection a
size limit, because "a business name" arriving as ten megabytes is a denial of
service, not a business name.

Note what is deliberately absent: `source`. A client does not get to say which
provider its records came from -- the server stamps that from the task it issued.
Otherwise a caller could attribute anything to any provider and poison
deduplication, whose strongest key is namespaced by exactly that field.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.client_scrape import ScrapeOutcome, ScrapeTask

# Bounds that are structural rather than tunable. The configurable limits
# (`client_scrape.max_batch_size`, `max_text_length`) are enforced in the handler,
# where the settings are available; these are the outer walls that hold even if an
# operator sets something silly.
_MAX_TEXT = 2000
_MAX_BATCH = 1000


class ClientBusiness(BaseModel):
    """One business a client scraped, before it becomes a `RawBusiness`.

    Mirrors the subset of `RawBusiness` a client can legitimately observe on a
    results page. `extra` is not accepted: it exists for provider-specific facts
    *we* choose to keep, and accepting it from outside would be an unbounded,
    undeclared collection channel.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=_MAX_TEXT)
    source_ref: str | None = Field(default=None, max_length=_MAX_TEXT)
    category: str | None = Field(default=None, max_length=_MAX_TEXT)
    raw_phone: str | None = Field(default=None, max_length=_MAX_TEXT)
    raw_website: str | None = Field(default=None, max_length=_MAX_TEXT)
    address: str | None = Field(default=None, max_length=_MAX_TEXT)
    city: str | None = Field(default=None, max_length=_MAX_TEXT)
    state: str | None = Field(default=None, max_length=_MAX_TEXT)
    postal_code: str | None = Field(default=None, max_length=_MAX_TEXT)
    country: str | None = Field(default=None, max_length=_MAX_TEXT)
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    rating: float | None = Field(default=None, ge=0.0, le=5.0)
    reviews_count: int | None = Field(default=None, ge=0)


class ScrapeBatchRequest(BaseModel):
    """A chunk of findings delivered while a task is still running."""

    model_config = ConfigDict(extra="forbid")

    businesses: list[ClientBusiness] = Field(max_length=_MAX_BATCH)


class ScrapeCompleteRequest(BaseModel):
    """The client's report of how a task ended."""

    model_config = ConfigDict(extra="forbid")

    outcome: ScrapeOutcome
    message: str = Field(default="", max_length=_MAX_TEXT)


class ScrapeTaskResponse(BaseModel):
    """One instruction handed to a client."""

    task_id: str
    job_id: str
    source: str
    term: str
    location: str
    max_results: int
    instructions: dict[str, Any] = Field(
        description=(
            "Provider-specific directions -- for Google Maps the search URL "
            "template, structural selectors and field map. Delivered by the server "
            "so a change to the target site's markup never requires an extension "
            "release (design decision D4)."
        )
    )

    @classmethod
    def from_domain(cls, task: ScrapeTask) -> ScrapeTaskResponse:
        return cls(
            task_id=task.task_id,
            job_id=task.job_id,
            source=task.source.value,
            term=task.term,
            location=task.location,
            max_results=task.max_results,
            instructions=dict(task.instructions),
        )
