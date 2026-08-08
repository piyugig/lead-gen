#!/usr/bin/env python
"""Rebuild the bundled location seeds with GeoNames coordinates (Milestone 5).

The nearest-first search expansion ranks localities by distance, which needs a
coordinate per row. This tool joins ``latitude``/``longitude`` from the free
GeoNames postal dumps onto the *existing* seeds by pincode -- so the curated
names/districts are preserved and only two columns are added -- and rewrites the
gzipped CSVs the seeder loads.

For each seed row the coordinate is, in order of preference:

1. an exact ``(pincode, place-name)`` match in the GeoNames dump (best; usually
   hits for US ZIPs, whose place names line up);
2. otherwise the centroid (mean lat/lon) of every GeoNames entry for that pincode
   -- localities sharing a pincode sit close together, so the centroid is a fine
   anchor for ranking (this is the common case for India);
3. otherwise blank -- the row keeps null coordinates and never ranks in a nearest
   query until a better dump is available.

Usage::

    python scripts/build_location_seeds.py                    # download, rebuild
    python scripts/build_location_seeds.py --geonames-dir DIR # reuse cached IN.txt/US.txt

GeoNames postal data is CC-BY (https://download.geonames.org/export/zip/). The
columns are tab-separated: country, postal_code, place, admin1, admin1_code,
admin2, admin2_code, admin3, admin3_code, latitude, longitude, accuracy.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

_SEEDS_DIR = Path(__file__).resolve().parent.parent / "backend" / "app" / "infrastructure" / "db" / "seeds"  # noqa: E501
_GEONAMES_URL = "https://download.geonames.org/export/zip/{country}.zip"

# (bundled seed file, GeoNames country code) pairs, mirroring seed_locations.SEED_FILES.
_SEEDS: tuple[tuple[str, str], ...] = (
    ("india_pincodes.csv.gz", "IN"),
    ("us_zips.csv.gz", "US"),
)

# GeoNames column indices used from the tab-separated dump.
_GN_POSTAL = 1
_GN_PLACE = 2
_GN_LAT = 9
_GN_LON = 10

_OUTPUT_HEADER = ["pincode", "area", "district", "state", "latitude", "longitude"]

# A pincode -> [sum_lat, sum_lon, count] accumulator, for the centroid.
_Centroid = dict[str, list[float]]
# A (pincode, casefolded place) -> (lat, lon) map, for the exact match.
_Exact = dict[tuple[str, str], tuple[float, float]]


def _geonames_text(country: str, geonames_dir: Path | None) -> str:
    """Return the raw GeoNames dump text for a country, cached or downloaded."""
    if geonames_dir is not None:
        cached = geonames_dir / f"{country}.txt"
        if cached.exists():
            print(f"  using cached {cached}")
            return cached.read_text(encoding="utf-8")
    url = _GEONAMES_URL.format(country=country)
    print(f"  downloading {url}")
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed GeoNames host
        payload = response.read()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.read(f"{country}.txt").decode("utf-8")


def _index_geonames(text: str) -> tuple[_Centroid, _Exact]:
    """Build the centroid and exact-match lookups from a GeoNames dump."""
    centroid: _Centroid = {}
    exact: _Exact = {}
    for line in text.splitlines():
        cols = line.split("\t")
        if len(cols) <= _GN_LON:
            continue
        postal = cols[_GN_POSTAL].strip()
        try:
            lat, lon = float(cols[_GN_LAT]), float(cols[_GN_LON])
        except ValueError:
            continue
        acc = centroid.setdefault(postal, [0.0, 0.0, 0.0])
        acc[0] += lat
        acc[1] += lon
        acc[2] += 1
        key = (postal, cols[_GN_PLACE].strip().casefold())
        exact.setdefault(key, (lat, lon))
    return centroid, exact


def _coord_for(
    pincode: str, area: str, centroid: _Centroid, exact: _Exact
) -> tuple[str, str]:
    """The best (latitude, longitude) strings for a seed row, or ("", "")."""
    hit = exact.get((pincode, area.casefold()))
    if hit is None:
        acc = centroid.get(pincode)
        if acc is not None and acc[2] > 0:
            hit = (acc[0] / acc[2], acc[1] / acc[2])
    if hit is None:
        return "", ""
    return f"{hit[0]:.5f}", f"{hit[1]:.5f}"


def _rebuild_seed(seed_path: Path, centroid: _Centroid, exact: _Exact) -> tuple[int, int]:
    """Rewrite one seed with coordinates; return (rows, rows_with_coords)."""
    with gzip.open(seed_path, "rt", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    total = matched = 0
    tmp = seed_path.with_suffix(".tmp.gz")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(_OUTPUT_HEADER)
        for row in rows:
            pincode = (row["pincode"] or "").strip()
            area = (row["area"] or "").strip()
            lat, lon = _coord_for(pincode, area, centroid, exact)
            writer.writerow(
                [pincode, area, (row["district"] or "").strip(), (row["state"] or "").strip(), lat, lon]
            )
            total += 1
            if lat:
                matched += 1
    tmp.replace(seed_path)
    return total, matched


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild location seeds with GeoNames coordinates.")
    parser.add_argument(
        "--geonames-dir",
        type=Path,
        default=None,
        help="Directory holding cached IN.txt / US.txt dumps (else they are downloaded).",
    )
    args = parser.parse_args()

    if not _SEEDS_DIR.is_dir():
        print(f"Seeds directory not found: {_SEEDS_DIR}", file=sys.stderr)
        return 1

    work_dir = args.geonames_dir
    with tempfile.TemporaryDirectory() as _tmp:
        for seed_name, country in _SEEDS:
            seed_path = _SEEDS_DIR / seed_name
            if not seed_path.exists():
                print(f"  skipping missing seed {seed_path}", file=sys.stderr)
                continue
            print(f"{country}: {seed_name}")
            text = _geonames_text(country, work_dir)
            centroid, exact = _index_geonames(text)
            total, matched = _rebuild_seed(seed_path, centroid, exact)
            pct = (100 * matched / total) if total else 0
            print(f"  {matched}/{total} rows geocoded ({pct:.1f}%) -> {seed_path}")
    print("Done. Reseed the durable DB with: python -m app.infrastructure.db.seed_locations --force")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
