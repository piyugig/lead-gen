"""Concrete health checks.

These are real probes, not stubs. `FilesystemHealthCheck` genuinely writes a
file and deletes it, because "the directory exists" and "I can write to it" are
different claims -- and it is the second one that a scrape depends on.

Each check is an adapter implementing `HealthCheckPort` and is registered with
the `HealthService` by the DI container.
"""

from __future__ import annotations

import asyncio
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.domain.entities import ComponentHealth
from app.domain.enums import HealthStatus
from app.domain.ports.health import HealthCheckPort

logger = get_logger(__name__)


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)


def _probe_directory(directory: Path) -> str | None:
    """Verify a directory exists and accepts writes.

    Returns:
        `None` when the directory is usable, otherwise a human-readable
        explanation of the problem.

    This is blocking I/O and is always called through `asyncio.to_thread`, so a
    hung network drive slows the health check instead of stalling the event loop
    and every concurrent request with it.
    """
    if not directory.exists():
        return f"'{directory}' does not exist"
    if not directory.is_dir():
        return f"'{directory}' exists but is not a directory"

    probe = directory / f".healthcheck-{uuid.uuid4().hex}.tmp"
    try:
        probe.write_bytes(b"ok")
    except OSError as exc:
        return f"'{directory}' is not writable: {exc.strerror or exc}"
    finally:
        # Never leave a probe file behind, even if the write partially succeeded.
        try:
            probe.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "Could not remove the health-check probe file.",
                extra={"path": str(probe), "reason": str(exc)},
            )
    return None


class ConfigurationHealthCheck(HealthCheckPort):
    """Confirms the configuration loaded and is internally coherent.

    If this check is running at all, the configuration parsed -- a bad config
    raises `ConfigurationError` during startup and the process never reaches
    here. Its value is therefore in *reporting*: it tells the operator which
    environment, which log level and which database the running process actually
    resolved, which is the first question you ask when something behaves
    unexpectedly.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def name(self) -> str:
        return "configuration"

    async def check(self) -> ComponentHealth:
        started = time.perf_counter()
        settings = self._settings

        return ComponentHealth(
            name=self.name,
            status=HealthStatus.HEALTHY,
            detail=f"Configuration loaded for the '{settings.app.environment.value}' environment.",
            latency_ms=_elapsed_ms(started),
            metadata={
                "environment": settings.app.environment.value,
                "debug": str(settings.app.debug).lower(),
                "log_level": settings.logging.level.value,
                "database_backend": settings.database.url.split(":", 1)[0],
                "data_dir": str(settings.paths.data_dir),
            },
        )


class FilesystemHealthCheck(HealthCheckPort):
    """Confirms the data and log directories exist and are writable.

    Critical: without a writable data directory there is nowhere to put the
    SQLite database, so no lead can be saved and the service cannot do its job.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def name(self) -> str:
        return "filesystem"

    @property
    def critical(self) -> bool:
        return True

    async def check(self) -> ComponentHealth:
        started = time.perf_counter()
        paths = {
            "data_dir": self._settings.paths.data_dir,
            "log_dir": self._settings.paths.log_dir,
        }

        try:
            problems = await asyncio.gather(
                *(asyncio.to_thread(_probe_directory, path) for path in paths.values())
            )
        except Exception as exc:  # a health check must never propagate; see HealthCheckPort
            logger.exception("The filesystem health check failed unexpectedly.")
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.UNHEALTHY,
                detail=f"The filesystem could not be probed: {exc}",
                latency_ms=_elapsed_ms(started),
                metadata={key: str(value) for key, value in paths.items()},
            )

        failures = [problem for problem in problems if problem is not None]
        metadata = {key: str(value) for key, value in paths.items()}

        if failures:
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.UNHEALTHY,
                detail="; ".join(failures),
                latency_ms=_elapsed_ms(started),
                metadata=metadata,
            )

        return ComponentHealth(
            name=self.name,
            status=HealthStatus.HEALTHY,
            detail="The data and log directories exist and are writable.",
            latency_ms=_elapsed_ms(started),
            metadata=metadata,
        )


class ExportDirectoryHealthCheck(HealthCheckPort):
    """Confirms the export directory is writable.

    Deliberately **non-critical**. If exports are broken, scraping and results
    still work; the user should see an amber warning, not be locked out of a
    service that is 90% functional. This is the check that demonstrates why
    HealthStatus has three states instead of two.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def name(self) -> str:
        return "export_storage"

    @property
    def critical(self) -> bool:
        return False

    async def check(self) -> ComponentHealth:
        started = time.perf_counter()
        directory = self._settings.paths.export_dir

        try:
            problem = await asyncio.to_thread(_probe_directory, directory)
        except Exception as exc:  # a health check must never propagate; see HealthCheckPort
            logger.exception("The export-directory health check failed unexpectedly.")
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.DEGRADED,
                detail=f"The export directory could not be probed: {exc}",
                latency_ms=_elapsed_ms(started),
                metadata={"export_dir": str(directory)},
            )

        metadata = {"export_dir": str(directory), "free_bytes": str(_free_bytes(directory))}

        if problem is not None:
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.DEGRADED,
                detail=f"CSV export will fail: {problem}",
                latency_ms=_elapsed_ms(started),
                metadata=metadata,
            )

        return ComponentHealth(
            name=self.name,
            status=HealthStatus.HEALTHY,
            detail="The export directory exists and is writable.",
            latency_ms=_elapsed_ms(started),
            metadata=metadata,
        )


class DatabaseHealthCheck(HealthCheckPort):
    """Confirms the database is reachable and answering queries.

    Critical: the database is where every lead is stored, so if it is down the
    service cannot do its job and the system is `UNHEALTHY`, not merely degraded.

    It depends on an injected `probe` coroutine (wired to `Database.ping`) rather
    than on the engine itself, so this module -- and the whole `modules` layer --
    stays free of SQLAlchemy. The check measures latency and translates any
    failure into a reportable result; it never lets an exception escape.
    """

    def __init__(self, settings: Settings, probe: Callable[[], Awaitable[None]]) -> None:
        self._settings = settings
        self._probe = probe

    @property
    def name(self) -> str:
        return "database"

    @property
    def critical(self) -> bool:
        return True

    async def check(self) -> ComponentHealth:
        started = time.perf_counter()
        sqlite_file = self._settings.sqlite_file()
        metadata = {
            "backend": self._settings.database.url.split(":", 1)[0],
            "sqlite_file": str(sqlite_file) if sqlite_file is not None else "in-memory",
        }

        try:
            await self._probe()
        except Exception as exc:  # a health check must never propagate; see HealthCheckPort
            logger.exception("The database health check failed.")
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.UNHEALTHY,
                detail=f"The database did not respond: {type(exc).__name__}: {exc}",
                latency_ms=_elapsed_ms(started),
                metadata=metadata,
            )

        return ComponentHealth(
            name=self.name,
            status=HealthStatus.HEALTHY,
            detail="The database is reachable and answering queries.",
            latency_ms=_elapsed_ms(started),
            metadata=metadata,
        )


class BrowserHealthCheck(HealthCheckPort):
    """Reports the state of the headless browser used for scraping.

    Deliberately **non-critical**. A dead browser stops new scrapes, but the
    service can still serve and export the leads already stored, so it degrades
    the system rather than declaring it dead.

    It reads a cheap, non-launching snapshot (injected, so this module stays free
    of Playwright): `idle` (not launched yet -- the lazy default) and `running`
    are healthy; `crashed` -- started but the process is gone -- is the only
    degraded state. A poll therefore never spawns Chromium.
    """

    def __init__(self, settings: Settings, snapshot: Callable[[], Mapping[str, str]]) -> None:
        self._settings = settings
        self._snapshot = snapshot

    @property
    def name(self) -> str:
        return "browser"

    @property
    def critical(self) -> bool:
        return False

    async def check(self) -> ComponentHealth:
        started = time.perf_counter()
        try:
            snapshot = self._snapshot()
        except Exception as exc:  # a health check must never propagate; see HealthCheckPort
            logger.exception("The browser health check failed unexpectedly.")
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.DEGRADED,
                detail=f"The browser state could not be read: {exc}",
                latency_ms=_elapsed_ms(started),
            )

        state = snapshot.get("state", "unknown")
        metadata = dict(snapshot)

        if state == "running":
            detail = "The browser is running."
        elif state == "idle":
            detail = "The browser is idle; it launches on the first scrape."
        else:
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.DEGRADED,
                detail=(
                    "The browser is not usable; new scrapes will fail. "
                    "If Chromium is missing, run 'playwright install chromium'."
                ),
                latency_ms=_elapsed_ms(started),
                metadata=metadata,
            )

        return ComponentHealth(
            name=self.name,
            status=HealthStatus.HEALTHY,
            detail=detail,
            latency_ms=_elapsed_ms(started),
            metadata=metadata,
        )


def _free_bytes(directory: Path) -> int:
    """Free space on the volume holding `directory`, or -1 if it cannot be read.

    Exports of a large scrape can run to tens of megabytes; surfacing free space
    turns "the export silently produced a truncated file" into a visible warning.
    """
    try:
        return shutil.disk_usage(directory).free
    except OSError:
        return -1
