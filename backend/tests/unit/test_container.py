"""Tests for the composition root's scraper wiring (Step 3b-ii, Module 6).

The container is the one place the Google Maps provider is built and registered.
These assert that the Step-5 job runner will find a working, correctly-keyed
registry, that the provider's retry policy is sourced from configuration (not
hardcoded), and that assembling the graph launches no browser -- construction
stays lazy, as the rest of the container promises.
"""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.core.container import build_container
from app.domain.enums import SourceType
from app.infrastructure.browser import PlaywrightBrowser
from app.infrastructure.http import HttpxClient
from app.modules.scraping.enrichment.website_enricher import WebsiteEnricher
from app.modules.scraping.providers.google_maps.provider import GoogleMapsScraper
from app.modules.scraping.providers.openstreetmap import OpenStreetMapScraper

pytestmark = pytest.mark.unit


class TestScraperRegistryWiring:
    def test_the_registry_holds_the_configured_providers(self, settings: Settings) -> None:
        # Both providers are enabled in the default config, Google Maps first.
        registry = build_container(settings).scraper_registry

        assert registry.available == (SourceType.GOOGLE_MAPS, SourceType.OPEN_STREET_MAP)
        assert SourceType.GOOGLE_MAPS in registry
        assert SourceType.OPEN_STREET_MAP in registry

    def test_the_registered_scrapers_are_the_right_providers(self, settings: Settings) -> None:
        registry = build_container(settings).scraper_registry
        google = registry.get(SourceType.GOOGLE_MAPS)
        osm = registry.get(SourceType.OPEN_STREET_MAP)

        assert isinstance(google, GoogleMapsScraper)
        assert isinstance(osm, OpenStreetMapScraper)
        assert osm.source is SourceType.OPEN_STREET_MAP

    def test_openstreetmap_is_absent_when_disabled(self, settings: Settings) -> None:
        disabled = settings.model_copy(
            update={"openstreetmap": settings.openstreetmap.model_copy(update={"enabled": False})}
        )
        registry = build_container(disabled).scraper_registry

        assert registry.available == (SourceType.GOOGLE_MAPS,)
        assert SourceType.OPEN_STREET_MAP not in registry

    def test_the_registry_is_built_once_and_cached(self, settings: Settings) -> None:
        container = build_container(settings)

        assert container.scraper_registry is container.scraper_registry

    def test_the_osm_retry_policy_is_taken_from_configuration(self, settings: Settings) -> None:
        policy = build_container(settings)._osm_retry_policy()
        osm = settings.openstreetmap

        assert policy.max_attempts == osm.retry_max_attempts
        assert policy.base_delay_seconds == osm.retry_base_delay_s
        assert policy.jitter == osm.retry_jitter


class TestRetryPolicyIsConfigured:
    def test_the_retry_policy_is_taken_from_configuration(self, settings: Settings) -> None:
        # The policy must mirror the ScrapingSection knobs, so an operator can
        # retune backoff without touching code.
        policy = build_container(settings)._scrape_retry_policy()
        scraping = settings.scraping

        assert policy.max_attempts == scraping.retry_max_attempts
        assert policy.base_delay_seconds == scraping.retry_base_delay_s
        assert policy.max_delay_seconds == scraping.retry_max_delay_s
        assert policy.multiplier == scraping.retry_multiplier
        assert policy.jitter == scraping.retry_jitter


class TestConstructionStaysLazy:
    def test_building_the_registry_does_not_launch_the_browser(self, settings: Settings) -> None:
        container = build_container(settings)

        _ = container.scraper_registry

        browser = container.browser
        assert isinstance(browser, PlaywrightBrowser)
        assert browser.health_snapshot()["state"] == "idle"


class TestEnrichmentWiring:
    async def test_the_enricher_is_a_website_enricher(self, settings: Settings) -> None:
        container = build_container(settings)
        try:
            assert isinstance(container.enricher, WebsiteEnricher)
        finally:
            await container.http_client.aclose()

    async def test_the_http_client_is_the_httpx_adapter(self, settings: Settings) -> None:
        container = build_container(settings)
        try:
            assert isinstance(container.http_client, HttpxClient)
        finally:
            await container.http_client.aclose()

    async def test_the_client_and_enricher_are_built_once_and_cached(
        self, settings: Settings
    ) -> None:
        container = build_container(settings)
        try:
            assert container.http_client is container.http_client
            assert container.enricher is container.enricher
        finally:
            await container.http_client.aclose()

    def test_the_enrichment_retry_policy_is_from_configuration(self, settings: Settings) -> None:
        policy = build_container(settings)._enrichment_retry_policy()
        enrichment = settings.enrichment
        assert policy.max_attempts == enrichment.retry_max_attempts
        assert policy.base_delay_seconds == enrichment.retry_base_delay_s
        assert policy.jitter == enrichment.retry_jitter


def _with_proxy(settings: Settings, **overrides: object) -> Settings:
    """The same settings with the proxy switched on (plus any scope overrides)."""
    proxy = settings.proxy.model_copy(
        update={
            "enabled": True,
            "server": "http://gateway.test:8000",
            "username": "tenant",
            "password": "secret",
            **overrides,
        }
    )
    return settings.model_copy(update={"proxy": proxy})


class TestProxyWiring:
    """Which outbound traffic leaves through the proxy is the container's call (M6, P4.2)."""

    def test_no_proxy_is_built_when_proxying_is_off(self, settings: Settings) -> None:
        container = build_container(settings)

        assert container._proxy() is None
        assert container._browser_proxy() is None
        assert container._http_proxy_url(use_proxy=True) is None

    def test_the_proxy_is_built_from_configuration(self, settings: Settings) -> None:
        proxy = build_container(_with_proxy(settings))._proxy()

        assert proxy is not None
        assert proxy.server == "http://gateway.test:8000"
        assert proxy.username == "tenant"
        assert proxy.password == "secret"

    def test_the_browser_is_wired_with_the_proxy(self, settings: Settings) -> None:
        container = build_container(_with_proxy(settings))

        browser = container.browser

        assert isinstance(browser, PlaywrightBrowser)
        # Reported on /health so an operator can confirm scrapes are not going
        # out over the server's own IP.
        assert browser.health_snapshot()["proxy"] == "on"

    def test_the_browser_scope_can_be_turned_off_alone(self, settings: Settings) -> None:
        container = build_container(_with_proxy(settings, use_for_browser=False))

        assert container._browser_proxy() is None
        assert container._proxy() is not None  # still configured, just not for the browser

    def test_the_http_url_carries_the_credentials(self, settings: Settings) -> None:
        container = build_container(_with_proxy(settings))

        assert container._http_proxy_url(use_proxy=True) == "http://tenant:secret@gateway.test:8000"

    def test_a_client_outside_the_configured_scopes_goes_direct(self, settings: Settings) -> None:
        # OpenStreetMap defaults out of scope: shared proxy IPs are frequently
        # blocked by Nominatim/Overpass.
        container = build_container(_with_proxy(settings))

        assert container._settings.proxy.use_for_openstreetmap is False
        assert container._http_proxy_url(use_proxy=False) is None

    def test_the_startup_summary_lists_the_scopes_without_the_password(
        self, settings: Settings
    ) -> None:
        summary = build_container(_with_proxy(settings))._proxy_summary()

        assert "secret" not in summary
        assert summary == "http://gateway.test:8000 (authenticated) -> browser,enrichment"

    def test_the_startup_summary_is_off_when_disabled(self, settings: Settings) -> None:
        assert build_container(settings)._proxy_summary() == "off"
