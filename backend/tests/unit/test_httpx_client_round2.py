"""Regression tests for the PR #1 round-2 review of `HttpxClient` (#1, #3, #4).

#1: stacked content codings are capped at two, and every layer's inflated output
    is charged to one per-response budget, so a small stacked bomb fails fast.
#3: a deadline that hits after only the gzip header arrived is a timeout, not an
    empty page.
#4: Windows-31J/MS932/cp932, Big5-HKSCS, cp949 and cp950 pages decode correctly.
"""

from __future__ import annotations

import asyncio
import gzip
import time
import zlib

import httpx
import pytest

from app.core.exceptions import WebsiteUnreachableError
from app.infrastructure.http import HttpxClient
from app.infrastructure.http.httpx_client import _InflaterChain, _known_encoding
from app.modules.scraping.enrichment.email_extractor import extract_emails

pytestmark = pytest.mark.unit

_CAP = 100_000
_PAGE = b"<html><body><p>Contact: info@acme.test</p></body></html>"
# With a 1 s per-phase timeout, a 0.2 factor puts the hop deadline at 0.2 s:
# well before httpx's own read timeout, so the deadline is what fires.


def _client(handler: object, **kwargs: object) -> HttpxClient:
    options: dict[str, object] = {"max_body_bytes": _CAP}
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


def _serving(body: bytes, headers: dict[str, str]) -> object:
    """A handler that streams `body` in 64 KB chunks, as a real transport would."""

    async def chunks() -> object:
        for start in range(0, len(body), 65_536):
            yield body[start : start + 65_536]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=headers, content=chunks())  # type: ignore[arg-type]

    return handler


def _padding_bomb(padding_bytes: int) -> bytes:
    """``gzip(gzip-header + empty stored blocks)``: inflates once to `padding_bytes`
    of a never-ending inner stream that itself inflates to nothing."""
    inner_head = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"
    piece = b"\x00\x00\x00\xff\xff" * 200_000  # 1 MB of empty stored blocks
    outer = zlib.compressobj(9, zlib.DEFLATED, 31)
    parts = [outer.compress(inner_head)]
    parts.extend(outer.compress(piece) for _ in range(padding_bytes // len(piece)))
    parts.append(outer.flush())
    return b"".join(parts)


class TestStackedCodings:
    """#1: at most two codings, and one inflate budget across all layers."""

    async def test_three_layers_are_refused_as_unreadable(self) -> None:
        body = gzip.compress(gzip.compress(gzip.compress(_PAGE)))
        handler = _serving(
            body, {"content-type": "text/html", "content-encoding": "gzip, gzip, gzip"}
        )
        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler))
        assert caught.value.retryable is False

    async def test_a_legitimate_two_layer_page_still_reads(self) -> None:
        body = gzip.compress(gzip.compress(_PAGE))
        handler = _serving(body, {"content-type": "text/html", "content-encoding": "gzip, gzip"})
        response = await _get(_client(handler))
        assert response.text == _PAGE.decode()  # type: ignore[attr-defined]

    async def test_a_two_layer_page_past_the_cap_is_truncated_not_refused(self) -> None:
        page = b"<html><body>" + b"<p>info@acme.test lorem ipsum</p>" * 20_000
        body = gzip.compress(gzip.compress(page))
        handler = _serving(body, {"content-type": "text/html", "content-encoding": "gzip, gzip"})
        response = await _get(_client(handler))
        assert response.text == page[:_CAP].decode()  # type: ignore[attr-defined]

    async def test_a_single_layer_bomb_is_still_cut_at_the_cap(self) -> None:
        body = gzip.compress(b"a" * 50_000_000)
        handler = _serving(body, {"content-type": "text/html", "content-encoding": "gzip"})
        response = await _get(_client(handler))
        assert len(response.text) == _CAP  # type: ignore[attr-defined]

    async def test_a_small_stacked_bomb_fails_fast(self) -> None:
        body = _padding_bomb(200_000_000)  # ~200 KB served, 200 MB middle stream
        handler = _serving(body, {"content-type": "text/html", "content-encoding": "gzip, gzip"})
        started = time.perf_counter()
        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(_client(handler))
        assert time.perf_counter() - started < 1.0
        assert isinstance(caught.value.__cause__, httpx.DecodingError)
        assert caught.value.retryable is False

    def test_the_chain_charges_intermediate_layers_to_the_budget(self) -> None:
        chain = _InflaterChain(["gzip", "gzip"], budget=1000)
        with pytest.raises(httpx.DecodingError):
            chain.feed(_padding_bomb(1_000_000), 10_000)


class TestDeadlineAfterOnlyTheGzipHeader:
    """#3: an empty inflated chunk is not a page read in part."""

    async def test_it_is_a_retryable_timeout_not_an_empty_page(self) -> None:
        async def body() -> object:
            yield gzip.compress(_PAGE)[:10]  # the gzip header, nothing inflatable
            await asyncio.sleep(60)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                content=body(),  # type: ignore[arg-type]
            )

        client = _client(handler, total_timeout_factor=0.2)
        with pytest.raises(WebsiteUnreachableError) as caught:
            await _get(client)
        assert caught.value.retryable is True

    async def test_a_page_read_in_part_is_still_kept(self) -> None:
        async def body() -> object:
            compressor = zlib.compressobj(6, zlib.DEFLATED, 31)
            yield compressor.compress(_PAGE) + compressor.flush(zlib.Z_SYNC_FLUSH)
            await asyncio.sleep(60)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                content=body(),  # type: ignore[arg-type]
            )

        client = _client(handler, total_timeout_factor=0.2)
        response = await _get(client)
        assert response.text == _PAGE.decode()  # type: ignore[attr-defined]


class TestEastAsianWindowsCharsets:
    """#4: the Windows supersets of Shift_JIS, Big5 and EUC-KR are honoured."""

    @pytest.mark.parametrize(
        ("label", "codec"),
        [
            ("Windows-31J", "cp932"),
            ("MS932", "cp932"),
            ("cp932", "cp932"),
            ("Shift_JIS", "cp932"),  # the WHATWG decoder for the label (round 3, R3)
            ("Big5-HKSCS", "big5hkscs"),
            ("cp949", "cp949"),
            ("cp950", "cp950"),
        ],
    )
    def test_the_label_maps_to_its_codec(self, label: str, codec: str) -> None:
        assert _known_encoding(label) == codec

    @pytest.mark.parametrize(
        ("charset", "codec", "html"),
        [
            ("Windows-31J", "cp932", "<p>\u30e1\u30fc\u30eb\uff1ainfo@shop.co.jp</p>"),
            ("MS932", "cp932", "<p>\u304a\u554f\u3044\u5408\u308f\u305b\u3000info@shop.co.jp</p>"),
            ("Shift_JIS", "shift_jis", "<p>\u30e1\u30fc\u30eb\uff1ainfo@shop.co.jp</p>"),
            ("Big5-HKSCS", "big5hkscs", "<p>\u96fb\u90f5\uff1ainfo@shop.com.hk</p>"),
            ("cp949", "cp949", "<p>\uc774\uba54\uc77c\uff1ainfo@shop.co.kr</p>"),
            ("cp950", "cp950", "<p>\u96fb\u90f5\uff1ainfo@shop.com.tw</p>"),
        ],
    )
    async def test_a_page_decodes_and_its_email_is_intact(
        self, charset: str, codec: str, html: str
    ) -> None:
        page = f"<html><body>{html}</body></html>"
        handler = _serving(page.encode(codec), {"content-type": f"text/html; charset={charset}"})
        response = await _get(_client(handler))
        assert response.text == page  # type: ignore[attr-defined]
        domain = html.rsplit("@", 1)[1].split("<", 1)[0]
        assert extract_emails(response.text) == [f"info@{domain}"]  # type: ignore[attr-defined]

    @pytest.mark.parametrize("charset", ["utf-7", "punycode", "idna", "rot13", "base64"])
    def test_dangerous_codecs_still_fall_back(self, charset: str) -> None:
        assert _known_encoding(charset) == "utf-8"
