"""Tests for the OpenStreetMap category -> tag map (Milestone 3, Module A1).

Pure data + a lookup, so these assert the contract the Overpass query builder
(Module A2) relies on: known categories resolve to non-empty, well-formed tags;
synonyms agree; matching ignores case and surrounding whitespace; and an unmapped
category returns nothing (the builder's signal to fall back to a name search).
"""

from __future__ import annotations

import pytest

from app.modules.scraping.providers.openstreetmap.categories import (
    OsmTag,
    is_mapped,
    tags_for_category,
)

pytestmark = pytest.mark.unit


class TestKnownCategories:
    def test_dentist_maps_to_the_amenity_tag(self) -> None:
        assert tags_for_category("dentist") == (OsmTag("amenity", "dentist"),)

    def test_gym_maps_to_a_leisure_tag(self) -> None:
        assert tags_for_category("gym") == (OsmTag("leisure", "fitness_centre"),)

    def test_a_category_can_map_to_several_alternative_tags(self) -> None:
        # "clinic" is tagged inconsistently in OSM, so both candidates are offered.
        tags = tags_for_category("clinic")
        assert OsmTag("amenity", "clinic") in tags
        assert OsmTag("amenity", "doctors") in tags


class TestSynonyms:
    @pytest.mark.parametrize(
        "synonym",
        ["pharmacy", "chemist", "medical store"],
    )
    def test_pharmacy_synonyms_all_resolve_to_the_same_tag(self, synonym: str) -> None:
        assert tags_for_category(synonym) == (OsmTag("amenity", "pharmacy"),)


class TestMatchingIsForgiving:
    def test_matching_ignores_case(self) -> None:
        assert tags_for_category("DENTIST") == tags_for_category("dentist")

    def test_matching_ignores_surrounding_whitespace(self) -> None:
        assert tags_for_category("  cafe  ") == (OsmTag("amenity", "cafe"),)


class TestUnmapped:
    def test_an_unmapped_category_returns_no_tags(self) -> None:
        assert tags_for_category("astrologer") == ()

    def test_a_blank_category_returns_no_tags(self) -> None:
        assert tags_for_category("   ") == ()

    def test_is_mapped_reflects_the_lookup(self) -> None:
        assert is_mapped("dentist") is True
        assert is_mapped("astrologer") is False


class TestEveryMappingIsWellFormed:
    def test_all_mapped_tags_are_non_blank_key_value_pairs(self) -> None:
        # A malformed tag (blank key/value) would build a broken Overpass filter.
        from app.modules.scraping.providers.openstreetmap.categories import _CATEGORY_TAGS

        assert _CATEGORY_TAGS, "the map must not be empty"
        for category, tags in _CATEGORY_TAGS.items():
            assert category == category.casefold(), f"key {category!r} must be casefolded"
            assert tags, f"{category!r} maps to no tags"
            for tag in tags:
                assert tag.key.strip(), f"{category!r} has a blank tag key"
                assert tag.value.strip(), f"{category!r} has a blank tag value"
