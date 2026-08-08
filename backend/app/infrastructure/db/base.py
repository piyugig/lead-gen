"""The declarative base and the UTC-safe datetime type.

Every ORM model inherits from `Base`. The base carries an explicit constraint
**naming convention** so that indexes, foreign keys and unique constraints get
deterministic, predictable names -- which is what lets Alembic autogenerate
stable migrations instead of emitting a differently-named constraint every run.

`UtcDateTime` closes SQLite's timezone gap: SQLite has no native timezone-aware
type, so a `DateTime(timezone=True)` column silently round-trips a *naive*
datetime. This project stores everything in UTC and the domain works in
timezone-aware datetimes, so the type coerces on the way in and re-attaches UTC
on the way out. A naive datetime reaching the database is a bug, and the type
raises rather than storing an ambiguous value.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, MetaData
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

# A single, explicit convention for every generated constraint name. Without it,
# SQLAlchemy leaves some names to the backend, and Alembic diffs become noisy.
_NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """The declarative base shared by every ORM model."""

    metadata = MetaData(naming_convention=_NAMING_CONVENTION)


class UtcDateTime(TypeDecorator[datetime]):
    """A `DateTime` that guarantees timezone-aware UTC in and out.

    On bind it rejects naive datetimes and normalises anything else to UTC; on
    load it re-attaches UTC to the naive value SQLite hands back. The rest of the
    codebase can therefore treat every timestamp as aware, with no per-query
    ceremony and no risk of comparing an aware value to a naive one.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(
                "Refusing to store a naive datetime; timestamps must be timezone-aware UTC."
            )
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
