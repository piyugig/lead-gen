"""Tests for the social/contact link extractor (Milestone 4)."""

from __future__ import annotations

import pytest

from app.domain.social import FACEBOOK, INSTAGRAM, LINKEDIN, TWITTER, WHATSAPP, YOUTUBE
from app.modules.scraping.enrichment.social_extractor import extract_socials

pytestmark = pytest.mark.unit


def _page(*anchors: str) -> str:
    body = "".join(f'<a href="{href}">link</a>' for href in anchors)
    return f"<html><body>{body}</body></html>"


class TestFindsEachPlatform:
    def test_it_finds_all_six_platforms(self) -> None:
        html = _page(
            "https://www.instagram.com/acmecorp",
            "https://wa.me/12125551234",
            "https://www.linkedin.com/company/acme",
            "https://facebook.com/AcmeCorp",
            "https://twitter.com/acme",
            "https://youtube.com/@acme",
        )
        socials = extract_socials(html)
        assert socials == {
            INSTAGRAM: "https://www.instagram.com/acmecorp",
            WHATSAPP: "https://wa.me/12125551234",
            LINKEDIN: "https://www.linkedin.com/company/acme",
            FACEBOOK: "https://facebook.com/AcmeCorp",
            TWITTER: "https://twitter.com/acme",
            YOUTUBE: "https://youtube.com/@acme",
        }

    def test_x_com_counts_as_twitter(self) -> None:
        assert extract_socials(_page("https://x.com/acme"))[TWITTER] == "https://x.com/acme"

    def test_youtu_be_and_instagr_am_short_hosts(self) -> None:
        socials = extract_socials(_page("https://youtu.be/abc123", "https://instagr.am/acme"))
        assert socials[YOUTUBE] == "https://youtu.be/abc123"
        assert socials[INSTAGRAM] == "https://instagr.am/acme"


class TestFirstWins:
    def test_the_first_link_per_platform_is_kept(self) -> None:
        html = _page("https://instagram.com/first", "https://instagram.com/second")
        assert extract_socials(html)[INSTAGRAM] == "https://instagram.com/first"


class TestSkips:
    def test_share_and_intent_widgets_are_skipped(self) -> None:
        html = _page(
            "https://www.facebook.com/sharer/sharer.php?u=x",
            "https://twitter.com/intent/tweet?url=x",
            "https://www.linkedin.com/shareArticle?url=x",
        )
        assert extract_socials(html) == {}

    def test_a_bare_domain_with_no_handle_is_skipped(self) -> None:
        assert extract_socials(_page("https://facebook.com/", "https://x.com")) == {}

    def test_relative_and_non_web_links_are_ignored(self) -> None:
        html = _page("/about", "mailto:info@acme.test", "tel:+12125551234", "#top")
        assert extract_socials(html) == {}

    def test_an_unrelated_host_is_not_matched(self) -> None:
        # A host that merely contains a platform word must not match.
        assert extract_socials(_page("https://notfacebook.com/acme")) == {}


class TestRobustness:
    def test_a_protocol_relative_link_is_read(self) -> None:
        assert extract_socials(_page("//instagram.com/acme"))[INSTAGRAM] == "//instagram.com/acme"

    def test_host_matching_is_case_insensitive(self) -> None:
        assert extract_socials(_page("https://Instagram.com/Acme"))[INSTAGRAM]

    def test_empty_html_yields_nothing(self) -> None:
        assert extract_socials("<html><body></body></html>") == {}
