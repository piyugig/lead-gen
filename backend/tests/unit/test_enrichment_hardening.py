"""Regression tests for the PR #1 review of the enrichment parsers (I3, P2, P3).

Hostile or sloppy pages must never freeze the service (a quadratic regex holds
the GIL, so a worker thread does not help) or cost a lead (an exception escaping
the enricher drops it).
"""

from __future__ import annotations

import time

import pytest

from app.common.retry import RetryPolicy
from app.core.config import EnrichmentSection
from app.domain.entities import Lead
from app.domain.enums import LeadStatus, SourceType
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.domain.value_objects import Fingerprint, Website
from app.modules.scraping.enrichment.email_extractor import extract_emails
from app.modules.scraping.enrichment.link_finder import find_contact_links
from app.modules.scraping.enrichment.robots import RobotsGate
from app.modules.scraping.enrichment.social_extractor import extract_socials
from app.modules.scraping.enrichment.website_enricher import WebsiteEnricher

pytestmark = pytest.mark.unit

_TIME_LIMIT_S = 1.0


def _elapsed(html: str) -> tuple[list[str], float]:
    started = time.perf_counter()
    found = extract_emails(html)
    return found, time.perf_counter() - started


class TestEmailScanIsLinear:
    """I3: each of these took seconds to minutes with the unbounded regexes."""

    def test_a_long_blank_run_is_fast(self) -> None:
        # body.text(separator=" ") turns an empty grid or an SVG sprite into this.
        found, seconds = _elapsed("<body><p>" + " " * 200_000 + "x</p></body>")
        assert found == []
        assert seconds < _TIME_LIMIT_S

    def test_many_empty_nodes_are_fast(self) -> None:
        html = "<body>" + "<div> </div>\n" * 20_000 + "<p>hi@acme.example</p></body>"
        found, seconds = _elapsed(html)
        assert found == ["hi@acme.example"]
        assert seconds < _TIME_LIMIT_S

    def test_a_long_word_run_is_fast(self) -> None:
        found, seconds = _elapsed("<body><p>" + "a" * 200_000 + "</p></body>")
        assert found == []
        assert seconds < _TIME_LIMIT_S

    def test_a_long_dotted_domain_run_is_fast(self) -> None:
        found, seconds = _elapsed("<body><p>a@" + "a." * 100_000 + "</p></body>")
        assert seconds < _TIME_LIMIT_S
        assert len(found) <= 1

    def test_many_brackets_are_fast(self) -> None:
        found, seconds = _elapsed("<body><p>" + "[ " * 100_000 + "</p></body>")
        assert found == []
        assert seconds < _TIME_LIMIT_S

    def test_obfuscation_across_extra_whitespace_is_still_undone(self) -> None:
        html = "<body><p>sales \n\t [ at ]   acme\n\n(dot)  example</p></body>"
        assert extract_emails(html) == ["sales@acme.example"]

    def test_an_address_after_punctuation_is_found_whole(self) -> None:
        html = "<body><p>Email:info@acme.example, or (sales@acme.example)</p></body>"
        assert extract_emails(html) == ["info@acme.example", "sales@acme.example"]


_MALFORMED = '<a href="http://[your-domain]/contact">Contact</a>'


class TestMalformedHrefs:
    """P2: a malformed href is skipped, not a ValueError that drops the lead."""

    def test_social_extractor_skips_it(self) -> None:
        html = _MALFORMED + '<a href="https://instagram.com/acme">IG</a>'
        assert extract_socials(html) == {"instagram": "https://instagram.com/acme"}

    def test_social_extractor_skips_a_malformed_social_host(self) -> None:
        html = '<a href="https://[instagram.com/acme">x</a>'
        assert extract_socials(html) == {}

    def test_link_finder_skips_it(self) -> None:
        html = _MALFORMED + '<a href="/contact-us">Contact</a>'
        links = find_contact_links(
            html, base_url="https://acme.example/", keywords=["contact"], limit=3
        )
        assert links == ["https://acme.example/contact-us"]


class _Pages(HttpClientPort):
    def __init__(self, pages: dict[str, HttpResponse | Exception]) -> None:
        self._pages = pages

    async def get(self, url: str) -> HttpResponse:
        result = self._pages.get(url)
        if result is None:
            return HttpResponse(url=url, status_code=404, content_type="text/html", text="")
        if isinstance(result, Exception):
            raise result
        return result

    async def aclose(self) -> None:
        return None


async def _no_sleep(_delay: float) -> None:
    return None


def _enricher(http: HttpClientPort) -> WebsiteEnricher:
    config = EnrichmentSection(
        enabled=True,
        request_timeout_ms=5000,
        user_agent="TestBot/1.0",
        max_emails_per_lead=10,
        respect_robots=False,
        max_contact_pages=3,
        contact_link_keywords=["contact"],
        retry_max_attempts=1,
        retry_base_delay_s=0.0,
        retry_max_delay_s=0.0,
        retry_multiplier=1.0,
        retry_jitter=0.0,
    )
    return WebsiteEnricher(
        http,
        config=config,
        retry_policy=RetryPolicy(max_attempts=1, base_delay_seconds=0.0, jitter=0.0),
        sleep=_no_sleep,
        jitter_source=lambda: 0.0,
    )


def _lead() -> Lead:
    return Lead(
        fingerprint=Fingerprint.of("google_maps", "ref-1"),
        source=SourceType.GOOGLE_MAPS,
        name="Acme Dental",
        website=Website("https://acme.example"),
    )


class TestEnricherNeverDropsTheLead:
    async def test_a_page_with_a_malformed_href_is_still_enriched(self) -> None:
        page = HttpResponse(
            url="https://acme.example",
            status_code=200,
            content_type="text/html",
            text=_MALFORMED + "<p>hi@acme.example</p>",
        )
        lead = await _enricher(_Pages({"https://acme.example": page})).enrich(_lead())
        assert lead.status is LeadStatus.ENRICHED
        assert [email.value for email in lead.emails] == ["hi@acme.example"]

    async def test_an_unexpected_error_is_an_enrichment_failure(self) -> None:
        http = _Pages({"https://acme.example": RuntimeError("parser bug")})
        lead = await _enricher(http).enrich(_lead())
        assert lead.status is LeadStatus.ENRICHMENT_FAILED


class _Robots(HttpClientPort):
    def __init__(self, body: str) -> None:
        self._body = body

    async def get(self, url: str) -> HttpResponse:
        return HttpResponse(url=url, status_code=200, content_type="text/plain", text=self._body)

    async def aclose(self) -> None:
        return None


class TestRobotsFailsOpen:
    """P3: a robots.txt the stdlib cannot re-quote allows, instead of raising."""

    async def test_a_lone_surrogate_rule_allows(self) -> None:
        gate = RobotsGate(
            _Robots("User-agent: *\nDisallow: /\ud800\n"), user_agent="TestBot", enabled=True
        )
        assert await gate.allows("https://acme.example/contact") is True

    async def test_a_lone_surrogate_in_the_checked_url_allows(self) -> None:
        gate = RobotsGate(
            _Robots("User-agent: *\nDisallow: /private/\n"), user_agent="TestBot", enabled=True
        )
        assert await gate.allows("https://acme.example/\ud800") is True
