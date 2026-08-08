"""Tests for the generic HTML record extractor.

These pin the robustness contract the providers rely on: the selector priority
ladder, `nth-child` degradation, `href` anchor-climb, whitespace collapse, and
graceful handling of missing fields and an empty page.
"""

from __future__ import annotations

import pytest

from app.modules.scraping.extraction.field_map import FieldMap, FieldSpec
from app.modules.scraping.extraction.html_extractor import extract_records

pytestmark = pytest.mark.unit

_FEED = """
<div id="feed">
  <div class="card">
    <a href="/place/abc"><span class="name">  Acme   Dental </span></a>
    <span class="rating" aria-label="4.5 stars">4.5</span>
    <span class="cat">Dentist</span>
  </div>
  <div class="card">
    <a href="/place/def"><span class="name">Bright Smiles</span></a>
    <span class="cat">Dentist</span>
  </div>
</div>
"""

_NAME = FieldSpec(field="name", selectors=("span.name",))
_HREF = FieldSpec(field="url", selectors=("a",), attribute="href")
_RATING = FieldSpec(field="rating", selectors=("span.rating",), attribute="aria-label")
_CATEGORY = FieldSpec(field="category", selectors=("span.cat",))
_PHONE = FieldSpec(field="phone", selectors=("span.tel",))


def _map(*specs: FieldSpec) -> FieldMap:
    return FieldMap(specs)


class TestBasicExtraction:
    def test_one_dict_per_card_in_document_order(self) -> None:
        records = extract_records(_FEED, record_selector="div.card", field_map=_map(_NAME))
        assert records == [{"name": "Acme Dental"}, {"name": "Bright Smiles"}]

    def test_reads_attributes_and_text(self) -> None:
        records = extract_records(
            _FEED, record_selector="div.card", field_map=_map(_NAME, _HREF, _RATING, _CATEGORY)
        )
        assert records[0] == {
            "name": "Acme Dental",
            "url": "/place/abc",
            "rating": "4.5 stars",
            "category": "Dentist",
        }

    def test_internal_whitespace_is_collapsed(self) -> None:
        # "  Acme   Dental " -> "Acme Dental"
        [record] = extract_records(
            '<li class="card"><span class="name">  Acme   Dental </span></li>',
            record_selector="li.card",
            field_map=_map(_NAME),
        )
        assert record["name"] == "Acme Dental"

    def test_a_missing_field_is_none_not_an_error(self) -> None:
        records = extract_records(_FEED, record_selector="div.card", field_map=_map(_PHONE))
        assert records == [{"phone": None}, {"phone": None}]

    def test_no_matching_cards_returns_empty_list(self) -> None:
        assert extract_records(_FEED, record_selector="div.missing", field_map=_map(_NAME)) == []


class TestSelectorLadder:
    def test_falls_back_to_a_later_selector(self) -> None:
        spec = FieldSpec(field="name", selectors=("h1.title", "span.name"))
        [record] = extract_records(
            '<div class="card"><span class="name">Acme</span></div>',
            record_selector="div.card",
            field_map=_map(spec),
        )
        assert record["name"] == "Acme"

    def test_primary_wins_when_both_match(self) -> None:
        spec = FieldSpec(field="name", selectors=("span.primary", "span.name"))
        [record] = extract_records(
            '<div class="card"><span class="primary">First</span>'
            '<span class="name">Second</span></div>',
            record_selector="div.card",
            field_map=_map(spec),
        )
        assert record["name"] == "First"

    def test_nth_child_degradation_recovers_a_reordered_element(self) -> None:
        # The card gained a leading element, so :nth-child(1) no longer matches
        # the name; stripping the constraint recovers it.
        spec = FieldSpec(field="name", selectors=("span.name:nth-child(1)",))
        [record] = extract_records(
            '<div class="card"><em>NEW</em><span class="name">Acme</span></div>',
            record_selector="div.card",
            field_map=_map(spec),
        )
        assert record["name"] == "Acme"


class TestHrefClimb:
    def test_href_climbs_to_the_ancestor_anchor(self) -> None:
        # The href lives on the wrapping <a>, but the selector targets the inner span.
        spec = FieldSpec(field="url", selectors=("span.name",), attribute="href")
        [record] = extract_records(
            '<div class="card"><a href="/place/abc"><span class="name">Acme</span></a></div>',
            record_selector="div.card",
            field_map=_map(spec),
        )
        assert record["url"] == "/place/abc"

    def test_href_is_none_when_there_is_no_anchor(self) -> None:
        spec = FieldSpec(field="url", selectors=("span.name",), attribute="href")
        [record] = extract_records(
            '<div class="card"><span class="name">Acme</span></div>',
            record_selector="div.card",
            field_map=_map(spec),
        )
        assert record["url"] is None
