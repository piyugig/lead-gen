"""Startup guard: auth on + mode 'mock' + the committed mock secret is refused.

The default secret lives in config/default.yaml, so anyone could mint tokens for
an instance that runs with it. docker-compose.yml already refuses to start
without a secret of its own; this guard covers k8s and a bare uvicorn.
"""

from __future__ import annotations

import pytest
import yaml

from app.core.config import (
    DEFAULT_CONFIG_FILE,
    SHIPPED_MOCK_SECRET,
    get_settings,
    reset_settings_cache,
)
from app.core.exceptions import ConfigurationError

pytestmark = pytest.mark.unit


def _enable_mock_auth(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    monkeypatch.setenv("LG_APP__ENVIRONMENT", environment)
    monkeypatch.setenv("LG_AUTH__ENABLED", "true")
    monkeypatch.setenv("LG_AUTH__MODE", "mock")
    # Pin the secret: a developer's root .env may set its own, which would hide
    # the shipped value from these tests.
    monkeypatch.setenv("LG_AUTH__MOCK_SECRET", SHIPPED_MOCK_SECRET)
    reset_settings_cache()


def test_the_constant_matches_the_committed_default() -> None:
    # Read the file itself: Settings would also pick up a root .env.
    committed = yaml.safe_load(DEFAULT_CONFIG_FILE.read_text(encoding="utf-8"))
    # If default.yaml's secret changes, the guard must follow it.
    assert committed["auth"]["mock_secret"] == SHIPPED_MOCK_SECRET


@pytest.mark.parametrize("environment", ["production", "development"])
def test_auth_on_with_the_shipped_secret_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    _enable_mock_auth(monkeypatch, environment)

    with pytest.raises(ConfigurationError) as exc_info:
        get_settings()

    assert "LG_AUTH__MOCK_SECRET" in str(exc_info.value)


def test_auth_on_with_an_own_secret_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_mock_auth(monkeypatch, "production")
    monkeypatch.setenv("LG_AUTH__MOCK_SECRET", "a-real-secret-of-at-least-32-characters!")

    assert get_settings().auth.enabled is True


def test_auth_off_with_the_shipped_secret_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    # The k8s/server deployment runs with auth off; the default secret is unused there.
    monkeypatch.setenv("LG_APP__ENVIRONMENT", "production")
    monkeypatch.setenv("LG_AUTH__ENABLED", "false")
    monkeypatch.setenv("LG_AUTH__MOCK_SECRET", SHIPPED_MOCK_SECRET)
    reset_settings_cache()

    assert get_settings().auth.mock_secret == SHIPPED_MOCK_SECRET


def test_the_test_environment_is_exempt(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_mock_auth(monkeypatch, "test")

    assert get_settings().auth.enabled is True
