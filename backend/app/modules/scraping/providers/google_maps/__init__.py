"""The Google Maps provider -- the reference `ScraperPort` implementation.

Three files, each with one job, in the shape every future provider copies:

* `selectors.py` -- pure data: the search URL, structural selectors, field map,
  and page-state signatures. The one file edited when Google changes its markup.
* `parser.py` -- `parse_snapshot(html) -> list[RawBusiness]`, browser-free and
  fixture-tested; the generic extractor plus Google-specific quirks.
* `provider.py` -- `GoogleMapsScraper`, a thin `ScraperPort` that builds the URL
  and navigation plan, drives `paginate` + `ResultCollector`, and translates
  engine/DOM signals into domain errors.

Every Google-specific assumption stays inside this package; the shared modules it
uses remain provider-agnostic.
"""

from app.modules.scraping.providers.google_maps.provider import GoogleMapsScraper

__all__ = ["GoogleMapsScraper"]
