"""Tests for `WebsiteEnricher` -- the enrichment orchestration (Step 4, Module 4).

Driven by a fake `HttpClientPort` mapping URLs to canned responses (or errors), so
they assert the whole flow -- robots gating, homepage fetch + retry, contact-page
following, status semantics -- with no network.
"""

from __future__ import annotations

import pytest

from app.common.retry import RetryPolicy
from app.core.config import EnrichmentSection
from app.core.exceptions import WebsiteUnreachableError
from app.domain.entities import Lead
from app.domain.enums import LeadStatus, SourceType
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.domain.value_objects import Fingerprint, Website
from app.modules.scraping.enrichment.website_enricher import WebsiteEnricher

pytestmark = pytest.mark.unit

_HOMEPAGE = "https://acme.example"


class _FakeHttp(HttpClientPort):
    """Serves canned responses (or raises) keyed by URL; records what was fetched."""

    def __init__(self, pages: dict[str, HttpResponse | Exception]) -> None:
        self._pages = pages
        self.requested: list[str] = []

    async def get(self, url: str) -> HttpResponse:
        self.requested.append(url)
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


def _html(url: str, body: str) -> HttpResponse:
    return HttpResponse(url=url, status_code=200, content_type="text/html", text=body)


def _config(**overrides: object) -> EnrichmentSection:
    base: dict[str, object] = {
        "enabled": True,
        "request_timeout_ms": 5000,
        "user_agent": "TestBot/1.0",
        "max_emails_per_lead": 10,
        "email_denylist": [],
        "respect_robots": False,
        "max_contact_pages": 3,
        "contact_link_keywords": ["contact", "about"],
        "retry_max_attempts": 2,
        "retry_base_delay_s": 0.0,
        "retry_max_delay_s": 0.0,
        "retry_multiplier": 2.0,
        "retry_jitter": 0.0,
    }
    base.update(overrides)
    return EnrichmentSection(**base)  # type: ignore[arg-type]


def _enricher(http: HttpClientPort, **config_overrides: object) -> WebsiteEnricher:
    return WebsiteEnricher(
        http,
        config=_config(**config_overrides),
        retry_policy=RetryPolicy(max_attempts=2, base_delay_seconds=0.0, jitter=0.0),
        sleep=_no_sleep,
        jitter_source=lambda: 0.0,
    )


def _lead(*, website: str | None = _HOMEPAGE) -> Lead:
    return Lead(
        fingerprint=Fingerprint.of("google_maps", "ref-1"),
        source=SourceType.GOOGLE_MAPS,
        name="Acme Dental",
        website=Website(website) if website is not None else None,
    )


def _emails(lead: Lead) -> list[str]:
    return [email.value for email in lead.emails]


class TestSocials:
    async def test_it_harvests_social_links_from_the_homepage(self) -> None:
        body = (
            '<a href="mailto:info@acme.example">Email</a>'
            '<a href="https://instagram.com/acme">IG</a>'
            '<a href="https://wa.me/12125551234">WhatsApp</a>'
            '<a href="https://linkedin.com/company/acme">LinkedIn</a>'
        )
        result = await _enricher(_FakeHttp({_HOMEPAGE: _html(_HOMEPAGE, body)})).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert dict(result.socials) == {
            "instagram": "https://instagram.com/acme",
            "whatsapp": "https://wa.me/12125551234",
            "linkedin": "https://linkedin.com/company/acme",
        }
        assert _emails(result) == ["info@acme.example"]

    async def test_a_contact_page_fills_a_platform_the_homepage_lacked(self) -> None:
        contact_url = "https://acme.example/contact"
        homepage = _html(
            _HOMEPAGE,
            f'<a href="{contact_url}">Contact</a><a href="https://instagram.com/acme">IG</a>',
        )
        contact = _html(contact_url, '<a href="https://facebook.com/acme">FB</a>')
        http = _FakeHttp({_HOMEPAGE: homepage, contact_url: contact})

        result = await _enricher(http).enrich(_lead())

        assert result.socials["instagram"] == "https://instagram.com/acme"
        assert result.socials["facebook"] == "https://facebook.com/acme"

    async def test_a_site_with_no_socials_still_enriches(self) -> None:
        http = _FakeHttp({_HOMEPAGE: _html(_HOMEPAGE, "<p>nothing social here</p>")})
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert result.socials == {}


class TestNoOpCases:
    async def test_a_lead_without_a_website_is_returned_unchanged(self) -> None:
        http = _FakeHttp({})
        result = await _enricher(http).enrich(_lead(website=None))

        assert result.status is LeadStatus.NEW
        assert result.emails == ()
        assert http.requested == []

    async def test_when_disabled_it_is_a_no_op(self) -> None:
        http = _FakeHttp({_HOMEPAGE: _html(_HOMEPAGE, "mailto:info@acme.example")})
        result = await _enricher(http, enabled=False).enrich(_lead())

        assert result.status is LeadStatus.NEW
        assert http.requested == []


class TestHomepage:
    async def test_it_harvests_emails_from_the_homepage(self) -> None:
        http = _FakeHttp(
            {_HOMEPAGE: _html(_HOMEPAGE, '<a href="mailto:info@acme.example">Email</a>')}
        )
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert _emails(result) == ["info@acme.example"]
        assert result.primary_email is not None
        assert result.primary_email.value == "info@acme.example"

    async def test_a_reachable_site_with_no_emails_is_still_enriched(self) -> None:
        http = _FakeHttp({_HOMEPAGE: _html(_HOMEPAGE, "<p>No address here.</p>")})
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert result.emails == ()

    async def test_a_non_2xx_homepage_is_enriched_empty_not_failed(self) -> None:
        # O1: only a transport failure is ENRICHMENT_FAILED; a 500 is reachable.
        http = _FakeHttp({_HOMEPAGE: HttpResponse(_HOMEPAGE, 500, "text/html", "server error")})
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert result.emails == ()

    async def test_an_unreachable_homepage_marks_the_lead_failed(self) -> None:
        http = _FakeHttp({_HOMEPAGE: WebsiteUnreachableError("down")})
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHMENT_FAILED
        assert result.emails == ()


class TestContactPages:
    async def test_it_follows_a_contact_link_and_merges_emails(self) -> None:
        http = _FakeHttp(
            {
                _HOMEPAGE: _html(_HOMEPAGE, '<a href="/contact">Contact us</a>'),
                f"{_HOMEPAGE}/contact": _html(
                    f"{_HOMEPAGE}/contact", "<p>reach hello@acme.example</p>"
                ),
            }
        )
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert _emails(result) == ["hello@acme.example"]
        assert f"{_HOMEPAGE}/contact" in http.requested

    async def test_emails_are_deduplicated_across_pages(self) -> None:
        http = _FakeHttp(
            {
                _HOMEPAGE: _html(
                    _HOMEPAGE,
                    '<a href="mailto:info@acme.example">e</a><a href="/contact">Contact</a>',
                ),
                f"{_HOMEPAGE}/contact": _html(
                    f"{_HOMEPAGE}/contact", "<p>info@acme.example and sales@acme.example</p>"
                ),
            }
        )
        result = await _enricher(http).enrich(_lead())

        assert _emails(result) == ["info@acme.example", "sales@acme.example"]

    async def test_a_failing_contact_page_is_skipped_not_fatal(self) -> None:
        http = _FakeHttp(
            {
                _HOMEPAGE: _html(
                    _HOMEPAGE,
                    '<a href="mailto:info@acme.example">e</a><a href="/contact">Contact</a>',
                ),
                f"{_HOMEPAGE}/contact": WebsiteUnreachableError("subpage down"),
            }
        )
        result = await _enricher(http).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert _emails(result) == ["info@acme.example"]

    async def test_the_contact_page_budget_is_capped(self) -> None:
        http = _FakeHttp(
            {
                _HOMEPAGE: _html(_HOMEPAGE, '<a href="/contact">c</a><a href="/about">a</a>'),
                f"{_HOMEPAGE}/contact": _html(f"{_HOMEPAGE}/contact", "x@acme.example"),
                f"{_HOMEPAGE}/about": _html(f"{_HOMEPAGE}/about", "y@acme.example"),
            }
        )
        result = await _enricher(http, max_contact_pages=1).enrich(_lead())

        assert f"{_HOMEPAGE}/contact" in http.requested
        assert f"{_HOMEPAGE}/about" not in http.requested
        assert _emails(result) == ["x@acme.example"]


class TestRobots:
    async def test_a_robots_disallowed_homepage_is_skipped_and_enriched_empty(self) -> None:
        http = _FakeHttp(
            {
                f"{_HOMEPAGE}/robots.txt": HttpResponse(
                    f"{_HOMEPAGE}/robots.txt", 200, "text/plain", "User-agent: *\nDisallow: /\n"
                ),
                _HOMEPAGE: _html(_HOMEPAGE, "mailto:info@acme.example"),
            }
        )
        result = await _enricher(http, respect_robots=True).enrich(_lead())

        assert result.status is LeadStatus.ENRICHED
        assert result.emails == ()
        assert _HOMEPAGE not in http.requested  # never fetched, robots forbade it

    async def test_a_robots_blocked_contact_page_is_skipped(self) -> None:
        http = _FakeHttp(
            {
                f"{_HOMEPAGE}/robots.txt": HttpResponse(
                    f"{_HOMEPAGE}/robots.txt",
                    200,
                    "text/plain",
                    "User-agent: *\nDisallow: /contact\n",
                ),
                _HOMEPAGE: _html(
                    _HOMEPAGE,
                    '<a href="mailto:info@acme.example">e</a><a href="/contact">Contact</a>',
                ),
                f"{_HOMEPAGE}/contact": _html(f"{_HOMEPAGE}/contact", "secret@acme.example"),
            }
        )
        result = await _enricher(http, respect_robots=True).enrich(_lead())

        assert _emails(result) == ["info@acme.example"]
        assert f"{_HOMEPAGE}/contact" not in http.requested
