"""One Places API (New) `Place` -> `RawBusiness`. Pure, no I/O.

Only what the field mask in `client.py` asks for is read. A place with no display
name is unusable and dropped; one Google reports as permanently closed is not a
lead and is dropped too. Everything else is optional and passed on raw: the lead
builder parses the phone into E.164 and validates the website.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.domain.entities import RawBusiness
from app.domain.enums import SourceType

_CLOSED = "CLOSED_PERMANENTLY"

# addressComponents type -> the RawBusiness field it fills. The first component of
# a type wins. "locality" is the city; some places only carry a postal town.
_CITY_TYPES = ("locality", "postal_town", "administrative_area_level_3")


def parse_place(place: Mapping[str, Any], *, category: str | None = None) -> RawBusiness | None:
    """Build a `RawBusiness` from one API place, or None if it is not a lead."""
    name = _text(place.get("displayName"))
    if not name:
        return None
    if place.get("businessStatus") == _CLOSED:
        return None

    components = _components(place.get("addressComponents"))
    raw_location = place.get("location")
    location: Mapping[str, Any] = raw_location if isinstance(raw_location, Mapping) else {}
    extra: dict[str, str] = {}
    maps_url = _str(place.get("googleMapsUri"))
    if maps_url:
        extra["place_url"] = maps_url
    status = _str(place.get("businessStatus"))
    if status:
        extra["business_status"] = status

    return RawBusiness(
        source=SourceType.GOOGLE_PLACES,
        name=name,
        source_ref=_str(place.get("id")),
        category=_text(place.get("primaryTypeDisplayName")) or category,
        raw_phone=_str(place.get("internationalPhoneNumber"))
        or _str(place.get("nationalPhoneNumber")),
        raw_website=_str(place.get("websiteUri")),
        address=_str(place.get("formattedAddress")),
        city=next((components[t] for t in _CITY_TYPES if t in components), None),
        state=components.get("administrative_area_level_1"),
        postal_code=components.get("postal_code"),
        country=components.get("country"),
        latitude=_float(location.get("latitude")),
        longitude=_float(location.get("longitude")),
        rating=_float(place.get("rating")),
        reviews_count=_int(place.get("userRatingCount")),
        extra=extra,
    )


def _components(raw: Any) -> dict[str, str]:
    """addressComponents -> {type: longText}, first component of each type wins."""
    found: dict[str, str] = {}
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        return found
    for component in raw:
        if not isinstance(component, Mapping):
            continue
        text = _str(component.get("longText"))
        types = component.get("types")
        if not text or not isinstance(types, Sequence) or isinstance(types, str):
            continue
        for kind in types:
            if isinstance(kind, str):
                found.setdefault(kind, text)
    return found


def _text(raw: Any) -> str | None:
    """A LocalizedText ({"text": ..., "languageCode": ...}) -> its text."""
    if isinstance(raw, Mapping):
        return _str(raw.get("text"))
    return None


def _str(raw: Any) -> str | None:
    if isinstance(raw, str):
        stripped = raw.strip()
        return stripped or None
    return None


def _float(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return float(raw)


def _int(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return int(raw)
