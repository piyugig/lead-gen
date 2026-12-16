"""Shared pytest fixtures.

Every test runs against a settings object pointed at a temporary directory, so
the suite never touches the developer's real `data/` folder, never writes a log
file, and leaves nothing behind.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings, reset_settings_cache
from app.core.constants import ENVIRONMENT_ENV_VAR
from app.main import create_app
from tests._client import lifespan_client


@pytest.fixture(autouse=True)
def _test_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Force the 'test' environment and start every test from a clean cache.

    Autouse, because a test that accidentally loaded the development config
    would write to the real log directory.
    """
    monkeypatch.setenv(ENVIRONMENT_ENV_VAR, "test")
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def temp_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Redirect every runtime directory into pytest's temporary folder."""
    data_dir = tmp_path / "data"
    log_dir = data_dir / "logs"
    export_dir = data_dir / "exports"

    monkeypatch.setenv("LG_PATHS__DATA_DIR", str(data_dir))
    monkeypatch.setenv("LG_PATHS__LOG_DIR", str(log_dir))
    monkeypatch.setenv("LG_PATHS__EXPORT_DIR", str(export_dir))
    reset_settings_cache()

    return {"data_dir": data_dir, "log_dir": log_dir, "export_dir": export_dir}


@pytest.fixture
def settings(temp_paths: dict[str, Path]) -> Settings:
    """A validated Settings instance pointed at the temporary directories."""
    # temp_paths has already set the environment variables that Settings reads.
    assert os.environ["LG_PATHS__DATA_DIR"] == str(temp_paths["data_dir"])
    return Settings()  # type: ignore[call-arg]


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    """The FastAPI application, built with the temporary settings."""
    return create_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """An async HTTP client bound to the app, with the lifespan running.

    The lifespan must run or `app.state.container` is never built and every
    request would 503. See `tests._client` for why this is an async client in
    the test's own event loop rather than a threaded `TestClient`.
    """
    async with lifespan_client(app) as async_client:
        yield async_client


@pytest.fixture(autouse=True)
def _no_osm_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable the process-wide OSM request spacing so tests do not sleep 1s per call.

    `test_osm_throttle.py` exercises the spacing itself on a private instance.
    """
    from app.modules.scraping.providers.openstreetmap import _transport

    monkeypatch.setattr(_transport.NOMINATIM_THROTTLE, "_min_interval_s", 0.0)
    monkeypatch.setattr(_transport.OVERPASS_THROTTLE, "_min_interval_s", 0.0)
