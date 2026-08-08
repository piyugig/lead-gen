"""The async database engine and session factory.

`Database` owns the SQLAlchemy `AsyncEngine` for the life of the process: the
container builds it once at startup and disposes it once at shutdown. Everything
that touches the database borrows a session from `Database.session()`.

Two SQLite realities are handled here:

* **PRAGMAs per connection.** SQLite defaults are unsafe for this workload, so
  every new connection gets `foreign_keys=ON` (the `lead_emails` cascade depends
  on it), WAL journalling (so `/results` can read while a scrape writes), and a
  `busy_timeout` (so a momentarily-locked database waits instead of erroring).

* **In-memory needs a shared connection.** An ``:memory:`` database lives inside
  a single connection; a normal pool would hand out connections each seeing an
  empty, private database. `StaticPool` keeps one connection so the schema
  created at startup is the schema every request sees. This is what makes the
  test environment (which runs on ``:memory:``) coherent.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.infrastructure.db.base import Base

logger = get_logger(__name__)


def _install_sqlite_pragmas(engine: AsyncEngine, *, enable_wal: bool, busy_timeout_ms: int) -> None:
    """Apply the per-connection PRAGMAs every SQLite connection needs.

    Hooked on the underlying sync engine's ``connect`` event, which fires once
    per physical connection. The cursor calls are synchronous because at connect
    time SQLAlchemy's async adapter runs them on its greenlet.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            if enable_wal:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
        finally:
            cursor.close()


class Database:
    """Owns the async engine and hands out sessions.

    Built by `create_database`; owned by the DI container, which disposes it on
    shutdown. Not constructed directly anywhere else.
    """

    def __init__(self, engine: AsyncEngine, *, is_memory: bool) -> None:
        self._engine = engine
        self._is_memory = is_memory
        self._session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=engine,
            # Entities are read back and mapped to domain objects after commit;
            # expiring them would trigger lazy reloads on a closed session.
            expire_on_commit=False,
        )

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def is_memory(self) -> bool:
        """Whether this is an ephemeral in-memory database (schema via create_all)."""
        return self._is_memory

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """The factory repositories use to open sessions."""
        return self._session_factory

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A session as a context manager, closed on exit."""
        async with self._session_factory() as session:
            yield session

    async def ping(self) -> None:
        """Run the cheapest possible query to prove the database answers.

        Used by the database health check. Raises if the connection is dead, so
        the check can report `UNHEALTHY` with the real reason.
        """
        async with self._engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def create_all(self) -> None:
        """Create every table from the ORM metadata.

        The schema path for in-memory databases (tests, ephemeral runs). Durable
        databases are migrated with Alembic instead, so their schema history is
        versioned.
        """
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def dispose(self) -> None:
        """Close the connection pool. Registered as a shutdown hook."""
        await self._engine.dispose()
        logger.info("Database engine disposed.")


def create_database(settings: Settings) -> Database:
    """Build the `Database` from configuration.

    Chooses `StaticPool` for in-memory SQLite so the whole process shares one
    connection, and the default pool for a file-backed database so WAL can do
    its concurrent-reader job.
    """
    db_settings = settings.database
    is_memory = db_settings.is_sqlite and settings.sqlite_file() is None
    # Not db_settings.url: a relative SQLite path must be anchored to the project
    # root, not to whatever directory the process was launched from.
    url = settings.database_url()

    if is_memory:
        engine = create_async_engine(
            url,
            echo=db_settings.echo,
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    else:
        engine = create_async_engine(url, echo=db_settings.echo)

    if db_settings.is_sqlite:
        _install_sqlite_pragmas(
            engine,
            enable_wal=db_settings.enable_wal and not is_memory,
            busy_timeout_ms=db_settings.busy_timeout_ms,
        )

    logger.info(
        "Database engine created.",
        extra={
            "backend": db_settings.url.split(":", 1)[0],
            "in_memory": is_memory,
            "wal": db_settings.enable_wal and not is_memory,
        },
    )
    return Database(engine, is_memory=is_memory)
