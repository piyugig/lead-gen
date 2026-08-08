"""Exception handlers: the single place where a failure becomes an HTTP response.

Because every handler emits the same `ErrorResponse` envelope, the Chrome
extension has exactly one error-handling path. And because the mapping from
error to status code lives here, the business logic can raise a domain error and
stay completely ignorant of HTTP.

Three handlers cover everything:

* `AppError`           -- an expected failure. Logged at WARNING (client's fault,
                          4xx) or ERROR (ours, 5xx), and reported faithfully.
* `RequestValidationError` -- FastAPI could not even parse the request. Rewritten
                          into our envelope so the client never sees FastAPI's
                          native format.
* `Exception`          -- a bug. Logged with a full traceback, and reported to the
                          client as a generic 500 carrying only the request id.
                          Internal details are never leaked to the caller, but the
                          request id lets a developer find the traceback instantly.
"""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import get_request_id
from app.core.exceptions import AppError, ErrorCode
from app.core.logging_config import get_logger
from app.schemas.common import ErrorDetail, ErrorResponse

logger = get_logger(__name__)


def _render(
    *,
    status_code: int,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict[str, object] | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            retryable=retryable,
            details=details,
            request_id=get_request_id(),
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json", exclude_none=True),
    )


async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
    """Render an expected domain failure."""
    log = logger.error if exc.http_status >= 500 else logger.warning
    log(
        "The request failed with a known application error.",
        extra={
            "error_code": exc.code.value,
            "http_status": exc.http_status,
            "path": request.url.path,
            "method": request.method,
            "error_details": exc.details,
        },
        # 5xx means *we* are at fault, so the traceback is worth keeping.
        exc_info=exc if exc.http_status >= 500 else None,
    )
    return _render(
        status_code=exc.http_status,
        code=exc.code.value,
        message=exc.message,
        retryable=exc.retryable,
        details=exc.details or None,
    )


async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Rewrite FastAPI's validation failure into our envelope.

    The field list is flattened into `details.fields` so the extension can
    highlight the offending input without parsing Pydantic's nested `loc` arrays.
    """
    fields = [
        {
            "field": ".".join(str(part) for part in error["loc"][1:]) or "body",
            "problem": error["msg"],
        }
        for error in exc.errors()
    ]
    logger.warning(
        "The request failed validation.",
        extra={"path": request.url.path, "method": request.method, "fields": fields},
    )
    return _render(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        code=ErrorCode.VALIDATION_ERROR.value,
        message="The submitted data is invalid.",
        details={"fields": fields},
    )


async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Render Starlette's own errors (404 on an unknown route, 405, ...).

    Without this, a typo'd URL would return Starlette's `{"detail": "Not Found"}`
    while every other failure returned our envelope -- and the extension would
    need two parsers.
    """
    code = (
        ErrorCode.NOT_FOUND.value
        if exc.status_code == status.HTTP_404_NOT_FOUND
        else ErrorCode.INTERNAL_ERROR.value
        if exc.status_code >= 500
        else ErrorCode.VALIDATION_ERROR.value
    )
    logger.warning(
        "The request was rejected by the HTTP layer.",
        extra={
            "path": request.url.path,
            "method": request.method,
            "http_status": exc.status_code,
        },
    )
    return _render(
        status_code=exc.status_code,
        code=code,
        message=str(exc.detail),
    )


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Render an unhandled exception -- which is, by definition, a bug.

    The client is told nothing but "something broke, here is the request id".
    Leaking a traceback to an untrusted caller is how a local tool becomes an
    information-disclosure vector.
    """
    logger.exception(
        "The request failed with an unhandled exception. This is a bug.",
        extra={
            "path": request.url.path,
            "method": request.method,
            "exception_type": type(exc).__name__,
        },
    )
    return _render(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code=ErrorCode.INTERNAL_ERROR.value,
        message=(
            "An unexpected error occurred. Quote the request id below when reporting "
            "this; it identifies the failure in the server log."
        ),
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Install every handler on the application."""
    app.add_exception_handler(AppError, handle_app_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, handle_validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, handle_unexpected_error)
    logger.debug("Exception handlers registered.")
