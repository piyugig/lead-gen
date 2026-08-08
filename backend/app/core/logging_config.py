"""The logging system.

Three requirements shape this module:

1. **Correlation.** A scrape is a chain of async stages. A log line is useless
   unless you can tell which job produced it, so every record is stamped with
   the current `request_id` / `job_id` from `app.core.context` -- automatically,
   via a filter, so no call site has to remember.

2. **Two audiences.** A developer watching the terminal wants short, coloured,
   readable lines. A developer diagnosing a failed scrape three days later wants
   structured JSON they can filter. So console and file have independent
   formatters, both configurable.

3. **One pipeline.** Uvicorn ships its own handlers. Left alone, half the output
   is formatted our way and half is not, and none of uvicorn's lines reach the
   log file. We take ownership of its loggers so that everything the process
   emits flows through the same handlers.

Every module obtains its logger with `get_logger(__name__)` and never configures
anything itself.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from app.core.config import LogFormat, Settings
from app.core.constants import LOGGER_NAMESPACE, MANAGED_LOGGERS
from app.core.context import get_job_id, get_request_id
from app.core.exceptions import AppError, ConfigurationError

# Attributes present on every LogRecord. Anything *not* in this set was passed
# by the caller via `extra=` and is therefore worth emitting as structured data.
_RESERVED_RECORD_ATTRS: Final[frozenset[str]] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
        # Injected by CorrelationFilter below.
        "request_id",
        "job_id",
    }
)

_ANSI: Final[dict[str, str]] = {
    "DEBUG": "\x1b[36m",  # cyan
    "INFO": "\x1b[32m",  # green
    "WARNING": "\x1b[33m",  # yellow
    "ERROR": "\x1b[31m",  # red
    "CRITICAL": "\x1b[1;41m",  # bold, red background
}
_ANSI_RESET: Final[str] = "\x1b[0m"
_ANSI_DIM: Final[str] = "\x1b[2m"

_configured: bool = False


class CorrelationFilter(logging.Filter):
    """Stamps every record with the ambient request and job ids."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        record.job_id = get_job_id()
        return True


class JsonFormatter(logging.Formatter):
    """Renders a record as a single-line JSON object.

    Used for the log files. Structured output is what makes "show me every
    PARSE_ERROR from yesterday's Jaipur run" a one-liner instead of an
    archaeology project.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
            "job_id": getattr(record, "job_id", "-"),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }

        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _RESERVED_RECORD_ATTRS and not key.startswith("_")
        }
        if extras:
            payload["context"] = extras

        if record.exc_info:
            exc_type, exc_value, _ = record.exc_info
            payload["exception"] = {
                "type": exc_type.__name__ if exc_type else "UnknownError",
                "message": str(exc_value) if exc_value else "",
                "traceback": self.formatException(record.exc_info),
            }
            # Our own errors carry structured context worth promoting.
            if isinstance(exc_value, AppError):
                payload["exception"]["code"] = exc_value.code.value
                if exc_value.details:
                    payload["exception"]["details"] = exc_value.details

        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


class ConsoleFormatter(logging.Formatter):
    """Renders a record as a short, optionally coloured, human-readable line.

    Format:  HH:MM:SS  LEVEL     logger.name  [request_id]  message  {context}
    """

    def __init__(self, *, use_color: bool) -> None:
        super().__init__()
        self._use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).astimezone().strftime("%H:%M:%S")
        level = record.levelname
        logger_name = record.name

        correlation = getattr(record, "request_id", "-")
        if correlation == "-":
            correlation = getattr(record, "job_id", "-")
        # Eight characters is enough to correlate by eye without eating the line.
        correlation_short = correlation[:8] if correlation != "-" else "--------"

        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _RESERVED_RECORD_ATTRS and not key.startswith("_")
        }
        context = ""
        if extras:
            rendered = " ".join(f"{key}={value!r}" for key, value in sorted(extras.items()))
            context = f"  {_dim(rendered, self._use_color)}"

        level_rendered = f"{level:<8}"
        if self._use_color:
            level_rendered = f"{_ANSI.get(level, '')}{level_rendered}{_ANSI_RESET}"

        line = (
            f"{_dim(timestamp, self._use_color)} "
            f"{level_rendered} "
            f"{_dim(f'{logger_name}', self._use_color)} "
            f"{_dim(f'[{correlation_short}]', self._use_color)} "
            f"{record.getMessage()}"
            f"{context}"
        )

        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        if record.stack_info:
            line = f"{line}\n{self.formatStack(record.stack_info)}"
        return line


def _dim(text: str, use_color: bool) -> str:
    return f"{_ANSI_DIM}{text}{_ANSI_RESET}" if use_color else text


def _build_formatter(fmt: LogFormat, *, use_color: bool) -> logging.Formatter:
    if fmt is LogFormat.JSON:
        return JsonFormatter()
    return ConsoleFormatter(use_color=use_color)


def _build_console_handler(settings: Settings) -> logging.Handler:
    handler = logging.StreamHandler(stream=sys.stdout)
    # Colour only when a human is actually watching a terminal.
    use_color = settings.logging.color and sys.stdout.isatty()
    handler.setFormatter(_build_formatter(settings.logging.console_format, use_color=use_color))
    handler.setLevel(settings.logging.level.value)
    return handler


def _build_file_handler(
    path: Path,
    settings: Settings,
    *,
    level: int,
) -> logging.Handler:
    try:
        handler = logging.handlers.RotatingFileHandler(
            filename=path,
            maxBytes=settings.logging.max_bytes,
            backupCount=settings.logging.backup_count,
            encoding="utf-8",
            delay=True,  # do not create the file until something is actually logged
        )
    except OSError as exc:
        raise ConfigurationError(
            f"Could not open the log file for writing: {path}",
            details={"path": str(path), "reason": str(exc)},
            cause=exc,
        ) from exc

    handler.setFormatter(_build_formatter(settings.logging.file_format, use_color=False))
    handler.setLevel(level)
    return handler


def _adopt_third_party_loggers(level: int) -> None:
    """Route uvicorn's output through our handlers instead of its own.

    Uvicorn installs handlers on its loggers and disables propagation. We strip
    those handlers and re-enable propagation, so its records travel up to the
    root logger and get our formatting, our correlation ids, and our log files.
    """
    for name in MANAGED_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(level)


def setup_logging(settings: Settings) -> None:
    """Configure the process-wide logging pipeline. Safe to call more than once.

    Must run *after* `settings.ensure_directories()`, because the file handlers
    need `data/logs/` to exist.
    """
    global _configured

    level = logging.getLevelNamesMapping()[settings.logging.level.value]

    root = logging.getLogger()
    root.setLevel(level)
    # Rebuild from scratch on every call so that a reconfiguration (or a test
    # that reloads settings) never stacks duplicate handlers.
    for existing in list(root.handlers):
        root.removeHandler(existing)
        existing.close()

    correlation_filter = CorrelationFilter()
    handlers: list[logging.Handler] = []

    if settings.logging.console_enabled:
        handlers.append(_build_console_handler(settings))

    if settings.logging.file_enabled:
        # app.log: everything at the configured level.
        handlers.append(_build_file_handler(settings.app_log_path, settings, level=level))
        # error.log: errors only, so a failure is never buried under debug noise.
        handlers.append(_build_file_handler(settings.error_log_path, settings, level=logging.ERROR))

    for handler in handlers:
        handler.addFilter(correlation_filter)
        root.addHandler(handler)

    _adopt_third_party_loggers(level)

    # The application's own namespace honours the configured level; noisy
    # third-party libraries are pinned to WARNING unless we are debugging.
    logging.getLogger(LOGGER_NAMESPACE).setLevel(level)
    for noisy in ("asyncio", "watchfiles", "multipart"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))

    _configured = True


def is_configured() -> bool:
    """Whether `setup_logging` has run in this process."""
    return _configured


def get_logger(name: str) -> logging.Logger:
    """Return the logger a module should use.

    Args:
        name: Always pass `__name__`. Module paths already start with "app.",
            which places them inside our namespace automatically.
    """
    return logging.getLogger(name)
