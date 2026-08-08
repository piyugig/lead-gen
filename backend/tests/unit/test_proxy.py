"""Tests for the outbound proxy value object and its adapter mappings (M6, P4.2).

Three things have to hold for a proxy to be usable: the httpx URL form must
survive credentials containing URL-significant characters, the Playwright form
must omit credentials when there are none, and a log line must never carry the
password. Each is asserted here, with no network and no Chromium -- constructing
`PlaywrightBrowser` does not launch a browser.
"""

from __future__ import annotations

import pytest

from app.common.proxy import ProxyConfig
from app.core.config import Settings
from app.infrastructure.browser import PlaywrightBrowser

pytestmark = pytest.mark.unit


class TestProxyUrl:
    def test_an_anonymous_proxy_is_its_server_url(self) -> None:
        proxy = ProxyConfig(server="http://gateway.test:8000")

        assert proxy.as_url() == "http://gateway.test:8000"
        assert proxy.has_credentials is False

    def test_credentials_are_embedded_for_httpx(self) -> None:
        proxy = ProxyConfig(server="http://gateway.test:8000", username="user", password="secret")

        assert proxy.as_url() == "http://user:secret@gateway.test:8000"
        assert proxy.has_credentials is True

    def test_credentials_are_percent_encoded(self) -> None:
        # Proxy providers hand out passwords containing @ : / all the time; left
        # raw, they would split the URL at the wrong place and the client would
        # dial a host that does not exist.
        proxy = ProxyConfig(
            server="http://gateway.test:8000", username="user@corp", password="p@ss:w/rd"
        )

        assert proxy.as_url() == "http://user%40corp:p%40ss%3Aw%2Frd@gateway.test:8000"

    def test_an_https_proxy_keeps_its_scheme(self) -> None:
        proxy = ProxyConfig(server="https://gateway.test:443", username="u", password="p")

        assert proxy.as_url() == "https://u:p@gateway.test:443"


class TestProxyValidation:
    def test_a_server_without_a_scheme_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="scheme"):
            ProxyConfig(server="gateway.test:8000")

    def test_an_empty_server_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="server URL"):
            ProxyConfig(server="")


class TestProxyLogging:
    def test_describe_never_reveals_the_password(self) -> None:
        proxy = ProxyConfig(
            server="http://gateway.test:8000", username="user", password="topsecret"
        )

        described = proxy.describe()

        assert "topsecret" not in described
        assert "user" not in described
        assert described == "http://gateway.test:8000 (authenticated)"

    def test_describe_of_an_anonymous_proxy_is_the_endpoint(self) -> None:
        assert (
            ProxyConfig(server="http://gateway.test:8000").describe() == "http://gateway.test:8000"
        )


class TestBrowserProxyMapping:
    """`PlaywrightBrowser` translates the value object into Playwright's shape."""

    def test_no_proxy_means_no_launch_option(self, settings: Settings) -> None:
        browser = PlaywrightBrowser(settings)

        assert browser._launch_proxy() is None
        assert browser.health_snapshot()["proxy"] == "off"

    def test_an_anonymous_proxy_passes_only_the_server(self, settings: Settings) -> None:
        # Chromium reads an empty username as "authenticate", which fails the
        # handshake against a proxy that expects none -- so the keys must be absent.
        browser = PlaywrightBrowser(settings, proxy=ProxyConfig(server="http://gateway.test:8000"))

        assert browser._launch_proxy() == {"server": "http://gateway.test:8000"}
        assert browser.health_snapshot()["proxy"] == "on"

    def test_credentials_are_passed_as_separate_fields(self, settings: Settings) -> None:
        browser = PlaywrightBrowser(
            settings,
            proxy=ProxyConfig(server="http://gateway.test:8000", username="u", password="p"),
        )

        assert browser._launch_proxy() == {
            "server": "http://gateway.test:8000",
            "username": "u",
            "password": "p",
        }
