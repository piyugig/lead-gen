"""Tests for the fingerprinting strategy.

The strategy decides when two scraped records are the same business, so these
tests pin the precedence (id, then phone, then name+address+city) and the two
namespacing rules that make cross-provider deduplication work: the id key is
scoped to its source; the phone and name keys are not.
"""

from __future__ import annotations

import pytest

from app.domain.entities import RawBusiness
from app.domain.enums import SourceType
from app.domain.errors import InvalidFingerprintError
from app.domain.value_objects import Fingerprint, PhoneNumber
from app.modules.scraping.deduplicator import fingerprint_for

pytestmark = pytest.mark.unit

_CC = "91"


def business(**overrides: object) -> RawBusiness:
    defaults: dict[str, object] = {"source": SourceType.GOOGLE_MAPS, "name": "Acme Dental"}
    defaults.update(overrides)
    return RawBusiness(**defaults)  # type: ignore[arg-type]


class TestPrecedence:
    def test_source_ref_wins_and_is_namespaced_by_source(self) -> None:
        fp = fingerprint_for(business(source_ref="abc123"), default_country_code=_CC)
        assert fp == Fingerprint.of("google_maps", "abc123")

    def test_the_same_ref_from_different_sources_does_not_collide(self) -> None:
        google = fingerprint_for(
            business(source=SourceType.GOOGLE_MAPS, source_ref="abc123"), default_country_code=_CC
        )
        justdial = fingerprint_for(
            business(source=SourceType.JUST_DIAL, source_ref="abc123"), default_country_code=_CC
        )
        assert google != justdial

    def test_phone_is_used_when_there_is_no_source_ref(self) -> None:
        fp = fingerprint_for(business(raw_phone="098765 43210"), default_country_code=_CC)
        assert fp == Fingerprint.of(PhoneNumber("+919876543210").e164)

    def test_phone_key_is_not_namespaced_so_providers_merge(self) -> None:
        # The same shop found on two providers by the same number is one lead.
        google = fingerprint_for(
            business(source=SourceType.GOOGLE_MAPS, raw_phone="9876543210"),
            default_country_code=_CC,
        )
        justdial = fingerprint_for(
            business(source=SourceType.JUST_DIAL, raw_phone="+91 98765 43210"),
            default_country_code=_CC,
        )
        assert google == justdial

    def test_an_unparseable_phone_falls_through_to_name_and_address(self) -> None:
        fp = fingerprint_for(
            business(raw_phone="not-a-number", address="1 Main St", city="Jaipur"),
            default_country_code=_CC,
        )
        assert fp == Fingerprint.of("Acme Dental", "1 Main St", "Jaipur")

    def test_name_and_address_are_the_last_resort(self) -> None:
        fp = fingerprint_for(business(address="1 Main St", city="Jaipur"), default_country_code=_CC)
        assert fp == Fingerprint.of("Acme Dental", "1 Main St", "Jaipur")


class TestDegenerateInput:
    def test_a_business_with_no_identifying_information_raises(self) -> None:
        # No id, no phone, and a blank name/address/city cannot be deduplicated.
        with pytest.raises(InvalidFingerprintError):
            fingerprint_for(
                RawBusiness(source=SourceType.GOOGLE_MAPS, name="   "),
                default_country_code=_CC,
            )
