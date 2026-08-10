"""Turning Overpass elements into `RawBusiness` records (Module A2).

Browser-free and pure: it takes the JSON elements Overpass returned and maps each
to a `RawBusiness`, exactly as the Google Maps parser maps HTML cards. Every
OSM-specific assumption -- which tags hold the phone, how an address is assembled,
where the coordinates live for a way vs a node -- stays here. Values are left raw
(a phone is not normalised to E.164 here); `build_lead` does that downstream, so a
single malformed field never loses the whole record.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.domain.entities import RawBusiness
from app.domain.enums import SourceType

# Tag keys checked, in order, for a phone and a website; the first present wins.
_PHONE_KEYS = ("phone", "contact:phone", "contact:mobile")
_WEBSITE_KEYS = ("website", "contact:website", "url")


def parse_elements(elements: Sequence[Mapping[str, Any]]) -> list[RawBusiness]:
    """Map Overpass elements to `RawBusiness`, skipping the unusable ones.

    An element with no `name` tag is dropped: a nameless POI is not a lead. Order
    is preserved so the collector's cap keeps the first-seen results.
    """
    businesses: list[RawBusiness] = []
    for element in elements:
        business = _parse_element(element)
        if business is not None:
            businesses.append(business)
    return businesses


def _parse_element(element: Mapping[str, Any]) -> RawBusiness | None:
    tags = element.get("tags")
    if not isinstance(tags, Mapping):
        return None
    name = str(tags.get("name", "")).strip()
    if not name:
        return None

    latitude, longitude = _coordinates(element)
    return RawBusiness(
        source=SourceType.OPEN_STREET_MAP,
        name=name,
        source_ref=_source_ref(element),
        raw_phone=_first(tags, _PHONE_KEYS),
        raw_website=_first(tags, _WEBSITE_KEYS),
        address=_address(tags),
        city=_clean(tags.get("addr:city")),
        state=_clean(tags.get("addr:state")),
        postal_code=_clean(tags.get("addr:postcode")),
        latitude=latitude,
        longitude=longitude,
    )


def _source_ref(element: Mapping[str, Any]) -> str | None:
    """The stable OSM identity, e.g. ``"node/240109189"`` -- the strongest dedup key."""
    osm_type = element.get("type")
    osm_id = element.get("id")
    if osm_type is None or osm_id is None:
        return None
    return f"{osm_type}/{osm_id}"


def _coordinates(element: Mapping[str, Any]) -> tuple[float | None, float | None]:
    """A node carries lat/lon directly; a way/relation carries a computed centre."""
    if "lat" in element and "lon" in element:
        return _as_float(element.get("lat")), _as_float(element.get("lon"))
    centre = element.get("center")
    if isinstance(centre, Mapping):
        return _as_float(centre.get("lat")), _as_float(centre.get("lon"))
    return None, None


def _address(tags: Mapping[str, Any]) -> str | None:
    """Assemble a readable address from the OSM ``addr:*`` tags, or `None`."""
    street = _clean(tags.get("addr:street"))
    house = _clean(tags.get("addr:housenumber"))
    # Joined rather than interpolated: a street with no house number is the
    # common case in OSM, and an f-string renders that missing value as the
    # literal text "None", which .strip() does not remove -- producing
    # addresses like "None Prince Road, Jaipur". The house number is still
    # only emitted alongside a street, since it means nothing on its own.
    line = " ".join(part for part in (house, street) if part) if street else None
    parts = [
        line,
        _clean(tags.get("addr:suburb")) or _clean(tags.get("addr:neighbourhood")),
        _clean(tags.get("addr:city")),
        _clean(tags.get("addr:postcode")),
    ]
    joined = ", ".join(part for part in parts if part)
    return joined or None


def _first(tags: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    for key in keys:
        value = _clean(tags.get(key))
        if value:
            return value
    return None


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
