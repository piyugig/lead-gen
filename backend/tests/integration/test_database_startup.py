"""Tests the container's database startup against a durable (file) database.

The other suites run on the in-memory database, which takes the `create_all`
branch. This one points the container at a real SQLite file so the *migration*
branch -- Alembic run in a worker thread, then the health probe -- is exercised
end to end, exactly as a real install boots.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings, reset_settings_cache
from app.core.container import build_container
from app.domain.enums import HealthStatus

pytestmark = pytest.mark.integration


@pytest.fixture
def file_db_settings(temp_paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Settings:
    db_file = temp_paths["data_dir"] / "leads.db"
    monkeypatch.setenv("LG_DATABASE__URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    reset_settings_cache()
    settings = Settings()  # type: ignore[call-arg]
    # create_app() does this before the lifespan runs; this test drives the
    # container directly, so it must create the sqlite parent directory itself.
    settings.ensure_directories()
    return settings


class TestFileDatabaseStartup:
    async def test_startup_migrates_the_file_and_reports_healthy(
        self, file_db_settings: Settings
    ) -> None:
        assert file_db_settings.sqlite_file() is not None  # a real file, not :memory:

        container = build_container(file_db_settings)
        await container.startup()
        try:
            # The migration ran, so the database file now exists on disk...
            assert file_db_settings.sqlite_file().exists()  # type: ignore[union-attr]

            # ...and the wired-in probe finds it reachable.
            health = await container.health_service.check()
            database = next(c for c in health.components if c.name == "database")
            assert database.status is HealthStatus.HEALTHY
            assert database.metadata["sqlite_file"].endswith("leads.db")
        finally:
            await container.shutdown()

    async def test_the_repositories_work_after_startup(self, file_db_settings: Settings) -> None:
        from app.domain.entities import Lead
        from app.domain.enums import SourceType
        from app.domain.value_objects import Fingerprint

        container = build_container(file_db_settings)
        await container.startup()
        try:
            lead = Lead(
                fingerprint=Fingerprint.of("google_maps", "ref-1"),
                source=SourceType.GOOGLE_MAPS,
                source_ref="ref-1",
                name="Acme Dental",
            )
            stored = await container.lead_repository.upsert(lead)
            assert stored.lead_id is not None
            assert await container.lead_repository.count() == 1
        finally:
            await container.shutdown()
