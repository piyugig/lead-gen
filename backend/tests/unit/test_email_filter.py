"""Tests for `clean_emails` -- validating and filtering candidates (Step 4, Module 2).

Pure: raw strings in, a tuple of clean `EmailAddress` values out. Covers
validation, the denylist and structural asset filter, order-preserving de-dup, and
the cap.
"""

from __future__ import annotations

import pytest

from app.domain.value_objects import EmailAddress
from app.modules.scraping.enrichment.email_filter import clean_emails

pytestmark = pytest.mark.unit


def _values(emails: tuple[EmailAddress, ...]) -> list[str]:
    return [email.value for email in emails]


class TestValidation:
    def test_it_keeps_valid_addresses_and_drops_malformed_ones(self) -> None:
        candidates = ["good@acme.example", "not-an-email", "also bad@x", "fine@acme.example"]
        result = clean_emails(candidates, denylist=[], limit=10)
        assert _values(result) == ["good@acme.example", "fine@acme.example"]

    def test_every_result_is_an_email_address(self) -> None:
        result = clean_emails(["a@acme.example"], denylist=[], limit=10)
        assert all(isinstance(email, EmailAddress) for email in result)


class TestJunkFiltering:
    def test_it_drops_denylisted_fragments_case_insensitively(self) -> None:
        candidates = ["real@acme.example", "noreply@Example.com", "hi@yourdomain.test"]
        result = clean_emails(candidates, denylist=["example.com", "yourdomain"], limit=10)
        assert _values(result) == ["real@acme.example"]

    def test_it_drops_asset_filenames_structurally(self) -> None:
        # These satisfy the email grammar but are sprite/asset names, never mailboxes.
        candidates = ["logo@2x.png", "icon@acme.example.svg", "real@acme.example"]
        result = clean_emails(candidates, denylist=[], limit=10)
        assert _values(result) == ["real@acme.example"]


class TestDeduplicationAndCap:
    def test_it_deduplicates_case_insensitively_preserving_first_seen(self) -> None:
        candidates = ["Info@ACME.example", "info@acme.example", "sales@acme.example"]
        result = clean_emails(candidates, denylist=[], limit=10)
        assert _values(result) == ["info@acme.example", "sales@acme.example"]

    def test_it_caps_at_the_limit(self) -> None:
        candidates = ["a@acme.example", "b@acme.example", "c@acme.example"]
        result = clean_emails(candidates, denylist=[], limit=2)
        assert _values(result) == ["a@acme.example", "b@acme.example"]

    def test_a_limit_below_one_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least 1"):
            clean_emails(["a@acme.example"], denylist=[], limit=0)
