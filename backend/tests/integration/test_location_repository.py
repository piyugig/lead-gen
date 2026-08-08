"""Integration tests for `SqlLocationRepository` and the location seeder (M2.1).

Runs against a real in-memory SQLite database with the real schema: the pincode
reverse lookup, the ranked area autocomplete, the district expansion, and the
idempotent gzip seeder are all exercised against actual SQL.
"""

from __future__ import annotations

import csv
import gzip
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.config import Settings
from app.domain.entities import GeoPoint
from app.infrastructure.db.engine import Database, create_database
from app.infrastructure.db.models import LocationORM
from app.infrastructure.db.seed_locations import seed_locations
from app.infrastructure.repositories import SqlLocationRepository

pytestmark = pytest.mark.integration

_ROWS = [
    ("302017", "Malviya Nagar", "Jaipur", "Rajasthan"),
    ("302017", "Malviya Nagar Colony", "Jaipur", "Rajasthan"),
    ("302021", "Vaishali Nagar", "Jaipur", "Rajasthan"),
    ("302001", "Kishangarh Malviya", "Jaipur", "Rajasthan"),
    ("110001", "Connaught Place", "New Delhi", "Delhi"),
]


@pytest.fixture
async def database(settings: Settings) -> AsyncIterator[Database]:
    db = create_database(settings)
    await db.create_all()
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
async def repo(database: Database) -> SqlLocationRepository:
    async with database.session_factory() as session, session.begin():
        session.add_all(LocationORM(pincode=p, area=a, district=d, state=s) for p, a, d, s in _ROWS)
    return SqlLocationRepository(database.session_factory)


# A mix of India (6-digit) and US (5-digit) rows -- country is inferred from
# pincode length, so these exercise the country filter, the distinct-city listing
# and the district resolver together.
_MIXED_ROWS = [
    # India -- six-digit pincodes.
    ("302017", "Malviya Nagar", "Jaipur", "Rajasthan"),
    ("302021", "Vaishali Nagar", "Jaipur", "Rajasthan"),
    ("302099", "Farmland", "Jaipur Rural", "Rajasthan"),
    ("110001", "Connaught Place", "New Delhi", "Delhi"),
    ("110002", "Central Market", "New Delhi", "Delhi"),
    # USA -- five-digit ZIPs.
    ("10001", "Chelsea", "New York", "New York"),
    ("10002", "SoHo", "New York", "New York"),
    ("10009", "Central Park", "New York", "New York"),
    ("94103", "SoMa", "San Francisco", "California"),
]


@pytest.fixture
async def mixed_repo(database: Database) -> SqlLocationRepository:
    async with database.session_factory() as session, session.begin():
        session.add_all(
            LocationORM(pincode=p, area=a, district=d, state=s) for p, a, d, s in _MIXED_ROWS
        )
    return SqlLocationRepository(database.session_factory)


# Geocoded rows for the nearest-first expansion (Milestone 5). Four Jaipur
# localities clustered around the GPO, one in the neighbouring district of Dausa
# (~54 km east), one far away in Mumbai (~900 km), and one Jaipur row deliberately
# left without a coordinate -- so distance ordering, the same-district (city-first)
# filter, the radius bound and the null-coordinate skip can all be exercised.
_GEO_ROWS: list[tuple[str, str, str, str, float | None, float | None]] = [
    ("302001", "Jaipur GPO", "Jaipur", "Rajasthan", 26.9124, 75.7873),
    ("302021", "Vaishali Nagar", "Jaipur", "Rajasthan", 26.9100, 75.7400),
    ("302012", "Jhotwara", "Jaipur", "Rajasthan", 26.9500, 75.7500),
    ("302017", "Malviya Nagar", "Jaipur", "Rajasthan", 26.8560, 75.8100),
    ("303303", "Dausa Town", "Dausa", "Rajasthan", 26.8900, 76.3300),
    ("400001", "Fort", "Mumbai", "Maharashtra", 18.9340, 72.8350),
    ("302099", "No Coords Area", "Jaipur", "Rajasthan", None, None),
]


@pytest.fixture
async def geo_repo(database: Database) -> SqlLocationRepository:
    async with database.session_factory() as session, session.begin():
        session.add_all(
            LocationORM(pincode=p, area=a, district=d, state=s, latitude=lat, longitude=lon)
            for p, a, d, s, lat, lon in _GEO_ROWS
        )
    return SqlLocationRepository(database.session_factory)


async def _origin(repo: SqlLocationRepository, location: str) -> GeoPoint:
    """Resolve an origin the tests know exists, narrowing away the `None`."""
    origin = await repo.origin_of(location)
    assert origin is not None
    return origin


class TestCountryFilter:
    async def test_search_areas_without_a_country_spans_both(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        found = await mixed_repo.search_areas("central", limit=10)
        assert {loc.area for loc in found} == {"Central Market", "Central Park"}

    async def test_search_areas_country_in_keeps_only_six_digit_rows(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        found = await mixed_repo.search_areas("central", limit=10, country="in")
        assert [loc.area for loc in found] == ["Central Market"]
        assert all(len(loc.pincode) == 6 for loc in found)

    async def test_search_areas_country_us_keeps_only_five_digit_rows(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        found = await mixed_repo.search_areas("central", limit=10, country="US")
        assert [loc.area for loc in found] == ["Central Park"]
        assert all(len(loc.pincode) == 5 for loc in found)

    async def test_an_unknown_country_imposes_no_filter(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        found = await mixed_repo.search_areas("central", limit=10, country="XX")
        assert {loc.area for loc in found} == {"Central Market", "Central Park"}


class TestCityListing:
    async def test_it_returns_one_row_per_distinct_district(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        # New York has three localities but must appear once, at its min pincode.
        found = await mixed_repo.list_cities("york", limit=10)
        assert [(loc.district, loc.pincode) for loc in found] == [("New York", "10001")]

    async def test_it_ranks_prefix_over_substring(self, mixed_repo: SqlLocationRepository) -> None:
        found = await mixed_repo.list_cities("new", limit=10)
        assert [loc.district for loc in found] == ["New Delhi", "New York"]

    async def test_country_in_lists_only_indian_cities(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        found = await mixed_repo.list_cities("new", limit=10, country="IN")
        assert [loc.district for loc in found] == ["New Delhi"]

    async def test_country_us_lists_only_us_cities(self, mixed_repo: SqlLocationRepository) -> None:
        found = await mixed_repo.list_cities("new", limit=10, country="US")
        assert [loc.district for loc in found] == ["New York"]

    async def test_a_blank_query_browses_the_first_districts(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        found = await mixed_repo.list_cities("", limit=2)
        # Distinct districts, alphabetical: the first two of five.
        assert [loc.district for loc in found] == ["Jaipur", "Jaipur Rural"]

    async def test_the_limit_is_respected(self, mixed_repo: SqlLocationRepository) -> None:
        assert len(await mixed_repo.list_cities("", limit=1)) == 1


class TestFindDistrict:
    async def test_an_exact_name_beats_a_prefix(self, mixed_repo: SqlLocationRepository) -> None:
        # "Jaipur" is also a prefix of "Jaipur Rural"; the exact match must win.
        assert await mixed_repo.find_district("jaipur") == ("Jaipur", "Rajasthan")

    async def test_a_prefix_resolves(self, mixed_repo: SqlLocationRepository) -> None:
        assert await mixed_repo.find_district("San Fr") == ("San Francisco", "California")

    async def test_an_unknown_name_returns_none(self, mixed_repo: SqlLocationRepository) -> None:
        assert await mixed_repo.find_district("Atlantis") is None

    async def test_the_country_filter_disambiguates(
        self, mixed_repo: SqlLocationRepository
    ) -> None:
        # "New" prefixes both New Delhi (IN) and New York (US); country decides.
        assert await mixed_repo.find_district("New", country="IN") == ("New Delhi", "Delhi")
        assert await mixed_repo.find_district("New", country="US") == ("New York", "New York")


class TestPincodeLookup:
    async def test_it_returns_every_area_for_a_pincode(self, repo: SqlLocationRepository) -> None:
        found = await repo.find_by_pincode("302017")
        assert [loc.area for loc in found] == ["Malviya Nagar", "Malviya Nagar Colony"]
        assert all(loc.district == "Jaipur" and loc.state == "Rajasthan" for loc in found)

    async def test_a_padded_pincode_is_stripped(self, repo: SqlLocationRepository) -> None:
        assert [loc.area for loc in await repo.find_by_pincode("  302021 ")] == ["Vaishali Nagar"]

    async def test_an_unknown_pincode_returns_nothing(self, repo: SqlLocationRepository) -> None:
        assert await repo.find_by_pincode("999999") == []


class TestAreaAutocomplete:
    async def test_prefix_matches_rank_above_substring_matches(
        self, repo: SqlLocationRepository
    ) -> None:
        found = await repo.search_areas("malviya", limit=10)
        areas = [loc.area for loc in found]
        # Both prefix hits come before the mid-word "Kishangarh Malviya".
        assert areas == ["Malviya Nagar", "Malviya Nagar Colony", "Kishangarh Malviya"]

    async def test_it_is_case_insensitive(self, repo: SqlLocationRepository) -> None:
        assert [loc.area for loc in await repo.search_areas("VAISHALI", limit=5)] == [
            "Vaishali Nagar"
        ]

    async def test_the_limit_is_respected(self, repo: SqlLocationRepository) -> None:
        assert len(await repo.search_areas("a", limit=2)) <= 2

    async def test_a_blank_query_returns_nothing(self, repo: SqlLocationRepository) -> None:
        assert await repo.search_areas("   ", limit=5) == []


class TestDistrictExpansion:
    async def test_it_lists_a_districts_localities_case_insensitively(
        self, repo: SqlLocationRepository
    ) -> None:
        found = await repo.list_by_district("jaipur", "RAJASTHAN")
        assert {loc.area for loc in found} == {
            "Malviya Nagar",
            "Malviya Nagar Colony",
            "Vaishali Nagar",
            "Kishangarh Malviya",
        }

    async def test_it_does_not_cross_state_lines(self, repo: SqlLocationRepository) -> None:
        # A district name only means something within its state.
        assert await repo.list_by_district("Jaipur", "Delhi") == []

    async def test_count_returns_the_total(self, repo: SqlLocationRepository) -> None:
        assert await repo.count() == len(_ROWS)


class TestCoordinates:
    async def test_coordinates_round_trip_through_the_mapper(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        [row] = await geo_repo.find_by_pincode("302017")
        assert row.latitude == pytest.approx(26.8560)
        assert row.longitude == pytest.approx(75.8100)

    async def test_a_row_without_a_coordinate_maps_to_none(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        [row] = await geo_repo.find_by_pincode("302099")
        assert row.latitude is None
        assert row.longitude is None


class TestOriginResolution:
    async def test_a_pincode_resolves_to_its_coordinate(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        origin = await _origin(geo_repo, "302001")
        assert origin.latitude == pytest.approx(26.9124)
        assert origin.longitude == pytest.approx(75.7873)
        assert (origin.district, origin.state) == ("Jaipur", "Rajasthan")

    async def test_a_pincode_folded_into_the_location_still_resolves(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        # The extension submits "Area, District 302017"; the pincode wins.
        origin = await _origin(geo_repo, "Malviya Nagar, Jaipur 302017")
        assert origin.latitude == pytest.approx(26.8560)
        assert origin.longitude == pytest.approx(75.8100)

    async def test_a_bare_city_name_resolves_to_a_representative_coordinate(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        origin = await _origin(geo_repo, "Jaipur")
        assert origin.district == "Jaipur"
        assert origin.state == "Rajasthan"
        assert origin.latitude == pytest.approx(26.9124)  # the GPO, its smallest pincode

    async def test_an_area_name_resolves_when_no_district_matches(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        origin = await _origin(geo_repo, "Malviya Nagar")
        assert origin.latitude == pytest.approx(26.8560)
        assert origin.district == "Jaipur"

    async def test_an_unknown_location_resolves_to_none(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        assert await geo_repo.origin_of("Atlantis") is None

    async def test_a_pincode_with_no_coordinate_resolves_to_none(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        # 302099 exists but was seeded without a coordinate: not a valid origin.
        assert await geo_repo.origin_of("302099") is None


class TestNearestAreas:
    async def test_city_first_ranks_the_origins_own_district_by_distance(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        origin = await _origin(geo_repo, "302001")
        found = await geo_repo.nearest_areas(
            origin, limit=10, exclude=set(), same_district="Jaipur"
        )
        # Only Jaipur localities, nearest first; the coordinate-less row is absent.
        assert [loc.area for loc in found] == [
            "Jaipur GPO",
            "Vaishali Nagar",
            "Jhotwara",
            "Malviya Nagar",
        ]

    async def test_excluded_keys_are_dropped(self, geo_repo: SqlLocationRepository) -> None:
        origin = await _origin(geo_repo, "302001")
        found = await geo_repo.nearest_areas(
            origin,
            limit=10,
            exclude={"jaipur gpo|jaipur", "vaishali nagar|jaipur"},
            same_district="Jaipur",
        )
        assert [loc.area for loc in found] == ["Jhotwara", "Malviya Nagar"]

    async def test_beyond_the_city_it_reaches_a_neighbouring_district(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        origin = await _origin(geo_repo, "302001")
        found = await geo_repo.nearest_areas(
            origin, limit=10, exclude=set(), same_district=None, max_radius_km=100
        )
        areas = [loc.area for loc in found]
        assert "Dausa Town" in areas  # ~54 km, within the radius, different district
        assert "Fort" not in areas  # Mumbai ~900 km, beyond the radius

    async def test_the_radius_bounds_how_far_it_reaches(
        self, geo_repo: SqlLocationRepository
    ) -> None:
        origin = await _origin(geo_repo, "302001")
        found = await geo_repo.nearest_areas(
            origin, limit=10, exclude=set(), same_district=None, max_radius_km=10
        )
        # A 10 km radius keeps only the Jaipur cluster; Dausa (~54 km) drops out.
        assert {loc.area for loc in found} == {
            "Jaipur GPO",
            "Vaishali Nagar",
            "Jhotwara",
            "Malviya Nagar",
        }

    async def test_the_limit_is_respected(self, geo_repo: SqlLocationRepository) -> None:
        origin = await _origin(geo_repo, "302001")
        found = await geo_repo.nearest_areas(
            origin, limit=2, exclude={"jaipur gpo|jaipur"}, same_district="Jaipur"
        )
        assert [loc.area for loc in found] == ["Vaishali Nagar", "Jhotwara"]


def _write_seed(path: Path, rows: list[tuple[str, str, str, str]]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["pincode", "area", "district", "state"])
        writer.writerows(rows)


def _write_geo_seed(path: Path, rows: list[tuple[str, str, str, str, float, float]]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["pincode", "area", "district", "state", "latitude", "longitude"])
        writer.writerows(rows)


class TestSeeder:
    async def test_it_loads_the_seed_into_an_empty_table(
        self, database: Database, tmp_path: Path
    ) -> None:
        seed = tmp_path / "seed.csv.gz"
        _write_seed(seed, _ROWS)

        inserted = await seed_locations(database.session_factory, seed_files=[seed])

        assert inserted == len(_ROWS)
        assert await SqlLocationRepository(database.session_factory).count() == len(_ROWS)

    async def test_it_skips_when_already_populated(
        self, database: Database, tmp_path: Path
    ) -> None:
        seed = tmp_path / "seed.csv.gz"
        _write_seed(seed, _ROWS)
        await seed_locations(database.session_factory, seed_files=[seed])

        again = await seed_locations(database.session_factory, seed_files=[seed])

        assert again == 0  # idempotent: no duplicate load
        assert await SqlLocationRepository(database.session_factory).count() == len(_ROWS)

    async def test_force_reseeds_from_scratch(self, database: Database, tmp_path: Path) -> None:
        seed = tmp_path / "seed.csv.gz"
        _write_seed(seed, _ROWS)
        await seed_locations(database.session_factory, seed_files=[seed])

        smaller = tmp_path / "smaller.csv.gz"
        _write_seed(smaller, _ROWS[:2])
        reinserted = await seed_locations(
            database.session_factory, seed_files=[smaller], force=True
        )

        assert reinserted == 2
        assert await SqlLocationRepository(database.session_factory).count() == 2

    async def test_a_seed_with_coordinates_loads_them(
        self, database: Database, tmp_path: Path
    ) -> None:
        seed = tmp_path / "geo.csv.gz"
        _write_geo_seed(seed, [("302017", "Malviya Nagar", "Jaipur", "Rajasthan", 26.856, 75.81)])

        await seed_locations(database.session_factory, seed_files=[seed])

        [row] = await SqlLocationRepository(database.session_factory).find_by_pincode("302017")
        assert row.latitude == pytest.approx(26.856)
        assert row.longitude == pytest.approx(75.81)

    async def test_a_legacy_seed_without_coordinates_still_loads(
        self, database: Database, tmp_path: Path
    ) -> None:
        # The four-column seed predates Milestone 5; it must load with null coords.
        seed = tmp_path / "legacy.csv.gz"
        _write_seed(seed, _ROWS[:1])

        await seed_locations(database.session_factory, seed_files=[seed])

        [row] = await SqlLocationRepository(database.session_factory).find_by_pincode("302017")
        assert row.latitude is None
        assert row.longitude is None
