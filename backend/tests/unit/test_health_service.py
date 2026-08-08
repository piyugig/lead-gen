"""Tests for the health aggregation logic.

The interesting behaviour is the reduction: a non-critical component failing must
degrade the system, not kill it, and a check that misbehaves must not take the
endpoint down with it. Both are tested against fake ports -- which is only
possible because `HealthService` depends on the interface, not the checks.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from app.core.config import Settings
from app.domain.entities import ComponentHealth
from app.domain.enums import HealthStatus
from app.domain.ports.health import HealthCheckPort
from app.modules.system.service import HealthService

pytestmark = pytest.mark.unit


class FakeCheck(HealthCheckPort):
    """A configurable health check standing in for a real component."""

    def __init__(
        self,
        name: str,
        status: HealthStatus,
        *,
        critical: bool = True,
        raises: bool = False,
        delay: float = 0.0,
    ) -> None:
        self._name = name
        self._status = status
        self._critical = critical
        self._raises = raises
        self._delay = delay

    @property
    def name(self) -> str:
        return self._name

    @property
    def critical(self) -> bool:
        return self._critical

    async def check(self) -> ComponentHealth:
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._raises:
            raise RuntimeError("this check is broken")
        return ComponentHealth(
            name=self._name,
            status=self._status,
            detail="fake",
            latency_ms=0.0,
        )


def build_service(
    settings: Settings,
    checks: list[HealthCheckPort],
    *,
    timeout: float = 5.0,
) -> HealthService:
    return HealthService(
        settings=settings,
        checks=checks,
        started_at=time.monotonic(),
        check_timeout_seconds=timeout,
    )


class TestAggregation:
    async def test_all_healthy_is_healthy(self, settings: Settings) -> None:
        service = build_service(
            settings,
            [
                FakeCheck("a", HealthStatus.HEALTHY),
                FakeCheck("b", HealthStatus.HEALTHY),
            ],
        )

        health = await service.check()

        assert health.status is HealthStatus.HEALTHY
        assert health.is_serving is True
        assert len(health.components) == 2

    async def test_a_failing_critical_component_makes_the_system_unhealthy(
        self, settings: Settings
    ) -> None:
        service = build_service(
            settings,
            [
                FakeCheck("database", HealthStatus.UNHEALTHY, critical=True),
                FakeCheck("filesystem", HealthStatus.HEALTHY),
            ],
        )

        health = await service.check()

        assert health.status is HealthStatus.UNHEALTHY
        assert health.is_serving is False

    async def test_a_failing_non_critical_component_only_degrades_the_system(
        self, settings: Settings
    ) -> None:
        # This is the rule that stops a broken export directory from making the
        # extension declare the whole backend dead.
        service = build_service(
            settings,
            [
                FakeCheck("export_storage", HealthStatus.UNHEALTHY, critical=False),
                FakeCheck("filesystem", HealthStatus.HEALTHY),
            ],
        )

        health = await service.check()

        assert health.status is HealthStatus.DEGRADED
        assert health.is_serving is True

    async def test_a_degraded_component_degrades_the_system(self, settings: Settings) -> None:
        service = build_service(
            settings,
            [
                FakeCheck("a", HealthStatus.DEGRADED),
                FakeCheck("b", HealthStatus.HEALTHY),
            ],
        )

        health = await service.check()

        assert health.status is HealthStatus.DEGRADED

    async def test_no_checks_is_healthy(self, settings: Settings) -> None:
        health = await build_service(settings, []).check()

        assert health.status is HealthStatus.HEALTHY
        assert health.components == ()


class TestResilience:
    async def test_a_check_that_raises_is_reported_not_propagated(self, settings: Settings) -> None:
        # A health check that throws would take down the endpoint whose entire
        # job is to report that something is broken.
        service = build_service(
            settings,
            [
                FakeCheck("broken", HealthStatus.HEALTHY, raises=True),
                FakeCheck("fine", HealthStatus.HEALTHY),
            ],
        )

        health = await service.check()

        assert health.status is HealthStatus.UNHEALTHY
        broken = next(c for c in health.components if c.name == "broken")
        assert broken.status is HealthStatus.UNHEALTHY
        assert "RuntimeError" in broken.detail

    async def test_checks_that_hang_hit_the_timeout(self, settings: Settings) -> None:
        service = build_service(
            settings,
            [FakeCheck("slow", HealthStatus.HEALTHY, delay=5.0)],
            timeout=0.05,
        )

        health = await service.check()

        assert health.status is HealthStatus.UNHEALTHY
        assert "did not complete" in health.components[0].detail

    async def test_checks_run_concurrently(self, settings: Settings) -> None:
        # Three 100ms checks must take ~100ms, not ~300ms.
        service = build_service(
            settings,
            [FakeCheck(f"c{i}", HealthStatus.HEALTHY, delay=0.1) for i in range(3)],
            timeout=2.0,
        )

        started = time.perf_counter()
        await service.check()
        elapsed = time.perf_counter() - started

        assert elapsed < 0.25


class TestReporting:
    async def test_the_report_carries_version_environment_and_uptime(
        self, settings: Settings
    ) -> None:
        service = build_service(settings, [FakeCheck("a", HealthStatus.HEALTHY)])

        health = await service.check()

        assert health.version == settings.app.version
        assert health.environment == settings.app.environment.value
        assert health.uptime_seconds >= 0.0
        assert health.checked_at.tzinfo is not None


class TestHealthStatusEnum:
    def test_worst_picks_the_most_severe(self) -> None:
        assert (
            HealthStatus.worst([HealthStatus.HEALTHY, HealthStatus.DEGRADED])
            is HealthStatus.DEGRADED
        )
        assert (
            HealthStatus.worst([HealthStatus.DEGRADED, HealthStatus.UNHEALTHY])
            is HealthStatus.UNHEALTHY
        )

    def test_worst_of_nothing_is_healthy(self) -> None:
        assert HealthStatus.worst([]) is HealthStatus.HEALTHY
