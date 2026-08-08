"""The SQLite location repository -- adapter behind `LocationRepositoryPort`.

Read-only queries over the India Post pincode/area catalogue: reverse lookup by
pincode, prefix autocomplete over area names, and a district's localities for the
whole-city search expansion. The catalogue is populated once by the seeder
(`seed_locations.py`); nothing here writes to it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Sequence

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute

from app.core.logging_config import get_logger
from app.domain.entities import GeoPoint, Location
from app.domain.ports.repository import LocationRepositoryPort
from app.infrastructure.db.models import LocationORM

logger = get_logger(__name__)

# The catalogue has no country column, so country is inferred from pincode length:
# a US ZIP is 5 digits, an India pincode 6. Any other value (or None) leaves the
# query unconstrained by country.
_COUNTRY_PINCODE_LENGTH = {"US": 5, "IN": 6}

# A postal code embedded in a submitted location: 5 (US ZIP) or 6 (India pincode)
# digits. Used by `origin_of` to prefer an exact-pincode coordinate. Greedy, so a
# six-digit code is taken whole rather than as its first five digits.
_PINCODE_RE = re.compile(r"\d{5,6}")

# Mean radius of the Earth in kilometres, for the great-circle distance.
_EARTH_RADIUS_KM = 6371.0088
# Kilometres per degree of latitude, for the bounding-box prefilter. Longitude
# degrees shrink toward the poles, so their span is scaled by cos(latitude).
_KM_PER_DEGREE = 111.0


def _country_pincode_length(country: str | None) -> int | None:
    """Map a country string ("IN"/"US", case-insensitive) to its pincode length."""
    if country is None:
        return None
    return _COUNTRY_PINCODE_LENGTH.get(country.strip().upper())


def _location_parts(location: str) -> Iterator[str]:
    """Yield the cleaned, distinct name-parts of a location, most-specific first.

    The extension folds a pincode into the location string ("Malviya Nagar, Jaipur
    302017"), so each comma-separated part is tried (with any pincode stripped) as a
    candidate district/area name. The whole string comes first, then its parts.
    """
    seen: set[str] = set()
    for part in [location, *location.split(",")]:
        cleaned = _PINCODE_RE.sub("", part).strip(" ,")
        folded = cleaned.casefold()
        if cleaned and folded not in seen:
            seen.add(folded)
            yield cleaned


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two lat/lon points."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return _EARTH_RADIUS_KM * 2 * math.asin(math.sqrt(a))


def _to_location(row: LocationORM) -> Location:
    return Location(
        pincode=row.pincode,
        area=row.area,
        district=row.district,
        state=row.state,
        latitude=row.latitude,
        longitude=row.longitude,
    )


def _to_point(row: LocationORM | None) -> GeoPoint | None:
    """Build a `GeoPoint` from a geocoded row, or `None` if the row is absent.

    Callers only pass rows filtered to non-null coordinates, so the `None`
    coordinate guard is defensive -- it also narrows the type for the checker.
    """
    if row is None or row.latitude is None or row.longitude is None:
        return None
    return GeoPoint(
        latitude=row.latitude,
        longitude=row.longitude,
        district=row.district,
        state=row.state,
    )


class SqlLocationRepository(LocationRepositoryPort):
    """Reads the pincode/area catalogue from SQLite."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def find_by_pincode(self, pincode: str) -> Sequence[Location]:
        stmt = (
            select(LocationORM)
            .where(LocationORM.pincode == pincode.strip())
            .order_by(LocationORM.area.asc())
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_location(row) for row in rows]

    async def search_areas(
        self, query: str, *, limit: int, country: str | None = None
    ) -> Sequence[Location]:
        term = query.strip()
        if not term:
            return []
        # A prefix hit ranks above a mere substring hit, so "malv" surfaces
        # "Malviya Nagar" ahead of anything that only contains "malv" mid-word.
        # LIKE is case-insensitive for ASCII in SQLite, which suits area names.
        prefix = f"{term}%"
        contains = f"%{term}%"
        rank = case((LocationORM.area.like(prefix), 0), else_=1)
        conditions: list[ColumnElement[bool]] = [LocationORM.area.like(contains)]
        length = _country_pincode_length(country)
        if length is not None:
            conditions.append(func.length(LocationORM.pincode) == length)
        stmt = (
            select(LocationORM)
            .where(*conditions)
            .order_by(rank.asc(), LocationORM.area.asc(), LocationORM.pincode.asc())
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_location(row) for row in rows]

    async def list_cities(
        self, query: str, *, limit: int, country: str | None = None
    ) -> Sequence[Location]:
        term = query.strip()
        conditions: list[ColumnElement[bool]] = []
        length = _country_pincode_length(country)
        if length is not None:
            conditions.append(func.length(LocationORM.pincode) == length)
        # One representative row per (district, state): the smallest pincode. In
        # SQLite the bare `area` column is taken from that same min(pincode) row.
        stmt = select(
            func.min(LocationORM.pincode),
            LocationORM.area,
            LocationORM.district,
            LocationORM.state,
        ).group_by(LocationORM.district, LocationORM.state)
        if term:
            # Prefix hits rank above substring hits, exactly as `search_areas`.
            conditions.append(LocationORM.district.like(f"%{term}%"))
            rank = case((LocationORM.district.like(f"{term}%"), 0), else_=1)
            stmt = stmt.where(*conditions).order_by(rank.asc(), LocationORM.district.asc())
        else:
            # A blank query is the "browse" case: the first `limit` districts.
            stmt = stmt.where(*conditions).order_by(LocationORM.district.asc())
        stmt = stmt.limit(limit)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
            return [
                Location(pincode=row[0], area=row[1], district=row[2], state=row[3]) for row in rows
            ]

    async def find_district(
        self, name: str, *, country: str | None = None
    ) -> tuple[str, str] | None:
        term = name.strip()
        if not term:
            return None
        # An exact name beats a prefix, so "Jaipur" resolves to itself rather than
        # "Jaipur Rural"; ties break on the district name then its smallest pincode.
        conditions: list[ColumnElement[bool]] = [LocationORM.district.like(f"{term}%")]
        length = _country_pincode_length(country)
        if length is not None:
            conditions.append(func.length(LocationORM.pincode) == length)
        rank = case((func.lower(LocationORM.district) == term.lower(), 0), else_=1)
        stmt = (
            select(LocationORM.district, LocationORM.state)
            .where(*conditions)
            .order_by(rank.asc(), LocationORM.district.asc(), LocationORM.pincode.asc())
            .limit(1)
        )
        async with self._session_factory() as session:
            row = (await session.execute(stmt)).first()
            if row is None:
                return None
            return row[0], row[1]

    async def list_by_district(self, district: str, state: str) -> Sequence[Location]:
        stmt = (
            select(LocationORM)
            .where(
                func.lower(LocationORM.district) == district.strip().lower(),
                func.lower(LocationORM.state) == state.strip().lower(),
            )
            .order_by(LocationORM.area.asc(), LocationORM.pincode.asc())
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_location(row) for row in rows]

    async def origin_of(self, location: str, *, country: str | None = None) -> GeoPoint | None:
        length = _country_pincode_length(country)
        async with self._session_factory() as session:
            match = _PINCODE_RE.search(location)
            if match:
                point = await self._point_by_pincode(session, match.group())
                if point is not None:
                    return point
            for part in _location_parts(location):
                point = await self._point_by_name(session, LocationORM.district, part, length)
                if point is not None:
                    return point
            for part in _location_parts(location):
                point = await self._point_by_name(session, LocationORM.area, part, length)
                if point is not None:
                    return point
        return None

    async def _point_by_pincode(self, session: AsyncSession, pincode: str) -> GeoPoint | None:
        """The coordinate of the first geocoded locality under a pincode."""
        stmt = (
            select(LocationORM)
            .where(
                LocationORM.pincode == pincode.strip(),
                LocationORM.latitude.is_not(None),
                LocationORM.longitude.is_not(None),
            )
            .order_by(LocationORM.area.asc())
            .limit(1)
        )
        row = (await session.execute(stmt)).scalars().first()
        return _to_point(row)

    async def _point_by_name(
        self,
        session: AsyncSession,
        column: InstrumentedAttribute[str],
        name: str,
        length: int | None,
    ) -> GeoPoint | None:
        """The coordinate of the best geocoded match for a district or area name.

        An exact (case-insensitive) name outranks a mere prefix, mirroring
        `find_district`, so "Jaipur" resolves to itself rather than "Jaipur Rural".
        """
        term = name.strip()
        if not term:
            return None
        conditions: list[ColumnElement[bool]] = [
            column.like(f"{term}%"),
            LocationORM.latitude.is_not(None),
            LocationORM.longitude.is_not(None),
        ]
        if length is not None:
            conditions.append(func.length(LocationORM.pincode) == length)
        rank = case((func.lower(column) == term.lower(), 0), else_=1)
        stmt = (
            select(LocationORM)
            .where(*conditions)
            .order_by(rank.asc(), column.asc(), LocationORM.pincode.asc())
            .limit(1)
        )
        row = (await session.execute(stmt)).scalars().first()
        return _to_point(row)

    async def nearest_areas(
        self,
        origin: GeoPoint,
        *,
        limit: int,
        exclude: set[str],
        same_district: str | None = None,
        max_radius_km: float | None = None,
        country: str | None = None,
    ) -> Sequence[Location]:
        conditions: list[ColumnElement[bool]] = [
            LocationORM.latitude.is_not(None),
            LocationORM.longitude.is_not(None),
        ]
        length = _country_pincode_length(country)
        if length is not None:
            conditions.append(func.length(LocationORM.pincode) == length)
        if same_district is not None:
            conditions.append(func.lower(LocationORM.district) == same_district.strip().lower())
        if max_radius_km is not None:
            # A cheap indexed box around the origin so the Haversine sort runs over a
            # bounded candidate set rather than the whole catalogue. Longitude spans
            # shrink toward the poles, hence the cos(latitude) scaling (floored so a
            # near-polar origin cannot blow the span up to the whole globe).
            d_lat = max_radius_km / _KM_PER_DEGREE
            cos_lat = max(math.cos(math.radians(origin.latitude)), 0.01)
            d_lon = max_radius_km / (_KM_PER_DEGREE * cos_lat)
            conditions.append(
                LocationORM.latitude.between(origin.latitude - d_lat, origin.latitude + d_lat)
            )
            conditions.append(
                LocationORM.longitude.between(origin.longitude - d_lon, origin.longitude + d_lon)
            )
        stmt = select(LocationORM).where(*conditions)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()

        # One row per locality key, keeping the nearest; excluded keys dropped; then
        # ranked by true great-circle distance and cut to `limit`. The box already
        # bounded the candidate set, so this in-Python pass stays small.
        nearest: dict[str, tuple[float, LocationORM]] = {}
        for row in rows:
            if row.latitude is None or row.longitude is None:
                continue
            location = _to_location(row)
            if location.key in exclude:
                continue
            distance = _haversine_km(origin.latitude, origin.longitude, row.latitude, row.longitude)
            current = nearest.get(location.key)
            if current is None or distance < current[0]:
                nearest[location.key] = (distance, row)
        ordered = sorted(nearest.values(), key=lambda pair: pair[0])[:limit]
        return [_to_location(row) for _, row in ordered]

    async def count(self) -> int:
        stmt = select(func.count()).select_from(LocationORM)
        async with self._session_factory() as session:
            total = (await session.execute(stmt)).scalar_one()
            return int(total)
