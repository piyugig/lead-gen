"""Tests for the field-map vocabulary.

`FieldSpec`/`FieldMap` are pure data with a little construction-time validation.
The tests pin that validation (a field map is useless if it silently accepts a
blank selector or duplicate field names) and the ordering guarantees the
extractor relies on.
"""

from __future__ import annotations

import pytest

from app.modules.scraping.extraction.field_map import TEXT, FieldMap, FieldSpec

pytestmark = pytest.mark.unit


class TestFieldSpec:
    def test_defaults_to_reading_text(self) -> None:
        spec = FieldSpec(field="name", selectors=("h1",))
        assert spec.attribute == TEXT
        assert spec.transform is None

    def test_selectors_keep_their_order(self) -> None:
        spec = FieldSpec(field="name", selectors=("h1.primary", ".fallback"))
        assert spec.selectors == ("h1.primary", ".fallback")

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"field": "  ", "selectors": ("h1",)},
            {"field": "name", "selectors": ()},
            {"field": "name", "selectors": ("h1", "  ")},
            {"field": "name", "selectors": ("h1",), "attribute": " "},
        ],
    )
    def test_invalid_specs_are_rejected(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ValueError):
            FieldSpec(**kwargs)  # type: ignore[arg-type]


class TestFieldMap:
    def test_exposes_field_names_in_order(self) -> None:
        field_map = FieldMap(
            (
                FieldSpec(field="name", selectors=("h1",)),
                FieldSpec(field="phone", selectors=(".tel",)),
            )
        )
        assert field_map.field_names == ("name", "phone")
        assert len(field_map) == 2
        assert [spec.field for spec in field_map] == ["name", "phone"]

    def test_an_empty_map_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            FieldMap(())

    def test_duplicate_field_names_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="Duplicate"):
            FieldMap(
                (
                    FieldSpec(field="name", selectors=("h1",)),
                    FieldSpec(field="name", selectors=(".other",)),
                )
            )
