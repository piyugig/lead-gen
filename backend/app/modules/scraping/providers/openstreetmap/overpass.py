"""Building and running an Overpass POI query (Module A2).

Overpass answers "which POIs of these tags sit inside this box?". This module has
two halves, kept apart so the tricky bit is testable without a network:

* `build_overpass_query` -- pure Overpass QL generation from a `GeoArea`, the OSM
  tags to match (or a name fallback), and the caps. This is the one place that
  knows Overpass's bounding-box ordering and string-escaping rules.
* `OverpassClient` -- transport-thin: it posts the query through the shared
  `HttpClientPort` and returns the raw element list, leaving the element->`Lead`
  translation to `parser.py`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

from app.core.logging_config import get_logger
from app.domain.ports.http_client import HttpClientPort
from app.modules.scraping.providers.openstreetmap._transport import OVERPASS_THROTTLE, fetch_json
from app.modules.scraping.providers.openstreetmap.categories import OsmTag
from app.modules.scraping.providers.openstreetmap.geocode import GeoArea

logger = get_logger(__name__)


def build_overpass_query(
    area: GeoArea,
    tags: Sequence[OsmTag],
    *,
    name_query: str | None,
    max_elements: int,
    timeout_s: int,
) -> str:
    """Return the Overpass QL for POIs in `area` matching `tags` (or `name_query`).

    Each tag (or the name fallback) is searched across nodes, ways and relations,
    because a business may be mapped as any of the three. `out center` yields a
    single coordinate for ways/relations so every result has a location. Exactly
    one of `tags` or `name_query` must be given -- an empty query would return the
    whole box.
    """
    if not tags and not name_query:
        raise ValueError("build_overpass_query needs either tags or a name_query")

    # Overpass bbox order is (south, west, north, east).
    bbox = f"{area.south:.7f},{area.west:.7f},{area.north:.7f},{area.east:.7f}"
    selectors = [_tag_selector(tag) for tag in tags] if tags else [_name_selector(name_query or "")]

    lines: list[str] = []
    for selector in selectors:
        for kind in ("node", "way", "relation"):
            lines.append(f"  {kind}{selector}({bbox});")
    body = "\n".join(lines)
    return f"[out:json][timeout:{timeout_s}];\n(\n{body}\n);\nout center {max_elements};"


class OverpassClient:
    """Runs an Overpass query and returns its raw elements."""

    def __init__(self, http_client: HttpClientPort, *, base_url: str) -> None:
        self._http_client = http_client
        self._base_url = base_url

    async def fetch_elements(self, query: str) -> list[dict[str, Any]]:
        """Run `query` and return its ``elements`` list (empty when there are none).

        Transport/upstream failures propagate as the typed errors from
        `_transport.fetch_json`; a 200 with no elements is simply an empty list.
        """
        url = f"{self._base_url}?{urlencode({'data': query})}"
        async with OVERPASS_THROTTLE.slot():
            payload = await fetch_json(self._http_client, url, service="overpass")
        elements = payload.get("elements") if isinstance(payload, dict) else None
        if not isinstance(elements, list):
            return []
        logger.info("Overpass returned elements.", extra={"count": len(elements)})
        return [element for element in elements if isinstance(element, dict)]


def _ql_escape(value: str) -> str:
    """Escape a value for an Overpass QL double-quoted string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _tag_selector(tag: OsmTag) -> str:
    return f'["{_ql_escape(tag.key)}"="{_ql_escape(tag.value)}"]'


def _name_selector(name: str) -> str:
    # Match the category as a literal, case-insensitive substring of the name:
    # re.escape neutralises regex metacharacters, then QL-escape for the string.
    pattern = _ql_escape(re.escape(name.strip()))
    return f'["name"~"{pattern}",i]'
