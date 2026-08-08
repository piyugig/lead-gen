"""Tests for `HttpxClient`, the httpx-backed `HttpClientPort` (Step 4, Module 1).

Driven entirely through `httpx.MockTransport`, so they assert the adapter's real
behaviour -- timeout/User-Agent applied, redirects followed, statuses surfaced,
transport failures translated -- with no network and no local server.
"""

from __future__ import annotations

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import WebsiteUnreachableError
from app.domain.ports.http_client import HttpResponse
from app.infrastructure.http import HttpxClient

pytestmark = pytest.mark.unit


def _client(settings: Settings, handler: object) -> HttpxClient:
    return HttpxClient(
        user_agent=settings.enrichment.user_agent,
        request_timeout_ms=settings.enrichment.request_timeout_ms,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )


class TestSuccessfulFetch:
    async def test_it_returns_status_final_url_and_decoded_html(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, headers={"content-type": "text/html; charset=utf-8"}, text="<html>hi</html>"
            )

        client = _client(settings, handler)
        try:
            response = await client.get("https://example.test/")
        finally:
            await client.aclose()

        assert isinstance(response, HttpResponse)
        assert response.status_code == 200
        assert response.url == "https://example.test/"
        assert response.content_type == "text/html"
        assert response.ok is True
        assert response.is_html is True
        assert "hi" in response.text

    async def test_it_sends_the_configured_user_agent(self, settings: Settings) -> None:
        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["user_agent"] = request.headers.get("user-agent")
            return httpx.Response(200, headers={"content-type": "text/html"}, text="ok")

        client = _client(settings, handler)
        try:
            await client.get("https://example.test/")
        finally:
            await client.aclose()

        assert seen["user_agent"] == settings.enrichment.user_agent

    async def test_it_follows_redirects_to_the_final_url(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/":
                return httpx.Response(301, headers={"location": "https://example.test/final"})
            return httpx.Response(200, headers={"content-type": "text/html"}, text="done")

        client = _client(settings, handler)
        try:
            response = await client.get("https://example.test/")
        finally:
            await client.aclose()

        assert response.url == "https://example.test/final"
        assert response.status_code == 200
        assert "done" in response.text


class TestNonSuccessResponses:
    async def test_a_4xx_is_returned_not_raised(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, headers={"content-type": "text/html"}, text="nope")

        client = _client(settings, handler)
        try:
            response = await client.get("https://example.test/missing")
        finally:
            await client.aclose()

        assert response.status_code == 404
        assert response.ok is False
        assert response.is_html is False

    async def test_a_json_body_is_decoded(self, settings: Settings) -> None:
        # The OpenStreetMap provider (M3) fetches JSON (Nominatim/Overpass) through
        # this same port, so an application/json body must be decoded to text.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, headers={"content-type": "application/json"}, text='{"ok": true}'
            )

        client = _client(settings, handler)
        try:
            response = await client.get("https://api.test/data")
        finally:
            await client.aclose()

        assert response.content_type == "application/json"
        assert response.is_html is False
        assert response.text == '{"ok": true}'

    async def test_a_binary_body_is_not_decoded(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, headers={"content-type": "application/pdf"}, content=b"%PDF-"
            )

        client = _client(settings, handler)
        try:
            response = await client.get("https://example.test/brochure.pdf")
        finally:
            await client.aclose()

        assert response.content_type == "application/pdf"
        assert response.is_html is False
        assert response.text == ""


class TestProxySupport:
    """The proxy reaches httpx itself (Milestone 6, P4.2).

    Asserted through the client's mount table -- one mount means every request is
    routed through the proxy transport -- rather than by dialling a real proxy.
    """

    async def test_no_proxy_url_leaves_the_client_direct(self, settings: Settings) -> None:
        client = HttpxClient(
            user_agent=settings.enrichment.user_agent,
            request_timeout_ms=settings.enrichment.request_timeout_ms,
        )
        try:
            assert client._client._mounts == {}
        finally:
            await client.aclose()

    async def test_a_proxy_url_is_mounted_for_every_request(self, settings: Settings) -> None:
        client = HttpxClient(
            user_agent=settings.enrichment.user_agent,
            request_timeout_ms=settings.enrichment.request_timeout_ms,
            proxy_url="http://tenant:secret@gateway.test:8000",
        )
        try:
            assert len(client._client._mounts) == 1
        finally:
            await client.aclose()

    async def test_a_test_transport_wins_over_the_proxy(self, settings: Settings) -> None:
        # Otherwise httpx mounts the proxy in front of the mock, and a test
        # request leaves the process to resolve a proxy that does not exist.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "text/html"}, text="mocked")

        client = HttpxClient(
            user_agent=settings.enrichment.user_agent,
            request_timeout_ms=settings.enrichment.request_timeout_ms,
            proxy_url="http://tenant:secret@gateway.test:8000",
            transport=httpx.MockTransport(handler),
        )
        try:
            response = await client.get("https://example.test/")
        finally:
            await client.aclose()

        assert response.text == "mocked"
        assert client._client._mounts == {}


class TestTransportFailures:
    async def test_a_connection_error_becomes_website_unreachable(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom", request=request)

        client = _client(settings, handler)
        try:
            with pytest.raises(WebsiteUnreachableError) as excinfo:
                await client.get("https://down.test/")
        finally:
            await client.aclose()

        assert excinfo.value.details["url"] == "https://down.test/"
        assert excinfo.value.retryable is True

    async def test_a_timeout_becomes_website_unreachable(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        client = _client(settings, handler)
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.get("https://slow.test/")
        finally:
            await client.aclose()
