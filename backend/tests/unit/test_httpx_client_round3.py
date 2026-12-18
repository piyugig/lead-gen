"""Regression tests for the PR #1 round-3 review of `HttpxClient` (R3, R4, R9).

R3: the standard Shift_JIS, EUC-KR, Big5 and GB2312/GBK labels decode with the
    superset codecs a browser uses, so a superset-only character just before an
    email no longer corrupts the email.
R4: redirects are always followed by hand, so with the private-network guard off
    a 3xx body is never read (no codings limit or inflate budget to skip), and
    each hop still gets its own deadline.
R9: a stacked body whose inner stream is complete is a whole page, even when
    the outer layer carries trailing data after it.
"""

from __future__ import annotations

import asyncio
import gzip

import httpx
import pytest

from app.infrastructure.http import HttpxClient
from app.infrastructure.http.httpx_client import _InflaterChain, _known_encoding
from app.modules.scraping.enrichment.email_extractor import extract_emails

pytestmark = pytest.mark.unit

_CAP = 100_000
_PAGE = b"<html><body><p>Contact: info@acme.test</p></body></html>"


def _client(handler: object, **kwargs: object) -> HttpxClient:
    options: dict[str, object] = {"max_body_bytes": _CAP}
    options.update(kwargs)
    return HttpxClient(
        user_agent="ua",
        request_timeout_ms=1000,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        **options,  # type: ignore[arg-type]
    )


def _streamed(body: bytes) -> object:
    """`body` as a stream, as a real transport serves it (bytes would be pre-read)."""

    async def chunks() -> object:
        for start in range(0, len(body), 65_536):
            yield body[start : start + 65_536]

    return chunks()


async def _get(client: HttpxClient, url: str = "https://shop.test/") -> object:
    try:
        return await client.get(url)
    finally:
        await client.aclose()


class TestStandardLabelsUseTheBrowserSuperset:
    """R3: a page labelled with the standard name is decoded as a browser would."""

    @pytest.mark.parametrize(
        ("label", "codec"),
        [
            ("Shift_JIS", "cp932"),
            ("sjis", "cp932"),
            ("EUC-KR", "cp949"),
            ("Big5", "big5hkscs"),
            ("GB2312", "gb18030"),
            ("GBK", "gb18030"),
        ],
    )
    def test_the_standard_label_maps_to_the_superset(self, label: str, codec: str) -> None:
        assert _known_encoding(label) == codec

    @pytest.mark.parametrize(
        ("charset", "codec", "prefix"),
        [
            ("Shift_JIS", "cp932", "②"),  # circled digit two, NEC row 13 (87 41)
            ("EUC-KR", "cp949", "갂"),  # a UHC-only hangul syllable (81 41)
            ("Big5", "big5hkscs", "个"),  # an HKSCS character (9f c4)
            ("GB2312", "gb18030", "丄"),  # a GBK-only hanzi (81 41)
            ("GBK", "gb18030", "®"),  # the registered sign, four bytes in GB18030
        ],
    )
    async def test_a_superset_character_before_an_email_leaves_it_intact(
        self, charset: str, codec: str, prefix: str
    ) -> None:
        page = f"<html><body><p>{prefix}info@shop.test</p></body></html>"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": f"text/html; charset={charset}"},
                content=_streamed(page.encode(codec)),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler))
        assert response.text == page  # type: ignore[attr-defined]
        assert extract_emails(response.text) == ["info@shop.test"]  # type: ignore[attr-defined]


class TestRedirectsAreFollowedByHandWithTheGuardOff:
    """R4: a 3xx body is never read, so it cannot dodge the inflate limits."""

    async def test_a_3xx_bomb_body_is_never_read(self) -> None:
        bomb = gzip.compress(gzip.compress(gzip.compress(b"\0" * 20_000_000)))
        pulled = {"bytes": 0}

        async def redirect_body() -> object:
            for start in range(0, len(bomb), 1024):
                pulled["bytes"] += 1024
                yield bomb[start : start + 1024]

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/":
                return httpx.Response(
                    302,
                    headers={"location": "/home", "content-encoding": "gzip, gzip, gzip"},
                    content=redirect_body(),  # type: ignore[arg-type]
                )
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=_streamed(_PAGE),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler))
        assert response.text == _PAGE.decode()  # type: ignore[attr-defined]
        assert response.url == "https://shop.test/home"  # type: ignore[attr-defined]
        assert pulled["bytes"] == 0

    async def test_a_corrupt_3xx_body_does_not_fail_the_fetch(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/":
                return httpx.Response(
                    301,
                    headers={"location": "/home", "content-encoding": "gzip"},
                    content=_streamed(b"not gzip at all"),  # type: ignore[arg-type]
                )
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=_streamed(_PAGE),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler))
        assert response.text == _PAGE.decode()  # type: ignore[attr-defined]

    async def test_each_hop_gets_its_own_deadline(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.12)  # each hop fits its 0.2 s; both together do not
            if request.url.path == "/":
                return httpx.Response(301, headers={"location": "/home"})
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=_streamed(b"home"),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler, total_timeout_factor=0.2))
        assert response.text == "home"  # type: ignore[attr-defined]
        assert response.url == "https://shop.test/home"  # type: ignore[attr-defined]


class TestInnerStreamEndIsTheEndOfThePage:
    """R9: trailing data in the outer layer after a complete inner page is ignored."""

    _BODY = gzip.compress(gzip.compress(_PAGE) + b"x" * 2_000_000)

    def test_the_chain_is_at_eof_once_the_inner_stream_ends(self) -> None:
        chain = _InflaterChain(["gzip", "gzip"], budget=1_000_000)
        assert chain.feed(self._BODY, _CAP) == _PAGE
        assert chain.eof

    async def test_the_page_is_read_not_refused(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip, gzip"},
                content=_streamed(self._BODY),  # type: ignore[arg-type]
            )

        response = await _get(_client(handler))
        assert response.text == _PAGE.decode()  # type: ignore[attr-defined]
