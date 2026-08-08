"""Tests for the browser health check.

The check maps a cheap browser-state snapshot onto a health verdict, and it must
do so without ever launching Chromium. The mapping is what matters: idle and
running are healthy, a crash degrades (but does not kill) the system, and a
snapshot that itself blows up is contained rather than propagated.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from app.core.config import Settings
from app.domain.enums import HealthStatus
from app.modules.system.checks import BrowserHealthCheck

pytestmark = pytest.mark.unit


def snapshot(state: str) -> Mapping[str, str]:
    return {"state": state, "headless": "true"}


class TestBrowserHealthCheck:
    async def test_idle_is_healthy(self, settings: Settings) -> None:
        check = BrowserHealthCheck(settings, lambda: snapshot("idle"))

        result = await check.check()

        assert result.status is HealthStatus.HEALTHY
        assert result.metadata["state"] == "idle"
        assert "idle" in result.detail

    async def test_running_is_healthy(self, settings: Settings) -> None:
        check = BrowserHealthCheck(settings, lambda: snapshot("running"))

        result = await check.check()

        assert result.status is HealthStatus.HEALTHY
        assert result.metadata["state"] == "running"

    async def test_a_crashed_browser_degrades_the_system(self, settings: Settings) -> None:
        check = BrowserHealthCheck(settings, lambda: snapshot("crashed"))

        result = await check.check()

        assert result.status is HealthStatus.DEGRADED
        assert "playwright install chromium" in result.detail

    async def test_a_snapshot_error_is_contained_as_degraded(self, settings: Settings) -> None:
        def broken() -> Mapping[str, str]:
            raise RuntimeError("driver gone")

        result = await BrowserHealthCheck(settings, broken).check()

        assert result.status is HealthStatus.DEGRADED

    def test_the_browser_is_not_critical(self, settings: Settings) -> None:
        # Scraping breaks without it, but stored results and export still work,
        # so a dead browser must not report the whole system as unhealthy.
        assert BrowserHealthCheck(settings, lambda: snapshot("idle")).critical is False
