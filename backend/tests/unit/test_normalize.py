"""Tests for the provider-agnostic normalization library.

Each named transform is pinned in isolation, then the field-map application and
validation helpers, then the error path for an unknown transform name. Nothing
here is provider-specific -- that is the whole point of the layer.
"""

from __future__ import annotations

import pytest

from app.modules.scraping.extraction.field_map import FieldMap, FieldSpec
from app.modules.scraping.extraction.normalize import (
    TRANSFORM_NAMES,
    NormalizationContext,
    UnknownTransformError,
    apply_field_transforms,
    normalize_value,
    validate_transforms,
)

pytestmark = pytest.mark.unit


class TestTextTransforms:
    def test_whitespace_collapses_and_trims(self) -> None:
        assert normalize_value("  Acme   Dental \n", "whitespace") == "Acme Dental"

    def test_whitespace_of_blank_is_none(self) -> None:
        assert normalize_value("   ", "whitespace") is None

    def test_lowercase(self) -> None:
        assert normalize_value("  Dentist ", "lowercase") == "dentist"

    def test_digits_keeps_only_digits(self) -> None:
        assert normalize_value("+91 (98765) 43210", "digits") == "919876543210"

    def test_digits_of_no_digits_is_none(self) -> None:
        assert normalize_value("no number here", "digits") is None

    def test_integer_drops_thousands_separators_and_label(self) -> None:
        assert normalize_value("1,234 reviews", "integer") == "1234"

    def test_integer_extracts_from_parentheses(self) -> None:
        assert normalize_value("(128)", "integer") == "128"

    def test_integer_of_no_number_is_none(self) -> None:
        assert normalize_value("reviews", "integer") is None

    def test_decimal_reads_a_rating(self) -> None:
        assert normalize_value("4.5 stars", "decimal") == "4.5"

    def test_decimal_reads_a_bare_integer(self) -> None:
        assert normalize_value("128", "decimal") == "128"


class TestUrlTransforms:
    def test_absolute_url_resolves_against_base(self) -> None:
        context = NormalizationContext(base_url="https://maps.example.com/search?q=x")
        assert normalize_value("/place/abc", "absolute_url", context=context) == (
            "https://maps.example.com/place/abc"
        )

    def test_absolute_url_without_base_leaves_relative_untouched(self) -> None:
        assert normalize_value("/place/abc", "absolute_url") == "/place/abc"

    def test_absolute_url_drops_fragment(self) -> None:
        assert normalize_value("https://x.com/a#reviews", "absolute_url") == "https://x.com/a"

    def test_strip_tracking_params_removes_utm_and_click_ids(self) -> None:
        url = "https://shop.com/a?utm_source=g&gclid=123&id=7&fbclid=z"
        assert normalize_value(url, "strip_tracking_params") == "https://shop.com/a?id=7"

    def test_strip_tracking_params_keeps_a_clean_url_intact(self) -> None:
        assert normalize_value("https://shop.com/a?id=7", "strip_tracking_params") == (
            "https://shop.com/a?id=7"
        )

    def test_clean_url_absolutizes_and_de_tracks(self) -> None:
        context = NormalizationContext(base_url="https://maps.example.com/x")
        assert normalize_value("/go?utm_medium=cpc&id=9", "clean_url", context=context) == (
            "https://maps.example.com/go?id=9"
        )


class TestPassthrough:
    def test_none_value_passes_through(self) -> None:
        assert normalize_value(None, "digits") is None

    def test_none_transform_is_identity(self) -> None:
        assert normalize_value("  keep me  ", None) == "  keep me  "


class TestUnknownTransform:
    def test_normalize_value_rejects_an_unknown_name(self) -> None:
        with pytest.raises(UnknownTransformError, match="not_a_transform"):
            normalize_value("x", "not_a_transform")

    def test_error_lists_the_available_transforms(self) -> None:
        with pytest.raises(UnknownTransformError, match=r"Available:.*digits"):
            normalize_value("x", "bogus")


class TestApplyFieldTransforms:
    def test_applies_each_fields_named_transform(self) -> None:
        field_map = FieldMap(
            (
                FieldSpec(field="name", selectors=("span.name",), transform="whitespace"),
                FieldSpec(field="reviews", selectors=("span.rev",), transform="integer"),
                FieldSpec(field="raw", selectors=("span.raw",)),  # no transform
            )
        )
        record = {"name": "  Acme  Dental ", "reviews": "(128)", "raw": "  as is  "}
        assert apply_field_transforms(record, field_map) == {
            "name": "Acme Dental",
            "reviews": "128",
            "raw": "  as is  ",  # left exactly as extracted
        }

    def test_missing_and_none_fields_are_left_alone(self) -> None:
        field_map = FieldMap(
            (
                FieldSpec(field="name", selectors=("span.name",), transform="whitespace"),
                FieldSpec(field="phone", selectors=("span.tel",), transform="digits"),
            )
        )
        # 'phone' is None (unmatched on the page); it stays None, not an error.
        assert apply_field_transforms({"name": "Acme", "phone": None}, field_map) == {
            "name": "Acme",
            "phone": None,
        }

    def test_returns_a_copy_not_the_original(self) -> None:
        field_map = FieldMap((FieldSpec(field="name", selectors=("x",), transform="lowercase"),))
        original = {"name": "ACME"}
        result = apply_field_transforms(original, field_map)
        assert original == {"name": "ACME"}
        assert result == {"name": "acme"}

    def test_url_transform_uses_the_context_base(self) -> None:
        field_map = FieldMap(
            (FieldSpec(field="website", selectors=("a",), attribute="href", transform="clean_url"),)
        )
        context = NormalizationContext(base_url="https://dir.example.com/list")
        result = apply_field_transforms(
            {"website": "/biz/9?utm_source=x"}, field_map, context=context
        )
        assert result == {"website": "https://dir.example.com/biz/9"}


class TestValidateTransforms:
    def test_passes_for_known_transforms(self) -> None:
        field_map = FieldMap(
            (
                FieldSpec(field="name", selectors=("x",), transform="whitespace"),
                FieldSpec(field="rating", selectors=("y",), transform="decimal"),
            )
        )
        validate_transforms(field_map)  # must not raise

    def test_raises_listing_every_unknown_transform(self) -> None:
        field_map = FieldMap(
            (
                FieldSpec(field="a", selectors=("x",), transform="nope"),
                FieldSpec(field="b", selectors=("y",), transform="also_nope"),
                FieldSpec(field="c", selectors=("z",), transform="digits"),
            )
        )
        with pytest.raises(UnknownTransformError) as excinfo:
            validate_transforms(field_map)
        assert set(excinfo.value.names) == {"nope", "also_nope"}


class TestVocabulary:
    def test_transform_names_matches_the_registered_set(self) -> None:
        expected = {
            "whitespace",
            "lowercase",
            "digits",
            "integer",
            "decimal",
            "absolute_url",
            "strip_tracking_params",
            "clean_url",
        }
        assert expected == TRANSFORM_NAMES
