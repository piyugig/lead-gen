"""Tests for the `PageSnapshot` engine -> collector DTO.

The snapshot is the plain-data contract the collector consumes, so these pin its
construction rules: a real URL, a non-negative step, immutability, and
value-based equality.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.domain.navigation import PageSnapshot

pytestmark = pytest.mark.unit


class TestConstruction:
    def test_holds_html_url_and_step(self) -> None:
        snapshot = PageSnapshot(html="<div>hi</div>", url="https://example.com/search", step=3)
        assert snapshot.html == "<div>hi</div>"
        assert snapshot.url == "https://example.com/search"
        assert snapshot.step == 3

    def test_step_defaults_to_zero(self) -> None:
        assert PageSnapshot(html="", url="https://example.com").step == 0

    def test_empty_html_is_allowed(self) -> None:
        # A blank page is a legitimate snapshot; it simply parses to no records.
        assert PageSnapshot(html="", url="https://example.com").html == ""


class TestValidation:
    def test_blank_url_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="url must not be blank"):
            PageSnapshot(html="<div/>", url="   ")

    def test_negative_step_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="step must be >= 0"):
            PageSnapshot(html="<div/>", url="https://example.com", step=-1)


class TestValueSemantics:
    def test_is_frozen(self) -> None:
        snapshot = PageSnapshot(html="<div/>", url="https://example.com")
        with pytest.raises(dataclasses.FrozenInstanceError):
            snapshot.step = 5  # type: ignore[misc]

    def test_equal_by_value(self) -> None:
        a = PageSnapshot(html="<div/>", url="https://example.com", step=1)
        b = PageSnapshot(html="<div/>", url="https://example.com", step=1)
        assert a == b
        assert a != PageSnapshot(html="<div/>", url="https://example.com", step=2)
