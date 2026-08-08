"""Load the bundled locality catalogues (India + USA) into the `locations` table.

The directories ship gzipped under ``seeds/`` -- ``india_pincodes.csv.gz`` (6-digit
pincodes) and ``us_zips.csv.gz`` (5-digit ZIPs), with columns
``pincode, area, district, state`` and, since Milestone 5, ``latitude, longitude``
(rebuilt by ``scripts/build_location_seeds.py``). The coordinate columns are
optional: a legacy seed without them loads exactly as before, with null
coordinates. Seeding is **idempotent**: it does nothing when the table is already
populated, unless ``force`` re-loads from scratch. Rows are inserted in batches
with ``ON CONFLICT DO NOTHING`` on ``(pincode, area)`` so a partial previous run
can be re-run safely.

Run standalone to populate a durable database::

    python -m app.infrastructure.db.seed_locations            # seed if empty
    python -m app.infrastructure.db.seed_locations --force    # wipe + reseed
"""

from __future__ import annotations

import csv
import gzip
from collections.abc import Iterator, Sequence
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.infrastructure.db.models import LocationORM

logger = get_logger(__name__)

_SEEDS_DIR: Path = Path(__file__).resolve().parent / "seeds"
INDIA_SEED: Path = _SEEDS_DIR / "india_pincodes.csv.gz"
US_SEED: Path = _SEEDS_DIR / "us_zips.csv.gz"
# Every locality catalogue bundled with the app. India (6-digit pincodes) and the
# USA (5-digit ZIPs) share the ``pincode,area,district,state[,latitude,longitude]``
# schema and never collide on ``(pincode, area)``, so they load side by side into
# one table.
SEED_FILES: tuple[Path, ...] = (INDIA_SEED, US_SEED)
_BATCH_SIZE = 2000

# One insertable catalogue row: the four text columns plus the two optional
# coordinates (null in a legacy seed that predates Milestone 5).
_SeedRow = dict[str, str | float | None]


def _parse_coord(value: str | None) -> float | None:
    """Parse a latitude/longitude cell into a float, or `None` if blank/missing."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _read_seed(seed_file: Path) -> list[_SeedRow]:
    """Read the gzipped seed CSV into a list of insertable row dicts.

    The coordinate columns are read with ``.get`` so a seed that predates them
    loads unchanged, with null latitude/longitude.
    """
    with gzip.open(seed_file, mode="rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return [
            {
                "pincode": (row["pincode"] or "").strip(),
                "area": (row["area"] or "").strip(),
                "district": (row["district"] or "").strip(),
                "state": (row["state"] or "").strip(),
                "latitude": _parse_coord(row.get("latitude")),
                "longitude": _parse_coord(row.get("longitude")),
            }
            for row in reader
        ]


def _batched(rows: Sequence[_SeedRow], size: int) -> Iterator[list[_SeedRow]]:
    for start in range(0, len(rows), size):
        yield list(rows[start : start + size])


async def _count(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        total = (await session.execute(select(func.count()).select_from(LocationORM))).scalar_one()
        return int(total)


async def seed_locations(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    seed_files: Sequence[Path] = SEED_FILES,
    force: bool = False,
) -> int:
    """Populate the `locations` table from the bundled seeds (India + USA).

    Returns the number of rows inserted. When the table is already populated and
    `force` is false, does nothing and returns ``0`` -- so adding a new catalogue
    (e.g. the USA) to an already-seeded database requires ``force`` to reload.
    """
    existing = await _count(session_factory)
    if existing and not force:
        logger.info("Locations already present; skipping seed.", extra={"rows": existing})
        return 0

    rows: list[_SeedRow] = []
    for seed_file in seed_files:
        file_rows = _read_seed(seed_file)
        logger.info(
            "Read a location seed.", extra={"source": str(seed_file), "rows": len(file_rows)}
        )
        rows.extend(file_rows)

    insert_stmt = sqlite_insert(LocationORM).on_conflict_do_nothing(
        index_elements=[LocationORM.pincode, LocationORM.area]
    )
    inserted = 0
    async with session_factory() as session, session.begin():
        if force:
            await session.execute(delete(LocationORM))
        for batch in _batched(rows, _BATCH_SIZE):
            await session.execute(insert_stmt, batch)
            inserted += len(batch)

    logger.info("Locations seeded.", extra={"rows": inserted, "files": len(seed_files)})
    return inserted


def main() -> None:
    """Standalone entry point: ensure the schema exists, then seed."""
    import asyncio
    import sys

    from app.core.config import get_settings
    from app.infrastructure.db import apply_migrations, create_database

    force = "--force" in sys.argv[1:]
    settings = get_settings()
    settings.ensure_directories()
    apply_migrations(settings.database_url())

    async def run() -> None:
        database = create_database(settings)
        try:
            await database.ping()
            count = await seed_locations(database.session_factory, force=force)
            total = await _count(database.session_factory)
            print(f"Seeded {count} locations (total now {total}).")
        finally:
            await database.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
