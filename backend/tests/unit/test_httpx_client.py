"""Tests for `HttpxClient`, the httpx-backed `HttpClientPort` (Step 4, Module 1).

Driven entirely through `httpx.MockTransport`, so they assert the adapter's real
behaviour -- timeout/User-Agent applied, redirects followed, statuses surfaced,
transport failures translated -- with no network and no local server.
"""

from __future__ import annotations

import asyncio
import gzip

import httpcore
import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import WebsiteUnreachableError
from app.domain.ports.http_client import HttpResponse
from app.infrastructure.http import HttpxClient
from app.infrastructure.http.httpx_client import _BlockedHostError, _GuardedBackend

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


class TestBodySizeCap:
    async def test_a_huge_body_is_cut_at_the_cap(self, settings: Settings) -> None:
        # A "website" that streams far more than the cap must not be held in full.
        produced: list[int] = []

        async def endless() -> object:
            for _ in range(1000):  # 1000 x 64 KiB = ~64 MiB if read to the end
                produced.append(1)
                yield b"a" * 65536

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=endless(),  # type: ignore[arg-type]
            )

        client = HttpxClient(
            user_agent=settings.enrichment.user_agent,
            request_timeout_ms=settings.enrichment.request_timeout_ms,
            transport=httpx.MockTransport(handler),
            max_body_bytes=200_000,
        )
        try:
            response = await client.get("https://example.test/big")
        finally:
            await client.aclose()

        assert response.status_code == 200
        assert len(response.text) == 200_000
        assert len(produced) < 10  # stopped reading early, not after ~64 MiB


class TestPrivateNetworkGuard:
    def _guarded(self, settings: Settings, handler: object) -> HttpxClient:
        return HttpxClient(
            user_agent=settings.enrichment.user_agent,
            request_timeout_ms=settings.enrichment.request_timeout_ms,
            transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
            block_private_networks=True,
        )

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5:5678/webhook/x",
            "http://n8n:5678/webhook/x",
            "http://localhost/",
            "http://[::1]/",
        ],
    )
    async def test_internal_targets_are_refused_without_a_request(
        self, settings: Settings, url: str
    ) -> None:
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            return httpx.Response(200, text="secret")

        client = self._guarded(settings, handler)
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.get(url)
        finally:
            await client.aclose()
        assert requested == []

    async def test_a_redirect_onto_an_internal_host_is_refused(self, settings: Settings) -> None:
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

        client = self._guarded(settings, handler)
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.get("http://93.184.215.14/")
        finally:
            await client.aclose()
        assert requested == ["http://93.184.215.14/"]  # the internal hop never went out

    async def test_a_public_redirect_is_followed(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/":
                return httpx.Response(301, headers={"location": "/home"})
            return httpx.Response(200, headers={"content-type": "text/html"}, text="home")

        client = self._guarded(settings, handler)
        try:
            response = await client.get("http://93.184.215.14/")
        finally:
            await client.aclose()
        assert response.status_code == 200
        assert response.url == "http://93.184.215.14/home"
        assert response.text == "home"


class TestDeepReviewRegressions:
    def _guarded(self, settings: Settings, handler: object) -> HttpxClient:
        return HttpxClient(
            user_agent=settings.enrichment.user_agent,
            request_timeout_ms=settings.enrichment.request_timeout_ms,
            transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
            block_private_networks=True,
        )

    async def test_an_unknown_charset_falls_back_to_utf8(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, headers={"content-type": "text/html; charset=utf8mb4"}, content=b"caf\xc3\xa9"
            )

        client = _client(settings, handler)
        try:
            response = await client.get("https://example.test/")
        finally:
            await client.aclose()
        assert response.text == "café"

    @pytest.mark.parametrize("location", ["http://[broken/", "http://shop.com:99999/"])
    async def test_a_malformed_redirect_is_unreachable_not_a_crash(
        self, settings: Settings, location: str
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": location})

        client = self._guarded(settings, handler)
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.get("http://93.184.215.14/")
        finally:
            await client.aclose()

    async def test_a_nat64_address_is_refused(self, settings: Settings) -> None:
        client = self._guarded(settings, lambda request: httpx.Response(200))
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.get("http://[64:ff9b::a9fe:a9fe]/")  # 169.254.169.254 via NAT64
        finally:
            await client.aclose()


class _RecordingBackend(httpcore.AsyncNetworkBackend):
    """Stands in for the real dialer: records each address, fails the listed ones."""

    def __init__(self, failing: set[str] | None = None) -> None:
        self.dialed: list[str] = []
        self._failing = failing or set()

    async def connect_tcp(self, host: str, port: int, **_kwargs: object) -> object:  # type: ignore[override]
        self.dialed.append(host)
        if host in self._failing:
            raise httpcore.ConnectError(f"{host} is down")
        return object()

    async def sleep(self, seconds: float) -> None:
        return None


def _fake_dns(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    async def fake_getaddrinfo(*_args: object, **_kwargs: object) -> list[object]:
        return [(0, 0, 0, "", (address, 0)) for address in addresses]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake_getaddrinfo)


class TestGuardedBackend:
    async def test_it_dials_the_vetted_address_not_the_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # DNS rebinding: the socket goes to the address that was checked.
        _fake_dns(monkeypatch, "93.184.215.14")
        inner = _RecordingBackend()
        await _GuardedBackend(inner).connect_tcp("shop.example", 443)
        assert inner.dialed == ["93.184.215.14"]

    async def test_a_name_resolving_to_an_internal_address_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _fake_dns(monkeypatch, "93.184.215.14", "10.0.0.5")  # one bad address is enough
        inner = _RecordingBackend()
        with pytest.raises(_BlockedHostError):
            await _GuardedBackend(inner).connect_tcp("rebind.example", 80)
        assert inner.dialed == []

    async def test_it_falls_back_to_the_next_address(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _fake_dns(monkeypatch, "2606:2800:220:1::1", "93.184.215.14")
        inner = _RecordingBackend(failing={"2606:2800:220:1::1"})
        await _GuardedBackend(inner).connect_tcp("shop.example", 443)
        assert inner.dialed == ["2606:2800:220:1::1", "93.184.215.14"]

    async def test_every_address_down_is_a_connect_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _fake_dns(monkeypatch, "93.184.215.14", "93.184.215.15")
        inner = _RecordingBackend(failing={"93.184.215.14", "93.184.215.15"})
        with pytest.raises(httpcore.ConnectError):
            await _GuardedBackend(inner).connect_tcp("shop.example", 443)

    async def test_direct_egress_installs_the_guard_and_a_proxy_does_not(self) -> None:
        direct = HttpxClient(user_agent="ua", request_timeout_ms=1000, block_private_networks=True)
        proxied = HttpxClient(
            user_agent="ua",
            request_timeout_ms=1000,
            block_private_networks=True,
            proxy_url="http://proxy.example:8000",
        )
        try:
            pool = direct._client._transport._pool  # type: ignore[attr-defined]
            assert isinstance(pool._network_backend, _GuardedBackend)
            for mount in proxied._client._mounts.values():  # type: ignore[attr-defined]
                backend = getattr(getattr(mount, "_pool", None), "_network_backend", None)
                assert not isinstance(backend, _GuardedBackend)
        finally:
            await direct.aclose()
            await proxied.aclose()

    async def test_the_url_keeps_its_hostname(self, settings: Settings) -> None:
        # TLS SNI, the certificate check, the Host header and connection pooling all
        # key on the hostname, so the request URL must not be rewritten to an IP.
        seen: list[tuple[str, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.host, request.headers.get("host")))
            return httpx.Response(200, headers={"content-type": "text/html"}, text="ok")

        client = HttpxClient(
            user_agent="ua",
            request_timeout_ms=1000,
            transport=httpx.MockTransport(handler),
            block_private_networks=True,
        )
        try:
            response = await client.get("https://shop.example/")
        finally:
            await client.aclose()
        assert seen == [("shop.example", "shop.example")]
        assert response.url == "https://shop.example/"


def _streamed(body: bytes, chunk: int = 16_384) -> object:
    """A body served as a stream, the way a real transport delivers it."""

    async def chunks() -> object:
        for start in range(0, len(body), chunk):
            yield body[start : start + chunk]

    return chunks()


class TestThirdReviewRegressions:
    @pytest.mark.parametrize("charset", ["base64", "rot13", "zlib", "idna", "hex"])
    async def test_a_non_text_charset_falls_back_to_utf8(
        self, settings: Settings, charset: str
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": f"text/html; charset={charset}"},
                content="caf\u00e9 \u0905".encode(),
            )

        client = _client(settings, handler)
        try:
            response = await client.get("https://example.test/")
        finally:
            await client.aclose()
        assert response.text == "caf\u00e9 \u0905"

    async def test_a_gzip_bomb_is_inflated_only_up_to_the_cap(self, settings: Settings) -> None:
        bomb = gzip.compress(b"a" * 50_000_000)  # ~50 KB on the wire, 50 MB inflated
        requested_encodings: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested_encodings.append(request.headers.get("accept-encoding"))
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                content=_streamed(bomb),  # type: ignore[arg-type]
            )

        client = HttpxClient(
            user_agent="ua",
            request_timeout_ms=1000,
            transport=httpx.MockTransport(handler),
            max_body_bytes=100_000,
        )
        try:
            response = await client.get("https://bomb.test/")
        finally:
            await client.aclose()
        assert requested_encodings == ["identity"]
        assert len(response.text) == 100_000

    async def test_a_gzipped_page_is_still_read(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                content=_streamed(gzip.compress(b"<a href='mailto:hi@shop.com'>mail</a>")),  # type: ignore[arg-type]
            )

        client = HttpxClient(
            user_agent="ua",
            request_timeout_ms=1000,
            transport=httpx.MockTransport(handler),
            max_body_bytes=100_000,
        )
        try:
            response = await client.get("https://shop.test/")
        finally:
            await client.aclose()
        assert "hi@shop.com" in response.text


class TestPostJson:
    async def test_it_posts_json_with_the_given_headers(self, settings: Settings) -> None:
        seen: list[tuple[str, bytes, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.content, request.headers.get("x-goog-api-key")))
            return httpx.Response(200, json={"places": []})

        client = _client(settings, handler)
        try:
            response = await client.post_json(
                "https://api.test/search", {"textQuery": "x"}, headers={"X-Goog-Api-Key": "k"}
            )
        finally:
            await client.aclose()
        assert seen == [("POST", b'{"textQuery":"x"}', "k")]
        assert response.status_code == 200
        assert response.text == '{"places":[]}'

    async def test_a_transport_failure_is_unreachable(self, settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client = _client(settings, handler)
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.post_json("https://api.test/search", {})
        finally:
            await client.aclose()
