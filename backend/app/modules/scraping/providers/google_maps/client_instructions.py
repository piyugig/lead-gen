"""Serialise the Google Maps contract for a client to execute (Milestone 7, D4).

The extension ships the *algorithm* -- open the page, scroll the feed, read each
card, notice when the list stops growing -- and this module ships the *contract*
it operates on: the search URL, the structural selectors, the field map and the
text signatures that mark a blocked or empty page.

Why the split matters
---------------------
Manifest V3 forbids extensions from executing remotely-hosted code, so the
algorithm genuinely must live in the shipped bundle. Configuration is a different
thing entirely, and loading it from a server is the documented, sanctioned
pattern. Putting the selectors on this side of that line is what keeps a Google
markup change a **server-side edit to `selectors.py`**, exactly as it is today,
instead of an extension release waiting in a Chrome Web Store review queue --
which, for a paid product, would mean days of every customer's searches returning
nothing.

Nothing here is invented: every value is read from `selectors.py`, the single file
that has always been the one to edit when Google changes. Serialising it rather
than duplicating it is the point -- a second copy would drift, and the drift would
surface as an empty scrape rather than as a failing test.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.domain.entities import SearchQuery
from app.modules.scraping.extraction import FieldMap
from app.modules.scraping.providers.google_maps import selectors as sel

# Bumped when the *shape* of this payload changes, so a client can refuse a
# contract it does not understand rather than silently scraping nothing. The
# selector *values* changing is routine and needs no bump; the schema changing is
# not.
INSTRUCTIONS_VERSION = 1


def _field_map(field_map: FieldMap) -> list[dict[str, Any]]:
    """Flatten the field map into plain JSON the client can walk in order."""
    return [
        {
            "field": spec.field,
            "selectors": list(spec.selectors),
            "attribute": spec.attribute,
            "transform": spec.transform,
        }
        for spec in field_map
    ]


def google_maps_instructions(query: SearchQuery) -> Mapping[str, Any]:
    """Everything a browser needs to scrape one Google Maps search.

    Args:
        query: The search this instruction is for. The URL is built here rather
            than by the client so that URL construction -- including the language
            pin that keeps the text signatures below meaningful -- stays in one
            place and one language.
    """
    return {
        "version": INSTRUCTIONS_VERSION,
        "url": sel.build_search_url(query.term),
        "origin": sel.GOOGLE_MAPS_ORIGIN,
        # Structural selectors: what to scroll, what repeats, what ends the list,
        # and what to click away before any of it is visible.
        "feed": sel.RESULTS_FEED,
        "card": sel.RESULT_CARD,
        "end_sentinel": sel.END_SENTINEL,
        "consent_buttons": list(sel.CONSENT_BUTTONS),
        # How to read one card.
        "field_map": _field_map(sel.FIELD_MAP),
        # Text signatures. The client reports `no_results` or `blocked` rather than
        # guessing from an empty page, so an anti-bot wall is never mistaken for a
        # search that genuinely matched nothing.
        "signatures": {
            "no_results": list(sel.NO_RESULTS_SIGNATURES),
            "captcha": list(sel.CAPTCHA_SIGNATURES),
            "blocked": list(sel.BLOCK_SIGNATURES),
        },
        # The client stops at this many records; the server deduplicates and caps
        # again, because a client's count is a courtesy, not a guarantee.
        "max_results": query.max_results,
    }
