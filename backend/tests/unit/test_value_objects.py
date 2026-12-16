"""Tests for the domain value objects.

The point of a value object is that equality means sameness and construction
means validity. These tests pin both: that normalisation makes ``Foo@BAR.com``
and ``foo@bar.com`` equal, and that garbage in raises a `DomainError` rather
than producing a subtly-broken object that corrupts data downstream.
"""

from __future__ import annotations

import pytest

from app.domain.errors import (
    InvalidEmailError,
    InvalidFingerprintError,
    InvalidPhoneNumberError,
    InvalidWebsiteError,
)
from app.domain.value_objects import EmailAddress, Fingerprint, PhoneNumber, Website

pytestmark = pytest.mark.unit


class TestPhoneNumber:
    def test_a_national_number_gets_the_country_code(self) -> None:
        phone = PhoneNumber.parse("9876543210", default_country_code="91")
        assert phone.e164 == "+919876543210"

    def test_a_leading_trunk_zero_is_stripped(self) -> None:
        phone = PhoneNumber.parse("098765 43210", default_country_code="91")
        assert phone.e164 == "+919876543210"

    def test_separators_and_spaces_are_ignored(self) -> None:
        phone = PhoneNumber.parse("(0987) 654-3210", default_country_code="91")
        assert phone.e164 == "+919876543210"

    @pytest.mark.parametrize(
        ("raw", "country", "expected"),
        [
            ("1-800-555-0199", "1", "+18005550199"),  # NANP with its leading 1
            ("1 (415) 555-2671", "1", "+14155552671"),
            ("91 98765 43210", "91", "+919876543210"),  # India with its 91
            ("0091 98765 43210", "91", "+919876543210"),  # (00 = international)
            ("44 20 7183 8750", "44", "+442071838750"),  # UK with its 44
            ("971 4 123 4567", "971", "+97141234567"),  # UAE landline with its 971
        ],
    )
    def test_a_country_code_already_present_is_not_added_twice(
        self, raw: str, country: str, expected: str
    ) -> None:
        assert PhoneNumber.parse(raw, default_country_code=country).e164 == expected

    @pytest.mark.parametrize(
        ("raw", "country", "expected"),
        [
            ("9198765432", "91", "+919198765432"),  # a real 10-digit mobile starting 91
            ("4155552671", "1", "+14155552671"),
            ("2071838750", "44", "+442071838750"),
        ],
    )
    def test_a_national_number_that_merely_starts_like_the_code_is_kept(
        self, raw: str, country: str, expected: str
    ) -> None:
        assert PhoneNumber.parse(raw, default_country_code=country).e164 == expected

    def test_an_explicit_plus_prefix_keeps_its_country_code(self) -> None:
        # The default country code must not be applied to a number that already
        # declares one.
        phone = PhoneNumber.parse("+1 (415) 555-2671", default_country_code="91")
        assert phone.e164 == "+14155552671"

    def test_a_double_zero_prefix_is_treated_as_international(self) -> None:
        phone = PhoneNumber.parse("00442071838750", default_country_code="91")
        assert phone.e164 == "+442071838750"

    def test_equality_is_by_canonical_form(self) -> None:
        a = PhoneNumber.parse("9876543210", default_country_code="91")
        b = PhoneNumber.parse("+91 98765 43210", default_country_code="91")
        assert a == b
        assert hash(a) == hash(b)

    def test_str_is_the_e164_form(self) -> None:
        assert str(PhoneNumber("+919876543210")) == "+919876543210"

    @pytest.mark.parametrize("raw", ["", "   ", "abc", "0", "00"])
    def test_unparseable_input_raises(self, raw: str) -> None:
        with pytest.raises(InvalidPhoneNumberError):
            PhoneNumber.parse(raw, default_country_code="91")

    def test_a_national_number_without_a_country_code_raises(self) -> None:
        with pytest.raises(InvalidPhoneNumberError):
            PhoneNumber.parse("9876543210", default_country_code="")

    def test_direct_construction_of_non_e164_raises(self) -> None:
        with pytest.raises(InvalidPhoneNumberError):
            PhoneNumber("9876543210")


class TestEmailAddress:
    def test_the_whole_address_is_lowercased(self) -> None:
        assert EmailAddress("Info@Shop.COM").value == "info@shop.com"

    def test_surrounding_whitespace_is_trimmed(self) -> None:
        assert EmailAddress("  info@shop.com  ").value == "info@shop.com"

    def test_case_differences_dedupe(self) -> None:
        assert EmailAddress("Info@Shop.com") == EmailAddress("info@shop.com")

    def test_domain_is_exposed(self) -> None:
        assert EmailAddress("sales@example.co.uk").domain == "example.co.uk"

    @pytest.mark.parametrize("raw", ["", "not-an-email", "a@b", "a@@b.com", "a b@c.com"])
    def test_invalid_addresses_raise(self, raw: str) -> None:
        with pytest.raises(InvalidEmailError):
            EmailAddress(raw)


class TestWebsite:
    def test_a_bare_host_gets_an_https_scheme(self) -> None:
        assert Website("example.com").url == "https://example.com"

    def test_scheme_and_host_are_lowercased(self) -> None:
        assert Website("HTTP://Example.COM/Path").url == "http://example.com/Path"

    def test_a_fragment_is_dropped(self) -> None:
        assert Website("https://example.com/page#section").url == "https://example.com/page"

    def test_domain_strips_www(self) -> None:
        assert Website("https://www.example.com").domain == "example.com"

    @pytest.mark.parametrize(
        "raw", ["shop.com:abc", "http://shop.com:99999", "https://[::1/", "shop.com:-1"]
    )
    def test_a_malformed_port_or_host_raises_the_domain_error(self, raw: str) -> None:
        # Not a bare ValueError: callers catch InvalidWebsiteError only, and one bad
        # listing must not fail the whole search.
        with pytest.raises(InvalidWebsiteError):
            Website(raw)

    def test_a_port_is_preserved(self) -> None:
        assert Website("http://localhost:8000").url == "http://localhost:8000"

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "ftp://example.com",
            "https://",
            "://nohost",
            "not a url",  # urlparse would otherwise read this as a host with spaces
            "https://has space.com",
        ],
    )
    def test_invalid_urls_raise(self, raw: str) -> None:
        with pytest.raises(InvalidWebsiteError):
            Website(raw)


class TestFingerprint:
    def test_the_same_parts_hash_to_the_same_fingerprint(self) -> None:
        assert Fingerprint.of("google_maps", "abc123") == Fingerprint.of("google_maps", "abc123")

    def test_normalisation_makes_casing_and_padding_irrelevant(self) -> None:
        assert Fingerprint.of("  Google_Maps ", "ABC123") == Fingerprint.of("google_maps", "abc123")

    def test_different_parts_hash_differently(self) -> None:
        assert Fingerprint.of("a", "b") != Fingerprint.of("a", "c")

    def test_component_boundaries_do_not_collide(self) -> None:
        # ("ab", "c") and ("a", "bc") must not fingerprint to the same value.
        assert Fingerprint.of("ab", "c") != Fingerprint.of("a", "bc")

    def test_blank_parts_are_ignored(self) -> None:
        assert Fingerprint.of("", "phone", "  ") == Fingerprint.of("phone")

    def test_a_fingerprint_of_nothing_raises(self) -> None:
        with pytest.raises(InvalidFingerprintError):
            Fingerprint.of("", "   ")

    def test_the_value_is_a_sha256_hex_digest(self) -> None:
        assert len(Fingerprint.of("x").value) == 64

    def test_direct_construction_validates_the_digest(self) -> None:
        with pytest.raises(InvalidFingerprintError):
            Fingerprint("not-a-real-digest")
