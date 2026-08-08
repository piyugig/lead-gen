"""The application entry point.

Three responsibilities, in order:

1. **Bootstrap** -- load configuration, create the runtime directories, and set
   up logging. This happens before the app object exists, so that a
   misconfiguration produces one clear message instead of an obscure failure
   during a request.

2. **Compose** -- build the FastAPI app: middleware, exception handlers, CORS,
   routes. All wiring, no logic.

3. **Manage lifetimes** -- the `lifespan` hook builds the DI container on startup
   and tears it down on shutdown. This is where Step 2's database engine and
   Step 3's Playwright browser will be opened and closed, and having the hook in
   place now means those steps add a resource rather than restructure the app.

Run it with:

    python -m app.main                              (uses config/*.yaml)
    uvicorn app.main:app --reload                   (equivalent, uvicorn CLI)
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.errors import register_exception_handlers
from app.api.middleware import RequestContextMiddleware
from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.constants import REQUEST_ID_HEADER, RESPONSE_TIME_HEADER
from app.core.container import Container, build_container
from app.core.exceptions import ConfigurationError
from app.core.logging_config import get_logger, setup_logging

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Own the application's resources for the lifetime of the process.

    Everything before `yield` runs once, at startup. Everything after runs once,
    at shutdown -- including when startup itself failed, which is why the
    teardown is in a `finally`. A Playwright browser leaked by a crashed startup
    would keep a Chromium process alive after the server exits.
    """
    settings: Settings = app.state.settings
    container: Container = build_container(settings)
    app.state.container = container

    try:
        await container.startup()
        logger.info(
            "%s is ready on http://%s:%d",
            settings.app.name,
            settings.server.host,
            settings.server.port,
            extra={
                "version": settings.app.version,
                "environment": settings.app.environment.value,
                "docs_url": app.docs_url,
            },
        )
        yield
    except Exception:
        logger.exception("Startup failed. The application will not serve requests.")
        raise
    finally:
        logger.info("Shutdown requested. Releasing resources.")
        await container.shutdown()
        logger.info("%s has stopped.", settings.app.name)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application.

    A factory, not a module-level singleton, because the test suite needs to
    construct independent apps with different settings. The module-level `app`
    below exists only so `uvicorn app.main:app` has something to import.

    Args:
        settings: Injected by tests. Loaded from the config layers when omitted.
    """
    resolved = settings or get_settings()

    # Order matters: the directories must exist before the log handlers try to
    # open files inside them.
    resolved.ensure_directories()
    setup_logging(resolved)

    logger.debug(
        "Creating the application.",
        extra={
            "environment": resolved.app.environment.value,
            "debug": resolved.app.debug,
        },
    )

    # Interactive docs are a development convenience. In production they are an
    # unnecessary description of the attack surface, so they are switched off.
    docs_enabled = not resolved.app.is_production

    app = FastAPI(
        title=resolved.app.name,
        version=resolved.app.version,
        summary="Local lead scraping backend.",
        description=(
            "A local-first service that scrapes business leads from pluggable "
            "providers, enriches them with email addresses harvested from the "
            "business's own website, and stores them in a local SQLite database. "
            "Consumed by the Lead Generator Chrome extension."
        ),
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
    )

    # Available to the lifespan hook, which runs after this function returns.
    app.state.settings = resolved

    _register_middleware(app, resolved)
    register_exception_handlers(app)
    app.include_router(api_router)

    logger.debug(
        "Application created.",
        extra={"routes": len(app.routes), "docs_enabled": docs_enabled},
    )
    return app


def _register_middleware(app: FastAPI, settings: Settings) -> None:
    """Install the middleware stack.

    Starlette applies middleware in reverse registration order, so the one added
    *last* is outermost. `RequestContextMiddleware` is registered last on purpose:
    it must be the first thing to see an inbound request (to bind the correlation
    id before anything else can log) and the last to see the outbound response
    (to stamp the timing header).
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.server.cors_origins,
        allow_origin_regex=settings.server.cors_origin_regex,
        allow_credentials=False,  # no cookies, no auth: nothing to protect against CSRF
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", REQUEST_ID_HEADER],
        # Without this, the extension's JavaScript cannot read the correlation id
        # off the response, and users cannot report the id of a failing request.
        expose_headers=[REQUEST_ID_HEADER, RESPONSE_TIME_HEADER],
        max_age=600,
    )

    app.add_middleware(RequestContextMiddleware, settings=settings)


def _loop_setup() -> Literal["auto", "none"]:
    """Choose uvicorn's event loop policy. On Windows this is a correctness fix.

    Playwright launches its driver with `asyncio.create_subprocess_exec`, which
    on Windows only works on the **Proactor** loop; the Selector loop raises
    `NotImplementedError`. Uvicorn, however, hands the server a *Selector* loop
    whenever it manages subprocesses itself -- which is exactly when `reload` is
    on (`Config.use_subprocess`, and the `not use_subprocess` branch in
    `uvicorn/loops/asyncio.py`). The result is that with `reload: true`, every
    scrape dies instantly inside Playwright's startup.

    `"none"` tells uvicorn to install no policy at all, so `asyncio.Runner`
    falls back to the interpreter default -- Proactor on Windows since 3.8.
    Reload keeps working; only the loop choice changes.

    Off Windows the conflict does not exist and `"auto"` is left alone, so a
    uvloop install is still picked up.
    """
    return "none" if sys.platform == "win32" else "auto"


def run() -> None:
    """Start the development server. The console entry point.

    `log_config=None` is essential: it tells uvicorn to keep its hands off the
    logging configuration, so our formatters, correlation filter and log files
    apply to uvicorn's own output too.

    `loop=` is a Windows correctness fix, not a preference -- see `_loop_setup`.
    """
    import uvicorn  # imported here so that importing app.main stays cheap

    try:
        settings = get_settings()
    except ConfigurationError as exc:
        # Logging is not configured yet, so the error goes straight to stderr.
        # A config failure that printed nothing would be maddening to diagnose.
        print(f"\n  Configuration error: {exc.message}\n", file=sys.stderr)
        if exc.details:
            for key, value in exc.details.items():
                print(f"    {key}: {value}", file=sys.stderr)
        print(file=sys.stderr)
        raise SystemExit(1) from exc

    uvicorn.run(
        "app.main:app",
        host=settings.server.host,
        port=settings.server.port,
        reload=settings.server.reload,
        loop=_loop_setup(),
        log_config=None,
        access_log=False,  # RequestContextMiddleware already logs every request
        timeout_graceful_shutdown=int(settings.server.graceful_shutdown_timeout),
    )


# The ASGI application object uvicorn imports when given "app.main:app".
app: FastAPI = create_app()


if __name__ == "__main__":
    run()
