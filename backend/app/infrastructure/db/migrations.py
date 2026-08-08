"""Programmatic access to Alembic migrations.

Durable databases get their schema from versioned Alembic migrations, not from
`create_all`, so every schema change is reviewable and reversible. This module
is the bridge that lets the application apply migrations itself at startup.

Two deliberate choices:

* **A synchronous engine.** Alembic runs migrations synchronously. Driving that
  from inside FastAPI's already-running event loop would nest one loop in
  another; instead the container calls `apply_migrations` through
  `asyncio.to_thread`, and Alembic uses a plain ``sqlite://`` (pysqlite) engine
  derived from the configured async URL. No extra dependency -- pysqlite is in
  the standard library.

* **One source of truth for the URL.** The URL is passed in from `Settings`, so
  the migration always targets the same database the application will open.
"""

from __future__ import annotations

from alembic import command
from alembic.config import Config

from app.core.constants import PROJECT_ROOT
from app.core.logging_config import get_logger

logger = get_logger(__name__)

ALEMBIC_DIR = PROJECT_ROOT / "backend" / "alembic"


def sync_url(async_url: str) -> str:
    """Turn an async SQLAlchemy URL into the synchronous one Alembic drives.

    ``sqlite+aiosqlite:///data/leads.db`` -> ``sqlite:///data/leads.db``.
    """
    return async_url.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg")


def build_alembic_config(database_url: str) -> Config:
    """An Alembic `Config` pointed at this project's migrations and database."""
    config = Config()
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", sync_url(database_url))
    return config


def apply_migrations(database_url: str) -> None:
    """Upgrade the database at `database_url` to the latest revision.

    Synchronous by design; call it from a worker thread when on the event loop.
    """
    logger.info("Applying database migrations.", extra={"target": "head"})
    command.upgrade(build_alembic_config(database_url), "head")
    logger.info("Database migrations applied.")
