"""Tests for the config-driven stealth policy.

Stealth is pure policy here -- given the settings, which launch flags, context
options and init scripts apply -- so it is asserted with no browser at all. The
one thing that must hold everywhere: with stealth off, nothing is applied.
"""

from __future__ import annotations

import pytest

from app.infrastructure.browser import stealth

pytestmark = pytest.mark.unit


class TestLaunchArgs:
    def test_returns_the_configured_args_when_enabled(self) -> None:
        args = ["--flag-a", "--flag-b"]
        assert stealth.launch_args(enabled=True, args=args) == args

    def test_returns_nothing_when_disabled(self) -> None:
        assert stealth.launch_args(enabled=False, args=["--flag-a"]) == []

    def test_returns_a_copy_not_the_input(self) -> None:
        source = ["--flag-a"]
        result = stealth.launch_args(enabled=True, args=source)
        result.append("--mutated")
        assert source == ["--flag-a"]


class TestContextOptions:
    def test_sets_a_coherent_timezone_when_enabled(self) -> None:
        assert stealth.context_options(timezone_id="Asia/Kolkata", enabled=True) == {
            "timezone_id": "Asia/Kolkata"
        }

    def test_is_empty_when_disabled(self) -> None:
        assert stealth.context_options(timezone_id="Asia/Kolkata", enabled=False) == {}


class TestInitScripts:
    def test_injects_the_patches_when_enabled(self) -> None:
        assert stealth.init_scripts(enabled=True) == stealth.STEALTH_INIT_SCRIPTS

    def test_injects_nothing_when_disabled(self) -> None:
        assert stealth.init_scripts(enabled=False) == ()

    def test_the_patch_set_removes_the_webdriver_flag(self) -> None:
        joined = "\n".join(stealth.STEALTH_INIT_SCRIPTS)
        assert "webdriver" in joined
