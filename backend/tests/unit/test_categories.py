"""Unit tests for the `CategoryCatalogue` (Milestone 2, F1).

Pure, no database: sorting/de-duplication, the prefix-over-substring ranking, the
blank-query page, case-insensitivity, and the limit.
"""

from __future__ import annotations

import pytest

from app.modules.scraping.categories import CategoryCatalogue

pytestmark = pytest.mark.unit


class TestCatalogue:
    def test_it_sorts_and_deduplicates(self) -> None:
        catalogue = CategoryCatalogue(["b", "a", "a", " c "])
        assert catalogue.all() == ("a", "b", "c")

    def test_prefix_matches_rank_before_substring_matches(self) -> None:
        catalogue = CategoryCatalogue(["dental clinic", "dentist", "accident dentist care"])
        # "dent" prefixes "dental clinic"/"dentist" (sorted); it only *appears* in
        # "accident dentist care", which therefore ranks last.
        assert catalogue.search("dent", limit=10) == [
            "dental clinic",
            "dentist",
            "accident dentist care",
        ]

    def test_a_blank_query_returns_the_first_page(self) -> None:
        catalogue = CategoryCatalogue(["a", "b", "c", "d"])
        assert catalogue.search("", limit=2) == ["a", "b"]

    def test_it_is_case_insensitive(self) -> None:
        catalogue = CategoryCatalogue(["Dentist"])
        assert catalogue.search("DENT", limit=5) == ["Dentist"]

    def test_the_limit_is_respected(self) -> None:
        catalogue = CategoryCatalogue(["ab", "ac", "ad", "ae"])
        assert catalogue.search("a", limit=2) == ["ab", "ac"]

    def test_no_match_returns_empty(self) -> None:
        catalogue = CategoryCatalogue(["dentist"])
        assert catalogue.search("zzz", limit=5) == []


class TestDefault:
    def test_the_default_catalogue_is_substantial_and_curated(self) -> None:
        catalogue = CategoryCatalogue.default()
        assert len(catalogue.all()) > 50
        assert "dentist" in catalogue.all()
        assert "restaurant" in catalogue.all()

    def test_the_default_catalogue_has_no_duplicates(self) -> None:
        allc = CategoryCatalogue.default().all()
        assert len(allc) == len(set(allc))
