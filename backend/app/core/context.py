"""Request/job correlation context.

The scraping pipeline is asynchronous and multi-stage: an HTTP request spawns a
job, the job drives a scraper, the scraper feeds an enricher. Without a shared
correlation id, the log file is an unreadable interleaving of concurrent work.

These context variables are bound once (by the HTTP middleware, and later by the
job runner) and are then picked up automatically by the logging filter, so no
call site ever has to pass an id down through its arguments.

`contextvars` is asyncio-aware: each task inherits a copy of the context at
creation time, so a value bound in a request handler is visible inside the
coroutines it awaits, and concurrent requests never see each other's ids.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Final

_UNSET: Final[str] = "-"

_request_id: ContextVar[str] = ContextVar("request_id", default=_UNSET)
_job_id: ContextVar[str] = ContextVar("job_id", default=_UNSET)


def new_request_id() -> str:
    """Generate a fresh correlation id for an inbound request."""
    return uuid.uuid4().hex


def get_request_id() -> str:
    """Return the current request id, or "-" when running outside a request."""
    return _request_id.get()


def get_job_id() -> str:
    """Return the current job id, or "-" when running outside a job."""
    return _job_id.get()


def set_request_id(request_id: str) -> Token[str]:
    """Bind a request id to the current context. Returns a reset token."""
    return _request_id.set(request_id)


def set_job_id(job_id: str) -> Token[str]:
    """Bind a job id to the current context. Returns a reset token."""
    return _job_id.set(job_id)


def reset_request_id(token: Token[str]) -> None:
    """Restore the request id that was in effect before `set_request_id`."""
    _request_id.reset(token)


def reset_job_id(token: Token[str]) -> None:
    """Restore the job id that was in effect before `set_job_id`."""
    _job_id.reset(token)


@contextmanager
def request_context(request_id: str | None = None) -> Iterator[str]:
    """Bind a request id for the duration of the block.

    Args:
        request_id: An id supplied by the caller (e.g. an inbound `X-Request-ID`
            header). A new one is generated when omitted.

    Yields:
        The id that was bound.
    """
    resolved = request_id or new_request_id()
    token = set_request_id(resolved)
    try:
        yield resolved
    finally:
        reset_request_id(token)


@contextmanager
def job_context(job_id: str) -> Iterator[str]:
    """Bind a job id for the duration of the block.

    Used by the background job runner (Step 5) so that every log line emitted by
    a scrape -- across the scraper, parser, deduplicator and enricher -- carries
    the id of the job that caused it.
    """
    token = set_job_id(job_id)
    try:
        yield job_id
    finally:
        reset_job_id(token)
