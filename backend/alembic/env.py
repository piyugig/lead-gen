"""Alembic migration environment.

Synchronous by design (see app.infrastructure.db.migrations for why), and with a
single source of truth for the database URL: whatever `apply_migrations` injects
into the config, or -- for a bare `alembic` CLI invocation -- the application's
own `Settings`. Importing the models registers every table on `Base.metadata`,
which is the target Alembic compares against.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import get_settings
from app.infrastructure.db import models  # noqa: F401  -- registers tables on the metadata
from app.infrastructure.db.base import Base
from app.infrastructure.db.migrations import sync_url

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    # `Settings.database_url()`, not `database.url`: a relative SQLite path must be
    # anchored to the project root, or a bare `alembic` CLI run from `backend/`
    # (which is what scripts/migrate.ps1 does) resolves it against the wrong CWD and
    # dies with "unable to open database file". The engine already uses this; so
    # must Alembic, for the two to agree.
    return sync_url(get_settings().database_url())


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
