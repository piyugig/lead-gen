"""Regression tests for the PR #1 review of `HttpxClient` (P1, P3, P7, P9, N4, N10, N12).

Driven through `httpx.MockTransport` (and, for the long-label case, the guarded
backend's own DNS step, which fails locally before any network I/O).
"""

from __future__ import annotations

import asyncio
import gzip
import ssl
import struct
import time
import zlib

import httpx
import pytest

from app.core.exceptions import WebsiteUnreachableError
from app.infrastructure.http import HttpxClient
from app.infrastructure.http.httpx_client import _decode, _known_encoding

pytestmark = pytest.mark.unit


def _streamed(body: bytes) -> object:
    """A body served as a stream, the way a real transport delivers it."""

    async def chunks() -> object:
        yield body

    return chunks()


def _client(handler: object, **kwargs: object) -> HttpxClient:
    options: dict[str, object] = {"max_body_bytes": 100_000}
    options.update(kwargs)
    return HttpxClient(
        user_agent="ua",
        request_timeout_ms=1000,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        **options,  # type: ignore[arg-type]
    )


async def _get(client: HttpxClient, url: str = "https://shop.test/") -> object:
    try:
        return await client.get(url)
    finally:
        await client.aclose()


class TestTlsErrorDuringTheBody:
    """P1: an `ssl.SSLError` raised mid-body is an OSError, not an httpx error."""

    async def test_it_is_unreachable_and_retryable_not_an_escape(self) -> None:
        async def body() -> object:
            yield b"<p>first part</p>"
            raise ssl.SSLError("decryption failed or bad record mac")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=body(),  # type: ignore[arg-type]
            )

        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler))
        assert caught.value.retryable is True

    async def test_post_json_translates_it_too(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise ssl.SSLError("unexpected eof")

        client = _client(handler)
        try:
            with pytest.raises(WebsiteUnreachableError):
                await client.post_json("https://api.test/", {"q": 1})
        finally:
            await client.aclose()


class TestCharsetAllowlist:
    """P3: only WHATWG encodings are honoured; anything else decodes as utf-8."""

    @pytest.mark.parametrize("charset", ["utf-7", "punycode", "idna", "raw_unicode_escape"])
    def test_a_non_web_charset_falls_back_to_utf8(self, charset: str) -> None:
        assert _known_encoding(charset) == "utf-8"

    @pytest.mark.parametrize(
        ("charset", "codec"),
        [("windows-1252", "cp1252"), ("Shift_JIS", "shift_jis"), ("ISO-8859-1", "iso8859-1")],
    )
    def test_a_web_charset_is_kept(self, charset: str, codec: str) -> None:
        assert _known_encoding(charset) == codec

    def test_a_large_punycode_body_decodes_fast(self) -> None:
        body = b"a-" * (256 * 1024)  # 512 KiB: ~40 s through the punycode codec
        started = time.perf_counter()
        _decode(body, "punycode")
        assert time.perf_counter() - started < 1.0

    def test_utf7_never_yields_lone_surrogates(self) -> None:
        text = _decode(b"Disallow: /+2ADYAA-", "utf-7")
        assert not any(0xD800 <= ord(char) <= 0xDFFF for char in text)


class TestEnvironmentProxiesAreOptIn:
    """P7: behind an env proxy the DNS vetting is skipped, so it is off by default."""

    async def test_env_proxies_are_ignored_by_default_with_the_guard_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
            monkeypatch.delenv(name.lower(), raising=False)
        monkeypatch.setenv("HTTPS_PROXY", "http://egress.example:3128")
        monkeypatch.setenv("HTTP_PROXY", "http://egress.example:3128")

        client = HttpxClient(user_agent="ua", request_timeout_ms=1000, block_private_networks=True)
        try:
            # Every request goes through the guarded direct transport, which
            # resolves and vets the name before it dials.
            assert client._client._mounts == {}
        finally:
            await client.aclose()

    def test_the_setting_defaults_to_off(self) -> None:
        from app.core.config import EnrichmentSection

        assert EnrichmentSection.model_fields["allow_environment_proxies"].default is False


class TestPermanentFailuresAreNotRetried:
    """P9: failures that repeat on every attempt are marked non-retryable."""

    async def test_a_redirect_loop(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "/again"})

        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler, block_private_networks=True), "http://93.184.215.14/")
        assert caught.value.retryable is False

    async def test_a_redirect_loop_with_the_guard_off(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "/again"})

        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler))
        assert caught.value.retryable is False

    async def test_a_malformed_location(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "http://[your-domain]/x"})

        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler, block_private_networks=True), "http://93.184.215.14/")
        assert caught.value.retryable is False

    async def test_a_corrupt_gzip_body(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                content=_streamed(b"\x1f\x8b\x08\x00garbage-not-deflate" * 10),  # type: ignore[arg-type]
            )

        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler))
        assert caught.value.retryable is False

    async def test_a_dns_label_over_63_characters(self) -> None:
        client = HttpxClient(user_agent="ua", request_timeout_ms=1000, block_private_networks=True)
        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(client, f"http://{'a' * 64}.example/")
        assert caught.value.retryable is False

    async def test_a_connection_failure_stays_retryable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler))
        assert caught.value.retryable is True


def _timed(handler: object, **kwargs: object) -> HttpxClient:
    # A 0.2 s whole-request budget per hop (100 ms x factor 2).
    return HttpxClient(
        user_agent="ua",
        request_timeout_ms=100,
        total_timeout_factor=2.0,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        max_body_bytes=100_000,
        **kwargs,  # type: ignore[arg-type]
    )


class TestPerHopDeadline:
    """N4: the deadline restarts per redirect hop, and a cut-off page keeps its start."""

    async def test_a_slow_redirect_does_not_starve_the_final_hop(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.12)  # each hop fits its 0.2 s; both together do not
            if request.url.path == "/":
                return httpx.Response(301, headers={"location": "/home"})
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=_streamed(b"home"),  # type: ignore[arg-type]
            )

        response = await _get(_timed(handler, block_private_networks=True), "http://93.184.215.14/")
        assert response.text == "home"  # type: ignore[attr-defined]

    async def test_an_endless_slow_redirect_chain_is_still_bounded(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.15)
            return httpx.Response(302, headers={"location": "/next"})

        started = time.perf_counter()
        with pytest.raises(WebsiteUnreachableError):
            await _get(_timed(handler, block_private_networks=True), "http://93.184.215.14/")
        assert time.perf_counter() - started < 1.0  # 3 hop budgets, not 21

    async def test_a_trickling_html_page_returns_what_was_read(self) -> None:
        async def body() -> object:
            yield b"<p>info@shop.test</p>"
            await asyncio.sleep(10)
            yield b"<p>never</p>"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=body(),  # type: ignore[arg-type]
            )

        response = await _get(_timed(handler))
        assert response.text == "<p>info@shop.test</p>"  # type: ignore[attr-defined]

    async def test_a_trickling_json_body_still_fails(self) -> None:
        async def body() -> object:
            yield b'{"partial": '
            await asyncio.sleep(10)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=body(),  # type: ignore[arg-type]
            )

        with pytest.raises(WebsiteUnreachableError):
            await _get(_timed(handler))


class TestAcceptEncoding:
    """N10: ask for the codings that are inflated under the cap, not `identity`."""

    async def test_it_asks_for_gzip_and_deflate(self) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("accept-encoding"))
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=_streamed(b"ok"),  # type: ignore[arg-type]
            )

        await _get(_client(handler))
        assert seen == ["gzip, deflate"]


def _gzip_with_padding(payload: bytes, empty_blocks: int) -> bytes:
    """A gzip stream whose deflate data starts with many empty stored blocks.

    It is large compressed but tiny inflated, so an outer coding around it
    inflates to far more than the remaining cap before any page byte appears.
    """
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    deflated = compressor.compress(payload) + compressor.flush()
    header = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"
    trailer = struct.pack("<II", zlib.crc32(payload), len(payload) & 0xFFFFFFFF)
    return header + b"\x00\x00\x00\xff\xff" * empty_blocks + deflated + trailer


class TestStackedEncodings:
    """N12: an outer layer cut short by the limit keeps and re-feeds its tail."""

    async def test_a_gzip_inside_gzip_page_is_read_in_full(self) -> None:
        # ~200 KB: more than the whole cap, but within the round-2 inflate budget
        # shared by all layers (cap + cap + raw slack = 264 KB).
        inner = _gzip_with_padding(b"<p>hi@shop.com</p>", empty_blocks=40_000)
        assert len(inner) > 100_000  # more than the whole cap
        outer = gzip.compress(inner)  # a few hundred bytes: one raw chunk

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip, gzip"},
                content=_streamed(outer),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler))
        assert response.text == "<p>hi@shop.com</p>"  # type: ignore[attr-defined]

    async def test_a_stacked_bomb_is_still_capped(self) -> None:
        outer = gzip.compress(gzip.compress(b"a" * 20_000_000))

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip, gzip"},
                content=_streamed(outer),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler))
        assert len(response.text) == 100_000  # type: ignore[attr-defined]
