"""P6: a trunk ``0`` written after the country code is not stored in E.164."""

from __future__ import annotations

import pytest

from app.domain.value_objects import PhoneNumber

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "default_cc", "expected"),
    [
        ("+91 (0)141 234 5678", "91", "+911412345678"),
        ("+91 0141 2345678", "91", "+911412345678"),
        ("0091 (0)98765 43210", "91", "+919876543210"),
        ("+44 (0)20 7946 0958", "44", "+442079460958"),
        ("+971 (0)4 123 4567", "971", "+97141234567"),
        ("+971 (0)50 123 4567", "971", "+971501234567"),
        # Country code + trunk 0 written without a "+".
        ("91 0141 234 5678", "91", "+911412345678"),
        ("44 020 7946 0958", "44", "+442079460958"),
        # "0" + number is itself a valid length in these regions (round 2, #5).
        ("971 04 1234567", "971", "+97141234567"),
        ("44 (0)16977 2345", "44", "+44169772345"),
    ],
)
def test_the_trunk_zero_after_the_country_code_is_dropped(
    raw: str, default_cc: str, expected: str
) -> None:
    assert PhoneNumber.parse(raw, default_country_code=default_cc).e164 == expected


@pytest.mark.parametrize(
    ("raw", "default_cc", "expected"),
    [
        ("+91 141 234 5678", "91", "+911412345678"),  # no trunk 0: unchanged
        ("0141 234 5678", "91", "+911412345678"),  # national with trunk 0
        ("+39 06 1234 5678", "39", "+390612345678"),  # Italy keeps its 0
        ("+1 (800) 555-0199", "1", "+18005550199"),  # NANP has no trunk prefix
        ("9198765432", "91", "+919198765432"),  # a mobile that starts with 91
    ],
)
def test_other_numbers_are_left_alone(raw: str, default_cc: str, expected: str) -> None:
    assert PhoneNumber.parse(raw, default_country_code=default_cc).e164 == expected
