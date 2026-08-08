"""Tests for `find_contact_links` -- choosing pages to follow (Step 4, Module 3).

Pure: homepage HTML + a base URL in, a bounded list of same-site contact/about
URLs out. No fetching happens here.
"""

from __future__ import annotations

import pytest

from app.modules.scraping.enrichment.link_finder import find_contact_links

pytestmark = pytest.mark.unit

_KEYWORDS = ("contact", "about", "reach", "impressum")
_BASE = "https://acme.example/"


def _find(html: str, *, limit: int = 5, base: str = _BASE) -> list[str]:
    return find_contact_links(html, base_url=base, keywords=_KEYWORDS, limit=limit)


class TestMatching:
    def test_it_matches_a_keyword_in_the_path(self) -> None:
        html = '<a href="/contact-us">Get in touch</a>'
        assert _find(html) == ["https://acme.example/contact-us"]

    def test_it_matches_a_keyword_in_the_anchor_text(self) -> None:
        html = '<a href="/company/team">About the studio</a>'
        assert _find(html) == ["https://acme.example/company/team"]

    def test_it_resolves_relative_and_absolute_links(self) -> None:
        html = '<a href="about.html">About</a><a href="https://acme.example/contact">Contact</a>'
        assert _find(html) == [
            "https://acme.example/about.html",
            "https://acme.example/contact",
        ]

    def test_a_page_with_no_matching_links_yields_nothing(self) -> None:
        assert _find('<a href="/pricing">Pricing</a><a href="/blog">Blog</a>') == []


class TestSiteScoping:
    def test_it_allows_www_and_subdomains_of_the_same_site(self) -> None:
        html = (
            '<a href="https://www.acme.example/contact">A</a>'
            '<a href="https://help.acme.example/about">B</a>'
        )
        assert _find(html) == [
            "https://www.acme.example/contact",
            "https://help.acme.example/about",
        ]

    def test_it_excludes_off_site_links(self) -> None:
        html = (
            '<a href="https://facebook.com/acme/about">About us on FB</a>'
            '<a href="/contact">Contact</a>'
        )
        assert _find(html) == ["https://acme.example/contact"]

    def test_it_excludes_non_web_schemes(self) -> None:
        html = (
            '<a href="mailto:hi@acme.example">Contact</a>'
            '<a href="tel:+1234">Contact by phone</a>'
            '<a href="/contact">Contact</a>'
        )
        assert _find(html) == ["https://acme.example/contact"]


class TestNormalisationAndBounds:
    def test_it_drops_fragments_and_deduplicates_preserving_order(self) -> None:
        html = (
            '<a href="/contact#form">Contact</a>'
            '<a href="/contact">Contact again</a>'
            '<a href="/about">About</a>'
        )
        assert _find(html) == ["https://acme.example/contact", "https://acme.example/about"]

    def test_it_skips_the_homepage_itself(self) -> None:
        html = '<a href="/">Contact home</a><a href="/about">About</a>'
        assert _find(html) == ["https://acme.example/about"]

    def test_it_caps_at_the_limit(self) -> None:
        html = '<a href="/contact">c</a><a href="/about">a</a><a href="/reach">r</a>'
        assert _find(html, limit=2) == [
            "https://acme.example/contact",
            "https://acme.example/about",
        ]

    def test_a_zero_limit_returns_nothing(self) -> None:
        assert _find('<a href="/contact">Contact</a>', limit=0) == []
