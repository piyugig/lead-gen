"""Tests for the RawBusiness -> Lead builder.

The builder is where scraped strings become validated domain values, so the
tests cover both halves of its contract: it parses good data into value objects,
and it degrades gracefully on bad data (a broken phone is dropped, the lead is
kept) while still refusing to build a lead that cannot be identified at all.
"""

from __future__ import annotations

import pytest

from app.domain.entities import RawBusiness
from app.domain.enums import LeadStatus, SourceType
from app.domain.errors import InvalidFingerprintError, InvalidLeadError
from app.domain.value_objects import PhoneNumber, Website
from app.modules.scraping.lead_builder import build_lead

pytestmark = pytest.mark.unit

_CC = "91"


def business(**overrides: object) -> RawBusiness:
    defaults: dict[str, object] = {
        "source": SourceType.GOOGLE_MAPS,
        "name": "Acme Dental",
        "source_ref": "gm-1",
    }
    defaults.update(overrides)
    return RawBusiness(**defaults)  # type: ignore[arg-type]


class TestBuildLead:
    def test_a_scraped_lead_starts_as_new_without_emails(self) -> None:
        lead = build_lead(business(), default_country_code=_CC)

        assert lead.status is LeadStatus.NEW
        assert lead.emails == ()
        assert lead.source is SourceType.GOOGLE_MAPS
        assert lead.source_ref == "gm-1"

    def test_the_phone_is_normalised_to_e164(self) -> None:
        lead = build_lead(business(raw_phone="098765 43210"), default_country_code=_CC)

        assert lead.phone == PhoneNumber("+919876543210")

    def test_the_website_is_normalised(self) -> None:
        lead = build_lead(business(raw_website="ACME.example/Home"), default_country_code=_CC)

        assert lead.website == Website("https://acme.example/Home")

    def test_descriptive_fields_are_carried_across(self) -> None:
        lead = build_lead(
            business(
                category="dentist",
                address="1 Main St",
                city="Jaipur",
                rating=4.5,
                reviews_count=87,
            ),
            default_country_code=_CC,
        )

        assert lead.category == "dentist"
        assert lead.city == "Jaipur"
        assert lead.rating == 4.5
        assert lead.reviews_count == 87

    def test_the_name_is_trimmed(self) -> None:
        lead = build_lead(business(name="  Acme Dental  "), default_country_code=_CC)

        assert lead.name == "Acme Dental"


class TestGracefulDegradation:
    def test_an_unparseable_phone_is_dropped_but_the_lead_survives(self) -> None:
        lead = build_lead(business(raw_phone="n/a"), default_country_code=_CC)

        assert lead.phone is None
        assert lead.name == "Acme Dental"

    def test_an_unusable_website_is_dropped_but_the_lead_survives(self) -> None:
        lead = build_lead(business(raw_website="not a url"), default_country_code=_CC)

        assert lead.website is None

    def test_missing_optional_fields_are_none(self) -> None:
        lead = build_lead(business(), default_country_code=_CC)

        assert lead.phone is None
        assert lead.website is None
        assert lead.address is None


class TestUnbuildable:
    def test_a_business_with_no_identity_raises(self) -> None:
        # No source_ref, no phone, blank name/address: nothing to fingerprint.
        with pytest.raises(InvalidFingerprintError):
            build_lead(
                RawBusiness(source=SourceType.GOOGLE_MAPS, name="   "),
                default_country_code=_CC,
            )

    def test_a_blank_name_with_an_identity_still_raises(self) -> None:
        # It can be fingerprinted by source_ref, but a nameless lead is useless.
        with pytest.raises(InvalidLeadError):
            build_lead(
                RawBusiness(source=SourceType.GOOGLE_MAPS, name="   ", source_ref="gm-1"),
                default_country_code=_CC,
            )
