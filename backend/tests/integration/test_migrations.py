"""Tests that the Alembic migration actually builds the schema.

The in-memory test database uses `create_all`, so without this the migration
path -- the one durable installs and production rely on -- would never be
exercised. Here we run it against a real file database and inspect the result.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from app.core.constants import PROJECT_ROOT
from app.infrastructure.db.migrations import apply_migrations, sync_url

pytestmark = pytest.mark.integration


def test_sync_url_strips_the_async_driver() -> None:
    assert sync_url("sqlite+aiosqlite:///data/leads.db") == "sqlite:///data/leads.db"


def test_migrations_create_the_expected_schema(tmp_path: Path) -> None:
    db_file = tmp_path / "leads.db"
    apply_migrations(f"sqlite+aiosqlite:///{db_file.as_posix()}")

    engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())

        assert {"leads", "lead_emails", "search_jobs", "alembic_version"} <= tables

        lead_columns = {column["name"] for column in inspector.get_columns("leads")}
        assert {"fingerprint", "email", "status", "created_at"} <= lead_columns

        # The fingerprint must be unique for the upsert's ON CONFLICT to work.
        unique_columns = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints("leads")
        }
        assert ("fingerprint",) in unique_columns
    finally:
        engine.dispose()


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    # Running upgrade twice must not fail: the second run is a no-op at head.
    db_file = tmp_path / "leads.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    apply_migrations(url)
    apply_migrations(url)


def test_a_bare_alembic_cli_run_from_backend_resolves_the_db_against_the_root() -> None:
    """Regression: a relative SQLite path must anchor to the project root.

    `scripts/migrate.ps1` runs `alembic upgrade` from `backend/` (so `app` imports),
    but SQLite resolves a relative path against the CWD. Unless `env.py` absolutises
    it via `Settings.database_url()`, the DB lands in `backend/data/` or the run dies
    with "unable to open database file". This drives the real CLI to prove it does
    not regress.
    """
    relative = "data/_cli_cwd_regression.db"
    root_db = PROJECT_ROOT / relative
    backend_db = PROJECT_ROOT / "backend" / relative
    _remove_sqlite(root_db)
    _remove_sqlite(backend_db)

    env = {
        **os.environ,
        "LG_APP__ENVIRONMENT": "development",
        "LG_DATABASE__URL": f"sqlite+aiosqlite:///{relative}",
    }
    try:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=PROJECT_ROOT / "backend",
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, f"alembic failed:\n{result.stderr}"
        assert root_db.exists(), "the DB must be created at the project root"
        assert not backend_db.exists(), "the DB must not be created under backend/"
    finally:
        _remove_sqlite(root_db)
        _remove_sqlite(backend_db)


def _remove_sqlite(path: Path) -> None:
    """Delete a SQLite file and its WAL/SHM sidecars, if present."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
