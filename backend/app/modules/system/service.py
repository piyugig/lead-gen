"""The health service: the use-case behind GET /api/v1/health.

It knows how to *aggregate* health, not how to *determine* it. The checks are
injected as a list of `HealthCheckPort`, so registering the database check in
Step 2 and the browser check in Step 3 requires no change here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from datetime import UTC, datetime

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.domain.entities import ComponentHealth, SystemHealth
from app.domain.enums import HealthStatus
from app.domain.ports.health import HealthCheckPort

logger = get_logger(__name__)


class HealthService:
    """Runs every registered health check and reduces the results to one verdict."""

    def __init__(
        self,
        settings: Settings,
        checks: Sequence[HealthCheckPort],
        *,
        started_at: float,
        check_timeout_seconds: float = 5.0,
    ) -> None:
        """
        Args:
            settings: Used only for the version and environment reported back.
            checks: The probes to run. Order is preserved in the response.
            started_at: `time.monotonic()` captured at process start. Monotonic,
                not wall-clock, so uptime stays correct across a clock change.
            check_timeout_seconds: Budget for the whole set of checks. A health
                endpoint that hangs is worse than one that reports a failure --
                the extension's polling would stall on it. Container liveness
                uses /health/live, so this budget only shapes readiness and the
                extension's view; a briefly busy SQLite must not read as "down".
        """
        self._settings = settings
        self._checks = tuple(checks)
        self._started_at = started_at
        self._check_timeout = check_timeout_seconds

    @property
    def uptime_seconds(self) -> float:
        return round(time.monotonic() - self._started_at, 3)

    async def check(self) -> SystemHealth:
        """Probe every component and aggregate the result.

        Checks run concurrently: a slow filesystem probe should not be added to
        a slow database probe.
        """
        results = await self._run_checks()
        status = self._aggregate(results)

        health = SystemHealth(
            status=status,
            version=self._settings.app.version,
            environment=self._settings.app.environment.value,
            uptime_seconds=self.uptime_seconds,
            checked_at=datetime.now(UTC),
            components=results,
        )

        if status is not HealthStatus.HEALTHY:
            logger.warning(
                "The health check reported a non-healthy system.",
                extra={
                    "system_status": status.value,
                    "failing_components": [
                        component.name
                        for component in results
                        if component.status is not HealthStatus.HEALTHY
                    ],
                },
            )

        return health

    async def _run_checks(self) -> tuple[ComponentHealth, ...]:
        if not self._checks:
            return ()

        async def guarded(check: HealthCheckPort) -> ComponentHealth:
            """Run one check, converting any misbehaviour into a reportable result.

            `HealthCheckPort.check` is contractually forbidden from raising, but a
            contract is not an enforcement mechanism. If a check breaks its
            promise, the endpoint must still answer.
            """
            try:
                return await check.check()
            except Exception as exc:  # a broken check must not break the endpoint
                logger.exception(
                    "A health check raised, which it must never do.",
                    extra={"component": check.name},
                )
                return ComponentHealth(
                    name=check.name,
                    status=HealthStatus.UNHEALTHY,
                    detail=f"The check itself failed: {type(exc).__name__}: {exc}",
                    latency_ms=0.0,
                )

        try:
            async with asyncio.timeout(self._check_timeout):
                return tuple(await asyncio.gather(*(guarded(check) for check in self._checks)))
        except TimeoutError:
            logger.error(
                "The health checks exceeded their time budget.",
                extra={"timeout_seconds": self._check_timeout},
            )
            return tuple(
                ComponentHealth(
                    name=check.name,
                    status=HealthStatus.UNHEALTHY,
                    detail=(
                        f"The check did not complete within {self._check_timeout:g}s. "
                        "The component is unresponsive."
                    ),
                    latency_ms=self._check_timeout * 1000,
                )
                for check in self._checks
            )

    def _aggregate(self, results: tuple[ComponentHealth, ...]) -> HealthStatus:
        """Reduce component statuses to a system status.

        A failing **critical** component makes the system UNHEALTHY. A failing
        non-critical one only DEGRADES it -- the service still works, just not
        completely.
        """
        critical_by_name = {check.name: check.critical for check in self._checks}
        effective: list[HealthStatus] = []

        for component in results:
            if component.status is HealthStatus.HEALTHY:
                effective.append(HealthStatus.HEALTHY)
                continue

            is_critical = critical_by_name.get(component.name, True)
            if component.status is HealthStatus.UNHEALTHY and not is_critical:
                # A non-critical component cannot take the whole system down.
                effective.append(HealthStatus.DEGRADED)
            else:
                effective.append(component.status)

        return HealthStatus.worst(effective)
