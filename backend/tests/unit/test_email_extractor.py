"""Tests for `extract_emails` -- raw email harvesting from a page (Step 4, Module 2).

Pure and browser-free: HTML strings in, raw candidate strings out. Validation and
filtering are `email_filter`'s job and are tested separately, so these assert only
*what was found and from where*.
"""

from __future__ import annotations

import pytest

from app.modules.scraping.enrichment.email_extractor import extract_emails

pytestmark = pytest.mark.unit


class TestMailtoLinks:
    def test_it_harvests_a_mailto_address(self) -> None:
        html = '<html><body><a href="mailto:info@acme.example">Email us</a></body></html>'
        assert extract_emails(html) == ["info@acme.example"]

    def test_it_strips_query_params_and_splits_multiple_recipients(self) -> None:
        html = '<a href="mailto:sales@acme.example,support@acme.example?subject=Hi">Contact</a>'
        assert extract_emails(html) == ["sales@acme.example", "support@acme.example"]


class TestVisibleText:
    def test_it_finds_a_plain_address_in_text(self) -> None:
        html = "<html><body><p>Reach us at hello@acme.example today.</p></body></html>"
        assert extract_emails(html) == ["hello@acme.example"]

    def test_it_deobfuscates_bracketed_at_and_dot(self) -> None:
        html = "<body><p>sales [at] acme [dot] example</p></body>"
        assert extract_emails(html) == ["sales@acme.example"]

    def test_it_deobfuscates_parenthesised_variants(self) -> None:
        html = "<body><p>owner (AT) acme (dot) example</p></body>"
        assert extract_emails(html) == ["owner@acme.example"]

    def test_it_decodes_html_entity_obfuscation(self) -> None:
        # The parser decodes &#64; to "@" when reading text, so it is found.
        html = "<body><p>hi&#64;acme.example</p></body>"
        assert extract_emails(html) == ["hi@acme.example"]


class TestNoise:
    def test_it_ignores_script_and_style_contents(self) -> None:
        html = (
            "<html><head><style>a::after{content:'css@evil.example'}</style></head>"
            '<body><script>var t = "tracker@evil.example";</script>'
            "<p>real@acme.example</p></body></html>"
        )
        assert extract_emails(html) == ["real@acme.example"]

    def test_it_returns_raw_candidates_in_discovery_order_mailto_first(self) -> None:
        # mailto is collected before text; the same address can appear from both.
        html = (
            '<a href="mailto:info@acme.example">info@acme.example</a><p>also sales@acme.example</p>'
        )
        assert extract_emails(html) == [
            "info@acme.example",
            "info@acme.example",
            "sales@acme.example",
        ]

    def test_a_page_with_no_addresses_yields_nothing(self) -> None:
        assert extract_emails("<html><body><p>No contact here.</p></body></html>") == []
