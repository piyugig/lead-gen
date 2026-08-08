"""Mapping business categories to OpenStreetMap tags.

Overpass is queried by *tag*, not by free text: "dentist" must become
``amenity=dentist`` before it can find anything. This module owns that translation
for the OpenStreetMap provider (Milestone 3) -- a curated, data-driven map from the
categories a user types (the same vocabulary the `/categories` catalogue offers) to
the OSM tags that identify them, with common synonyms folded in.

It is pure and provider-local: no Google-Maps or Overpass-transport concerns leak in
here, and nothing else in the codebase depends on OSM's tagging scheme. A category
with no mapping returns no tags, and the caller (the query builder, Module A2) falls
back to a name search -- weak, but never silently empty.

Reference: the OpenStreetMap wiki "Map features" tag list.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class OsmTag:
    """One OpenStreetMap ``key=value`` tag, e.g. ``amenity=dentist``.

    A category resolves to one or more of these; the query builder ORs them so a
    "clinic" search matches whichever tag a given POI happens to carry.
    """

    key: str
    value: str


# A curated category -> OSM tag map. Keys are casefolded; synonyms point at the
# same tag so "chemist", "pharmacy", and "medical store" all resolve alike. Kept
# deliberately explicit (data, not cleverness) so adding a category is a one-line
# edit and the mapping is auditable against the OSM wiki.
_CATEGORY_TAGS: dict[str, tuple[OsmTag, ...]] = {
    # -- Health --------------------------------------------------------------
    "dentist": (OsmTag("amenity", "dentist"),),
    "dental clinic": (OsmTag("amenity", "dentist"),),
    "doctor": (OsmTag("amenity", "doctors"),),
    "doctors": (OsmTag("amenity", "doctors"),),
    "physician": (OsmTag("amenity", "doctors"),),
    "hospital": (OsmTag("amenity", "hospital"),),
    "clinic": (OsmTag("amenity", "clinic"), OsmTag("amenity", "doctors")),
    "nursing home": (OsmTag("amenity", "clinic"),),
    "pharmacy": (OsmTag("amenity", "pharmacy"),),
    "chemist": (OsmTag("amenity", "pharmacy"),),
    "medical store": (OsmTag("amenity", "pharmacy"),),
    "veterinary": (OsmTag("amenity", "veterinary"),),
    "vet": (OsmTag("amenity", "veterinary"),),
    "optician": (OsmTag("shop", "optician"),),
    "optical": (OsmTag("shop", "optician"),),
    "physiotherapist": (OsmTag("healthcare", "physiotherapist"),),
    # -- Food & drink --------------------------------------------------------
    "restaurant": (OsmTag("amenity", "restaurant"),),
    "cafe": (OsmTag("amenity", "cafe"),),
    "coffee shop": (OsmTag("amenity", "cafe"),),
    "fast food": (OsmTag("amenity", "fast_food"),),
    "bakery": (OsmTag("shop", "bakery"),),
    "sweet shop": (OsmTag("shop", "confectionery"),),
    "confectionery": (OsmTag("shop", "confectionery"),),
    "bar": (OsmTag("amenity", "bar"),),
    "pub": (OsmTag("amenity", "pub"),),
    "ice cream": (OsmTag("amenity", "ice_cream"),),
    # -- Beauty & wellness ---------------------------------------------------
    "gym": (OsmTag("leisure", "fitness_centre"),),
    "fitness centre": (OsmTag("leisure", "fitness_centre"),),
    "fitness center": (OsmTag("leisure", "fitness_centre"),),
    "salon": (OsmTag("shop", "hairdresser"),),
    "hair salon": (OsmTag("shop", "hairdresser"),),
    "beauty parlour": (OsmTag("shop", "beauty"),),
    "beauty parlor": (OsmTag("shop", "beauty"),),
    "beauty salon": (OsmTag("shop", "beauty"),),
    "spa": (OsmTag("leisure", "spa"),),
    # -- Lodging -------------------------------------------------------------
    "hotel": (OsmTag("tourism", "hotel"),),
    "guest house": (OsmTag("tourism", "guest_house"),),
    "hostel": (OsmTag("tourism", "hostel"),),
    # -- Education -----------------------------------------------------------
    "school": (OsmTag("amenity", "school"),),
    "college": (OsmTag("amenity", "college"),),
    "university": (OsmTag("amenity", "university"),),
    "coaching": (OsmTag("amenity", "school"),),
    "kindergarten": (OsmTag("amenity", "kindergarten"),),
    "playschool": (OsmTag("amenity", "kindergarten"),),
    "library": (OsmTag("amenity", "library"),),
    # -- Money ---------------------------------------------------------------
    "bank": (OsmTag("amenity", "bank"),),
    "atm": (OsmTag("amenity", "atm"),),
    # -- Retail --------------------------------------------------------------
    "supermarket": (OsmTag("shop", "supermarket"),),
    "grocery": (OsmTag("shop", "convenience"), OsmTag("shop", "supermarket")),
    "kirana": (OsmTag("shop", "convenience"),),
    "general store": (OsmTag("shop", "convenience"),),
    "clothing": (OsmTag("shop", "clothes"),),
    "clothes": (OsmTag("shop", "clothes"),),
    "garment": (OsmTag("shop", "clothes"),),
    "footwear": (OsmTag("shop", "shoes"),),
    "shoe shop": (OsmTag("shop", "shoes"),),
    "jewellery": (OsmTag("shop", "jewelry"),),
    "jeweller": (OsmTag("shop", "jewelry"),),
    "hardware": (OsmTag("shop", "hardware"),),
    "furniture": (OsmTag("shop", "furniture"),),
    "mobile shop": (OsmTag("shop", "mobile_phone"),),
    "mobile phone": (OsmTag("shop", "mobile_phone"),),
    "electronics": (OsmTag("shop", "electronics"),),
    "bookstore": (OsmTag("shop", "books"),),
    "book shop": (OsmTag("shop", "books"),),
    "stationery": (OsmTag("shop", "stationery"),),
    "florist": (OsmTag("shop", "florist"),),
    "laundry": (OsmTag("shop", "laundry"),),
    "dry cleaner": (OsmTag("shop", "dry_cleaning"),),
    # -- Automotive ----------------------------------------------------------
    "car repair": (OsmTag("shop", "car_repair"),),
    "car garage": (OsmTag("shop", "car_repair"),),
    "car dealer": (OsmTag("shop", "car"),),
    "petrol pump": (OsmTag("amenity", "fuel"),),
    "fuel station": (OsmTag("amenity", "fuel"),),
    "gas station": (OsmTag("amenity", "fuel"),),
    # -- Services & trades ---------------------------------------------------
    "electrician": (OsmTag("craft", "electrician"),),
    "plumber": (OsmTag("craft", "plumber"),),
    "carpenter": (OsmTag("craft", "carpenter"),),
    "photographer": (OsmTag("craft", "photographer"),),
    "real estate": (OsmTag("office", "estate_agent"),),
    "property dealer": (OsmTag("office", "estate_agent"),),
    "travel agent": (OsmTag("shop", "travel_agency"),),
    "travel agency": (OsmTag("shop", "travel_agency"),),
    # -- IT / professional services ------------------------------------------
    "it company": (OsmTag("office", "it"), OsmTag("office", "company")),
    "it services": (OsmTag("office", "it"),),
    "it": (OsmTag("office", "it"),),
    "software company": (OsmTag("office", "software"), OsmTag("office", "it")),
    "software": (OsmTag("office", "software"), OsmTag("office", "it")),
    "web design": (OsmTag("office", "it"),),
    "web development": (OsmTag("office", "it"),),
    "digital agency": (OsmTag("office", "it"), OsmTag("office", "advertising_agency")),
    "marketing agency": (OsmTag("office", "advertising_agency"),),
    "consulting": (OsmTag("office", "consulting"),),
    "accountant": (OsmTag("office", "accountant"),),
    "lawyer": (OsmTag("office", "lawyer"),),
    "architect": (OsmTag("office", "architect"),),
    "insurance": (OsmTag("office", "insurance"),),
    # -- Civic ---------------------------------------------------------------
    "cinema": (OsmTag("amenity", "cinema"),),
    "police station": (OsmTag("amenity", "police"),),
    "post office": (OsmTag("amenity", "post_office"),),
}


def tags_for_category(category: str) -> tuple[OsmTag, ...]:
    """Return the OSM tags a category maps to, or ``()`` when it is unmapped.

    Matching is case- and whitespace-insensitive. An empty result is the caller's
    signal to fall back to a name search rather than a tag filter, so an unmapped
    category still yields *some* attempt instead of a silently empty query.
    """
    return _CATEGORY_TAGS.get(category.strip().casefold(), ())


def is_mapped(category: str) -> bool:
    """Whether a category has an explicit OSM tag mapping (vs. the name fallback)."""
    return bool(tags_for_category(category))
