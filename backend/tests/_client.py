"""Async ASGI test client.

Runs the application's lifespan and yields an `httpx.AsyncClient` bound to the
app **in the current event loop** -- the one pytest-asyncio is already running.

This replaces Starlette's synchronous `TestClient`, which drives the app from a
separate anyio *portal thread*. That portal is the reason the integration suite
was pathologically slow on Windows: tearing down a thread in which SQLAlchemy's
greenlet async bridge has run costs ~2.7s per test there (versus ~0.25s
elsewhere). Running everything in one loop removes the portal entirely, so the
suite is fast on every platform -- and it is a more faithful test, because it
exercises the app the way uvicorn does: a single event loop, no thread hop.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI


@asynccontextmanager
async def lifespan_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run `app`'s lifespan and yield an async client bound to it.

    `raise_app_exceptions=False` mirrors the old `TestClient(raise_server_
    exceptions=False)`: an unhandled error surfaces as the 500 the exception
    handlers produce, so the error-envelope tests can assert on the response
    body instead of catching an exception.
    """
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        yield client
