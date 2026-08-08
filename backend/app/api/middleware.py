"""HTTP middleware.

`RequestContextMiddleware` is the piece that makes the log file navigable. It
assigns every request a correlation id, binds it to the async context so that
every log line emitted anywhere downstream carries it automatically, echoes it
back in a response header, and records one structured line per request with its
duration.

When a scrape misbehaves, the user reports the request id from the error toast
and one grep over `app.log` produces every line that request produced --
including lines emitted deep inside the scraper.

Written as a **pure ASGI middleware** rather than a `BaseHTTPMiddleware`
subclass. Two concrete reasons:

* `BaseHTTPMiddleware` runs the downstream app in a separate task, which makes
  context propagation subtle and adds an unnecessary queue per request.
* We need the correlation id to still be bound when Starlette's outermost
  error handler renders a 500. A middleware that unbinds it on the way out
  would strip the request id from exactly the response that needs it most.
"""

from __future__ import annotations

import time

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.constants import REQUEST_ID_HEADER, RESPONSE_TIME_HEADER
from app.core.context import new_request_id, set_request_id
from app.core.logging_config import get_logger

logger = get_logger(__name__)


class RequestContextMiddleware:
    """Binds a correlation id to each request and logs its outcome."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self._app = app
        self._log_requests = settings.logging.log_requests
        # The extension polls /health continuously. Logging every poll would bury
        # the lines that matter under a wall of noise.
        self._quiet_paths = frozenset(settings.logging.quiet_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Lifespan and websocket scopes have no request to correlate.
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        # Honour a client-supplied id so a trace can be followed from the
        # extension into the backend; otherwise mint one.
        incoming = headers.get(REQUEST_ID_HEADER, "").strip()
        request_id = incoming or new_request_id()

        # Bound, never reset. ASGI gives each request its own task context, so
        # the binding cannot leak between concurrent requests, and leaving it in
        # place means the id is still available to the exception handlers that
        # run above this middleware.
        set_request_id(request_id)

        method: str = scope.get("method", "-")
        path: str = scope.get("path", "-")
        query: str = scope.get("query_string", b"").decode("latin-1")
        should_log = self._log_requests and path not in self._quiet_paths

        started = time.perf_counter()

        async def send_with_context(message: Message) -> None:
            if message["type"] == "http.response.start":
                duration_ms = (time.perf_counter() - started) * 1000
                response_headers = MutableHeaders(scope=message)
                response_headers[REQUEST_ID_HEADER] = request_id
                response_headers[RESPONSE_TIME_HEADER] = f"{duration_ms:.2f}"

                if should_log:
                    status_code = int(message["status"])
                    log = logger.warning if status_code >= 400 else logger.info
                    log(
                        "Request completed.",
                        extra={
                            "method": method,
                            "path": path,
                            "status_code": status_code,
                            "duration_ms": round(duration_ms, 2),
                        },
                    )
            await send(message)

        if should_log:
            client = scope.get("client")
            logger.info(
                "Request received.",
                extra={
                    "method": method,
                    "path": path,
                    "query": query or None,
                    "client": client[0] if client else None,
                },
            )

        try:
            await self._app(scope, receive, send_with_context)
        except Exception:
            # The exception handlers turn this into a 500 response, but the
            # timing record still owes the log a "this request died" line --
            # otherwise a crashed request simply vanishes from the timings.
            logger.error(
                "Request failed with an unhandled exception.",
                extra={
                    "method": method,
                    "path": path,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
            raise
