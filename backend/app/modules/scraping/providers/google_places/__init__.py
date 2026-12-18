"""The Google Places API (New) provider -- Google's place data, without a browser.

The Google Maps provider renders and scrolls a Maps page in Chromium: slow (minutes
per area), memory-hungry, and one CAPTCHA away from a dead sweep. This provider asks
the official Places API (New) Text Search instead: one JSON request returns up to 20
places, phone and website included, in about a second. It costs money per request,
which is why the request volume is capped by configuration (`google_places`).

* `client.py` -- the Text Search call, its field mask, error mapping and day budget.
* `parser.py` -- one API place -> `RawBusiness` (pure).
* `provider.py` -- `GooglePlacesScraper`, the `ScraperPort`.
"""

from app.modules.scraping.providers.google_places.client import (
    DailyRequestBudget,
    PlacesPage,
    PlacesTextSearchClient,
)
from app.modules.scraping.providers.google_places.parser import parse_place
from app.modules.scraping.providers.google_places.provider import GooglePlacesScraper

__all__ = [
    "DailyRequestBudget",
    "GooglePlacesScraper",
    "PlacesPage",
    "PlacesTextSearchClient",
    "parse_place",
]
