"""The OpenStreetMap (Overpass) provider -- a free, legal, browser-free source.

Milestone 3. Unlike the Google Maps provider it drives no browser: a location is
geocoded via Nominatim and a POI query is run against the Overpass API inside that
area, then the JSON is parsed into `RawBusiness`. Built in three modules, each in
its own file in the shape every provider copies:

* `categories.py` -- pure data: the category -> OSM tag map (Module A1).
* `geocode.py` / `overpass.py` / `parser.py` -- geocoding, the Overpass query, and
  JSON -> `RawBusiness` (Module A2).
* `provider.py` -- `OpenStreetMapScraper`, the `ScraperPort` (Module A3).

Every OSM-specific assumption stays inside this package; the shared modules it uses
remain provider-agnostic. A1 ships the category map only.
"""

from app.modules.scraping.providers.openstreetmap.categories import (
    OsmTag,
    is_mapped,
    tags_for_category,
)
from app.modules.scraping.providers.openstreetmap.geocode import GeoArea, NominatimGeocoder
from app.modules.scraping.providers.openstreetmap.overpass import (
    OverpassClient,
    build_overpass_query,
)
from app.modules.scraping.providers.openstreetmap.parser import parse_elements
from app.modules.scraping.providers.openstreetmap.provider import OpenStreetMapScraper

__all__ = [
    "GeoArea",
    "NominatimGeocoder",
    "OpenStreetMapScraper",
    "OsmTag",
    "OverpassClient",
    "build_overpass_query",
    "is_mapped",
    "parse_elements",
    "tags_for_category",
]
