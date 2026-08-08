"""Tests for the Overpass element -> RawBusiness parser (Milestone 3, Module A2)."""

from __future__ import annotations

import pytest

from app.domain.enums import SourceType
from app.modules.scraping.providers.openstreetmap.parser import parse_elements

pytestmark = pytest.mark.unit


def _node(**tags: str) -> dict[str, object]:
    return {"type": "node", "id": 1, "lat": 26.85, "lon": 75.80, "tags": tags}


class TestFieldMapping:
    def test_a_named_node_becomes_a_raw_business(self) -> None:
        (business,) = parse_elements(
            [
                _node(
                    name="Smile Dental",
                    phone="+91 141 234 5678",
                    website="https://smile.test",
                    **{"addr:housenumber": "12", "addr:street": "MI Road", "addr:city": "Jaipur"},
                )
            ]
        )
        assert business.source is SourceType.OPEN_STREET_MAP
        assert business.name == "Smile Dental"
        assert business.source_ref == "node/1"
        assert business.raw_phone == "+91 141 234 5678"
        assert business.raw_website == "https://smile.test"
        assert business.city == "Jaipur"
        assert business.latitude == 26.85
        assert business.longitude == 75.80

    def test_the_address_is_assembled_from_addr_tags(self) -> None:
        (business,) = parse_elements(
            [
                _node(
                    name="Acme",
                    **{
                        "addr:housenumber": "12",
                        "addr:street": "MI Road",
                        "addr:suburb": "C Scheme",
                        "addr:city": "Jaipur",
                        "addr:postcode": "302001",
                    },
                )
            ]
        )
        assert business.address == "12 MI Road, C Scheme, Jaipur, 302001"
        assert business.postal_code == "302001"

    def test_phone_falls_back_to_the_contact_tag(self) -> None:
        (business,) = parse_elements([_node(name="Acme", **{"contact:phone": "0141-222"})])
        assert business.raw_phone == "0141-222"

    def test_website_falls_back_to_contact_website(self) -> None:
        (business,) = parse_elements([_node(name="Acme", **{"contact:website": "http://a.test"})])
        assert business.raw_website == "http://a.test"


class TestCoordinates:
    def test_a_way_takes_its_coordinates_from_the_center(self) -> None:
        way = {
            "type": "way",
            "id": 99,
            "center": {"lat": 19.1, "lon": 72.8},
            "tags": {"name": "Mall"},
        }
        (business,) = parse_elements([way])
        assert business.source_ref == "way/99"
        assert business.latitude == 19.1
        assert business.longitude == 72.8


class TestSkipping:
    def test_an_element_without_a_name_is_skipped(self) -> None:
        assert parse_elements([_node(amenity="dentist")]) == []

    def test_an_element_without_tags_is_skipped(self) -> None:
        assert parse_elements([{"type": "node", "id": 5}]) == []

    def test_order_is_preserved_and_only_unusable_ones_dropped(self) -> None:
        elements = [
            _node(name="First"),
            {"type": "node", "id": 2, "tags": {"amenity": "cafe"}},  # no name -> skip
            _node(name="Third"),
        ]
        names = [b.name for b in parse_elements(elements)]
        assert names == ["First", "Third"]
