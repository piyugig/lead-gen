"""Fixture-driven tests for the Google Maps parser (no browser).

The saved fixtures in tests/fixtures/google_maps/ are the contract: they stand in
for real Google markup, and these tests assert exact `RawBusiness` fields, the
fallback behaviour, and the three zero-card outcomes (empty search / anti-bot
wall / stale selectors).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.core.exceptions import ParseError
from app.domain.entities import RawBusiness
from app.domain.enums import SourceType
from app.modules.scraping.extraction import element_present, validate_transforms
from app.modules.scraping.providers.google_maps import selectors
from app.modules.scraping.providers.google_maps.parser import (
    detect_block,
    parse_detail,
    parse_snapshot,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent.parent / "fixtures" / "google_maps"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


class TestSelectorsData:
    def test_the_field_map_uses_only_known_transforms(self) -> None:
        # A typo in a transform name in selectors.py must fail loudly.
        validate_transforms(selectors.FIELD_MAP)

    def test_the_consent_selectors_match_the_consent_fixture(self) -> None:
        consent = _fixture("consent_wall.html")
        assert element_present(consent, selectors.CONSENT_BUTTONS[0])


class TestHappyPath:
    def test_parses_every_field_of_a_full_card(self) -> None:
        businesses = parse_snapshot(_fixture("results_feed.html"))
        assert len(businesses) == 3
        # Compare every field but `extra`, which now carries the place_url for the
        # detail fallback (asserted separately below).
        assert replace(businesses[0], extra={}) == RawBusiness(
            source=SourceType.GOOGLE_MAPS,
            name="Acme Dental Clinic",
            source_ref="0x396c4b1234567890:0xabcdef1234567890",
            category="Dental clinic",
            raw_phone="+91 98765 43210",
            raw_website="https://acmedental.example.com/",
            address="MI Road, C Scheme",
            rating=4.6,
            reviews_count=128,
        )
        assert businesses[0].extra["place_url"]  # retained for the detail fetch

    def test_a_card_without_a_phone_yields_none_for_it(self) -> None:
        businesses = parse_snapshot(_fixture("results_feed.html"))
        city_dental = businesses[2]
        assert city_dental.name == "City Dental Care"
        assert city_dental.raw_phone is None
        assert city_dental.raw_website == "https://citydental.example.com/"

    def test_website_tracking_params_are_stripped(self) -> None:
        acme = parse_snapshot(_fixture("results_feed.html"))[0]
        assert acme.raw_website == "https://acmedental.example.com/"  # utm_* removed


class TestMissingFields:
    def test_missing_optional_fields_become_none_without_dropping_the_lead(self) -> None:
        businesses = parse_snapshot(_fixture("missing_fields.html"))
        assert len(businesses) == 2
        first = businesses[0]
        assert first.name == "New Dental Studio"
        assert first.category == "Dental clinic"
        assert first.address == "Jagatpura"
        assert first.rating is None
        assert first.reviews_count is None
        assert first.raw_phone is None
        assert first.raw_website is None
        assert first.source_ref == "0x396c4b1111111111:0x2222222222222222"


class TestLayoutVariation:
    def test_fallback_selectors_recover_name_and_website(self) -> None:
        businesses = parse_snapshot(_fixture("layout_variation.html"))
        assert len(businesses) == 2

        # Card 1: name via the .fontHeadlineSmall fallback; website via .lcr4fd;
        # the "1,024" review count and the "#contact" fragment are normalised.
        green_valley = businesses[0]
        assert green_valley.name == "Green Valley Dental"
        assert green_valley.reviews_count == 1024
        assert green_valley.raw_website == "https://greenvalley.example.com/"

    def test_name_falls_back_to_the_link_aria_label(self) -> None:
        # Card 2 has no headline element at all -> name comes from name_aria.
        sunrise = parse_snapshot(_fixture("layout_variation.html"))[1]
        assert sunrise.name == "Sunrise Dental"
        assert sunrise.category == "Dentist"
        assert sunrise.address == "Bani Park"


class TestLiveCardShape:
    """Regressions pinned against `live_card_rows.html`, a verbatim live capture.

    Both bugs below shipped while every hand-written fixture passed, because the
    fixtures encoded a card shape Google does not serve. These assert against
    the real markup instead.
    """

    def test_the_category_is_the_category_and_not_the_rating(self) -> None:
        # A bare `div.W4Efsd` matches the rating row first, which silently put
        # "5.0" in category and left address None on every lead.
        businesses = parse_snapshot(_fixture("live_card_rows.html"))
        assert [b.category for b in businesses] == [
            "Dental clinic",
            "Dental clinic",
            "Dental clinic",
            "Dentist",
        ]
        for business in businesses:
            assert business.address
            assert business.rating is not None
            # The rating must not have leaked into the text fields.
            assert business.category != str(business.rating)

    def test_icon_glyphs_are_stripped_from_the_address(self) -> None:
        # Dental Seva's info line is "Dental clinic \u00b7 \ue934 \u00b7 169-170,
        # Akshardham Mandir Rd"; the private-use glyph must not head the address.
        seva = next(
            b for b in parse_snapshot(_fixture("live_card_rows.html")) if b.name == "Dental Seva"
        )
        assert seva.category == "Dental clinic"
        assert seva.address == "169-170, Akshardham Mandir Rd"

    def test_no_parsed_field_retains_a_private_use_codepoint(self) -> None:
        for business in parse_snapshot(_fixture("live_card_rows.html")):
            for value in (business.name, business.category, business.address):
                assert value is None or not any("\ue000" <= ch <= "\uf8ff" for ch in value)


class TestAdRedirectorWebsites:
    """A sponsored card's "Website" button is a Google ad click-through link.

    Following one bills the advertiser for a click and lands enrichment on a
    Google interstitial, so it must never reach the lead as a website.
    """

    def _feed(self, href: str) -> str:
        return (
            '<div role="feed"><div><div class="Nv2PK">'
            '<a class="hfpxzc" href="https://www.google.com/maps/place/X/data=!4m5!3m4'
            '!1s0x1:0x2!8m2!3d26!4d75" aria-label="Sponsored Dental"></a>'
            '<div class="qBF1Pd fontHeadlineSmall">Sponsored Dental</div>'
            '<div class="W4Efsd"><div class="W4Efsd">Dentist · Tonk Road</div></div>'
            f'<a class="lcr4fd" data-value="Website" href="{href}"></a>'
            "</div></div></div>"
        )

    def test_a_destinationless_ad_redirector_becomes_no_website(self) -> None:
        # The shape Maps actually serves: identifiers and signatures only, with
        # no destination anywhere in the query.
        href = (
            "https://www.google.com/aclk?sa=L&amp;ai=DChsSEwjq6JCg&amp;co=1"
            "&amp;sig=AOD64_3jzJavS4&amp;gclid=abc&amp;ctype=99&amp;nis=6"
        )
        business = parse_snapshot(self._feed(href))[0]
        assert business.name == "Sponsored Dental"  # the lead itself survives
        assert business.raw_website is None

    def test_an_ad_redirector_carrying_a_destination_is_unwrapped(self) -> None:
        href = (
            "https://www.googleadservices.com/pagead/aclk?sa=L&amp;ai=xyz"
            "&amp;adurl=https%3A%2F%2Fsponsored-dental.example.com%2F%3Futm_source%3Dads"
        )
        business = parse_snapshot(self._feed(href))[0]
        # Unwrapped *and* de-tracked, exactly as a directly-linked site would be.
        assert business.raw_website == "https://sponsored-dental.example.com/"

    def test_the_sponsored_card_in_the_live_capture_yields_no_website(self) -> None:
        krishna = next(
            b
            for b in parse_snapshot(_fixture("live_card_rows.html"))
            if b.name == "Krishna Dental Care"
        )
        assert krishna.raw_website is None
        assert krishna.category == "Dental clinic"  # the rest of the card still parses

    def test_an_ordinary_website_is_left_alone(self) -> None:
        business = parse_snapshot(self._feed("https://realdental.example.com/"))[0]
        assert business.raw_website == "https://realdental.example.com/"


class TestZeroCardOutcomes:
    def test_an_empty_search_returns_no_records(self) -> None:
        assert parse_snapshot(_fixture("no_results.html")) == []

    def test_a_consent_wall_returns_no_records(self) -> None:
        assert parse_snapshot(_fixture("consent_wall.html")) == []

    def test_a_captcha_page_returns_no_records(self) -> None:
        assert parse_snapshot(_fixture("captcha.html")) == []

    def test_a_present_feed_with_no_cards_raises_parse_error(self) -> None:
        # The feed loaded but the card selector matched nothing and there is no
        # "no results" wall -- the stale-selectors alarm.
        stale = '<div role="feed"><div class="SomethingElse">x</div></div>'
        with pytest.raises(ParseError, match="stale"):
            parse_snapshot(stale)

    def test_a_page_without_a_feed_yet_returns_no_records(self) -> None:
        # An early snapshot before the feed rendered is not an error.
        assert parse_snapshot("<html><body>loading</body></html>") == []


class TestBlockDetection:
    def test_detects_a_captcha_page(self) -> None:
        assert detect_block(_fixture("captcha.html")) == "captcha"

    def test_detects_an_outright_block(self) -> None:
        assert detect_block("<html><body>Error 403: access denied</body></html>") == "block"

    def test_a_normal_feed_is_not_a_block(self) -> None:
        assert detect_block(_fixture("results_feed.html")) is None


class TestPlaceUrlRetained:
    def test_cards_keep_their_place_url_for_the_detail_fetch(self) -> None:
        # The detail fallback needs the full place link, not just the source_ref.
        businesses = parse_snapshot(_fixture("results_feed.html"))
        assert all("place_url" in b.extra and b.extra["place_url"] for b in businesses)


class TestParseDetail:
    def test_it_extracts_phone_website_and_address(self) -> None:
        detail = parse_detail(_fixture("detail_page.html"))
        # Phone comes from the data-item-id ("phone:tel:+91...") -- language-neutral.
        assert detail.phone == "+911412345678"
        assert detail.website == "https://www.citydentalcare.example/"
        assert detail.address == "169-170, Akshardham Mandir Rd, Jaipur, Rajasthan 302017"

    def test_missing_fields_are_none_not_an_error(self) -> None:
        detail = parse_detail("<html><body><h1 class='DUwDvf'>No contact</h1></body></html>")
        assert detail.phone is None
        assert detail.website is None
        assert detail.address is None

    def test_a_google_redirector_website_is_dropped(self) -> None:
        html = (
            '<html><body><a data-item-id="authority" '
            'href="https://www.google.com/aclk?sa=L&adurl=">site</a></body></html>'
        )
        assert parse_detail(html).website is None
