"""The httpx-backed `HttpClientPort` -- the concrete website fetcher.

It owns one `httpx.AsyncClient` for the process (a pooled connection), applies the
enrichment timeout and a coherent User-Agent to every request, follows redirects,
and translates httpx's transport failures into the application's
`WebsiteUnreachableError`. Nothing above this layer imports httpx.

A binary body is fetched but not decoded: enrichment only reads HTML, so decoding
a PDF or an image into `text` would be wasted work (and could raise on undecodable
bytes). The `content_type` still surfaces so the caller can tell what it got.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import ipaddress
import re
import socket
import zlib
from collections import deque
from collections.abc import Iterable, Sequence
from urllib.parse import urljoin

import httpcore
import httpx
from httpx._utils import get_environment_proxies

from app.core.exceptions import WebsiteUnreachableError
from app.core.logging_config import get_logger
from app.domain.ports.http_client import HttpClientPort, HttpResponse

logger = get_logger(__name__)

# Milliseconds per second, for turning the config timeout into httpx's seconds.
_MS_PER_S = 1000.0

# httpx's timeout bounds each connect/read *phase*, not the whole request, so a
# server trickling bytes can hold a connection open indefinitely. The whole
# request (connect + headers + body) is also capped at this multiple of it.
_TOTAL_TIMEOUT_FACTOR = 2.0

# Redirect hops followed by hand. Always by hand, never by httpx: with the guard
# on each hop is re-checked (a public URL cannot bounce the fetch onto an
# internal host), and either way a 3xx body is never read -- httpx would read and
# inflate it in full, outside the codings limit and the inflate budget.
# httpx's own default, so a site does not become unreachable by turning the guard on.
_MAX_REDIRECTS = 20
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Content codings inflated under the size cap, and ones that cannot be. Any other
# token (``identity``, or junk such as ``none``/``utf-8``/``binary`` that real
# servers send) means the body is not compressed, and it is read as-is.
_INFLATABLE_CODINGS = frozenset({"gzip", "x-gzip", "deflate"})
_UNREADABLE_CODINGS = frozenset({"br", "zstd", "compress", "x-compress"})
# Compressed input read past the output cap before giving up: a compressed body
# needs no more raw bytes than the text it inflates to, give or take framing.
_RAW_SLACK_BYTES = 64 * 1024
# Stacked codings undone at most: one is normal, two (``gzip, gzip`` from a
# proxy that compresses again) is seen in the wild, three or more is only ever a
# bomb -- each extra layer multiplies how much inflating a small body costs.
_MAX_CODINGS = 2

# Charsets a response may be decoded with: the WHATWG Encoding Standard's set
# (what a browser would honour), as Python codec names. Anything else -- utf-7,
# punycode, idna, the codec-only ``rot13``/``base64`` -- is decoded as utf-8:
# punycode is quadratic (tens of seconds for half a megabyte), and utf-7 decodes
# to lone surrogates that crash the stdlib's robots.txt parser downstream.
_WHATWG_CHARSETS = frozenset(
    codecs.lookup(label).name
    for label in (
        "utf-8", "utf-16-le", "utf-16-be", "utf-16", "ascii", "latin-1",
        "ibm866", "iso-8859-2", "iso-8859-3", "iso-8859-4", "iso-8859-5", "iso-8859-6",
        "iso-8859-7", "iso-8859-8", "iso-8859-9", "iso-8859-10", "iso-8859-13",
        "iso-8859-14", "iso-8859-15", "iso-8859-16", "koi8-r", "koi8-u", "mac-roman",
        "mac-cyrillic", "cp874", "cp1250", "cp1251", "cp1252", "cp1253", "cp1254",
        "cp1255", "cp1256", "cp1257", "cp1258", "gbk", "gb2312", "gb18030", "big5",
        "euc-jp", "iso-2022-jp", "shift_jis", "euc-kr",
        # Supersets the WHATWG decoders actually use for the labels above (a
        # browser decodes "Shift_JIS" as Windows-31J, "Big5" as Big5-HKSCS,
        # "EUC-KR" as windows-949), named directly by many Japanese, Hong Kong,
        # Korean and Taiwanese sites: ``windows-31j``/``ms932``/``cp932``,
        # ``big5-hkscs``, ``cp949``/``uhc`` and ``cp950``/``ms950``.
        "cp932", "big5hkscs", "cp949", "cp950",
    )
)  # fmt: skip

# What a browser actually decodes the standard labels with (WHATWG Encoding
# Standard): the strict codecs reject the Windows/HKSCS/GBK extensions, and a
# rejected two-byte character swallows the ASCII byte after it -- turning
# ``info@`` just after one into ``Ainfo@``, ``nfo@`` or ``finfo@``.
_WHATWG_DECODERS = {
    "shift_jis": "cp932",
    "euc_kr": "cp949",
    "big5": "big5hkscs",
    "gb2312": "gb18030",
    "gbk": "gb18030",
}

# The whole-request deadline (`_TOTAL_TIMEOUT_FACTOR`) restarts on every redirect
# hop, so a slow http->https->www chain cannot starve the page itself; a chain
# of any length is still held to this many hop budgets in all.
_DEADLINE_HOPS = 3

# Failures that repeat on every attempt, so they are not retried: a redirect
# loop, a corrupt compressed body, a scheme httpx cannot fetch, a malformed URL or
# redirect target (ValueError covers UnicodeError from IDNA, such as a DNS label
# over 63 characters).
_PERMANENT_FAILURES: tuple[type[Exception], ...] = (
    httpx.TooManyRedirects,
    httpx.DecodingError,
    httpx.UnsupportedProtocol,
    httpx.InvalidURL,
    ValueError,
)

# Every failure that means "the site could not be read": the permanent ones
# above, plus DNS, connection, timeout and TLS errors (an `ssl.SSLError` raised
# while the body streams is a bare OSError, not an httpx error).
_FETCH_FAILURES: tuple[type[Exception], ...] = (
    *_PERMANENT_FAILURES,
    httpx.RequestError,
    TimeoutError,
    OSError,
)

# httpx builds the next request from any Location header, even when it is not
# following redirects, and reports an unparsable one as a RemoteProtocolError --
# which otherwise means a transient protocol failure. Told apart by its message.
_BAD_LOCATION_PREFIX = "Invalid URL in location header"

# Happy Eyeballs (RFC 8305): the next address is dialled this long after the
# previous one if it has not connected yet, so one dead address family (a
# broken IPv6 route) costs a quarter of a second, not a whole connect timeout.
_CONNECTION_ATTEMPT_DELAY_S = 0.25


class HttpxClient(HttpClientPort):
    """Fetches URL content with a shared, pooled httpx client.

    The identity (`user_agent`) and `request_timeout_ms` are passed in rather than
    read from a fixed config section, so the container can build one client for
    enrichment and a separate one for the OpenStreetMap provider -- which needs its
    own descriptive User-Agent (Nominatim's policy) and a longer timeout.

    `proxy_url` routes this client's requests through an outbound proxy
    (Milestone 6, P4.2) -- a whole URL with any credentials already embedded,
    because that is the single form httpx accepts. It is passed in rather than
    read from config for the same reason as the identity: the container decides
    per client whether that traffic should be proxied at all.

    The `transport` argument exists so tests can drive the adapter with
    `httpx.MockTransport` and assert its behaviour with no network at all. A
    supplied transport wins over `proxy_url`: httpx would otherwise mount the
    proxy ahead of the transport, so a mocked request would leave the process and
    try to resolve the proxy for real. A mock transport never dials out, so there
    is nothing to proxy in the first place.
    """

    def __init__(
        self,
        *,
        user_agent: str,
        request_timeout_ms: int,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_body_bytes: int | None = None,
        block_private_networks: bool = False,
        total_timeout_factor: float | None = None,
        allow_environment_proxies: bool = False,
    ) -> None:
        # The most body bytes read per response; the rest is never downloaded, so
        # a "website" that is really a 300 MB video cannot exhaust memory. None
        # means unbounded (the OSM client, whose JSON payloads are legitimately big).
        self._max_body_bytes = max_body_bytes
        # On for the enrichment client: a scraped "website" is untrusted input and
        # must never make this server fetch localhost, the cluster network or a
        # cloud metadata endpoint (SSRF). Off for the fixed, public OSM endpoints.
        self._block_private = block_private_networks
        # A whole-request cap as a multiple of the per-phase timeout, or None for
        # none: the enrichment client sets it (untrusted sites can trickle bytes),
        # the OSM client does not (a slow multi-MB Overpass answer is legitimate).
        self._total_timeout_s = (
            request_timeout_ms / _MS_PER_S * total_timeout_factor
            if total_timeout_factor is not None
            else None
        )
        headers = {"User-Agent": user_agent}
        if max_body_bytes is not None:
            # Only the codings `_read_body` can inflate under the size cap (a
            # compressed "bomb" never grows past it), so httpx's default -- which
            # adds br/zstd when installed -- is narrowed; compression still saves
            # most of a page's bandwidth.
            headers["Accept-Encoding"] = "gzip, deflate"
        mounts: dict[str, httpx.AsyncBaseTransport | None] | None = None
        if transport is None and block_private_networks and proxy_url is None:
            # Direct egress: vet and pin addresses inside the connection layer, so
            # the URL keeps its hostname (correct TLS SNI, certificate check, Host
            # header and per-host connection pooling) while the socket only ever
            # opens to an address that was checked. Behind a proxy the proxy does
            # the resolving, from its own network, and only the URL is vetted.
            transport = _guarded_transport()
            # A custom transport makes httpx ignore HTTP(S)_PROXY/ALL_PROXY. That
            # is the safe default: behind a proxy only the URL's shape is vetted,
            # so a public name resolving to an internal address
            # (``169.254.169.254.nip.io``) would reach it through the proxy. A host
            # that can only get out through one opts in, and accepts that.
            if allow_environment_proxies:
                mounts = _environment_proxy_mounts()
        self._client = httpx.AsyncClient(
            # Redirects are followed by hand (`_fetch`), guard on or off: every
            # hop is vetted and gets its own deadline, and a 3xx body is never read.
            follow_redirects=False,
            timeout=httpx.Timeout(request_timeout_ms / _MS_PER_S),
            headers=headers,
            # See the class docstring: a supplied transport replaces the network,
            # and httpx would mount the proxy in front of it.
            proxy=proxy_url if transport is None else None,
            transport=transport,
            mounts=mounts,
        )
        # The URL itself is never logged: it carries the proxy password.
        logger.debug(
            "HTTP client created.",
            extra={
                "user_agent": user_agent,
                "proxied": proxy_url is not None,
                "environment_proxies": bool(mounts),
            },
        )

    async def get(self, url: str) -> HttpResponse:
        try:
            final_url, status_code, media_type, body, charset = await self._fetch(url)
        except _BlockedHostError as exc:
            refused = WebsiteUnreachableError(
                f"Refusing to fetch {url}: {exc}", details={"url": url}, cause=exc
            )
            # A blocked host can never become allowed: retrying would only spend the
            # backoff and another DNS lookup on it.
            refused.retryable = False
            raise refused from exc
        except _UnreadableEncodingError as exc:
            unreadable = WebsiteUnreachableError(
                f"Cannot read {url}: {exc}", details={"url": url}, cause=exc
            )
            # The server will compress the same way next time too.
            unreadable.retryable = False
            raise unreadable from exc
        except _FETCH_FAILURES as exc:
            # DNS, connection, timeout, TLS (an `ssl.SSLError` mid-body is a bare
            # OSError, not an httpx error): the site could not be reached. Never
            # an unhandled error that would lose the lead. Retryable unless the
            # same request would fail the same way next time.
            unreachable = WebsiteUnreachableError(
                f"Could not reach {url}.", details={"url": url}, cause=exc
            )
            if _is_permanent(exc):
                unreachable.retryable = False
            raise unreachable from exc

        return HttpResponse(
            url=final_url,
            status_code=status_code,
            content_type=media_type,
            text=_decode(body, charset),
        )

    async def _fetch(self, url: str) -> tuple[str, int, str, bytes, str | None]:
        """Follow redirects by hand and read the final body (a 3xx body is never read).

        Returns ``(final_url, status_code, media_type, body, charset)``. Each hop
        gets its own whole-request deadline, within `_DEADLINE_HOPS` of them in
        all. If the deadline cuts an HTML body short, the part already read is
        returned: contact details in the first part of a page still count.
        """
        loop = asyncio.get_running_loop()
        hop_budget = self._total_timeout_s
        overall = None if hop_budget is None else loop.time() + hop_budget * _DEADLINE_HOPS
        target = url
        for _hop in range(_MAX_REDIRECTS + 1):
            hop_deadline = None
            if hop_budget is not None and overall is not None:
                hop_deadline = min(overall, loop.time() + hop_budget)
            partial: list[bytes] = []
            reading_html = False
            try:
                async with asyncio.timeout_at(hop_deadline), self._open(target) as response:
                    location = response.headers.get("location")
                    if response.status_code in _REDIRECT_STATUSES and location:
                        target = urljoin(target, location)
                        continue
                    final_url = target if self._block_private else str(response.url)
                    status_code = response.status_code
                    media_type = _media_type(response)
                    charset = response.charset_encoding
                    if not _is_texty(media_type):
                        return final_url, status_code, media_type, b"", charset
                    reading_html = "html" in media_type
                    body = await self._read_body(response, partial)
                    return final_url, status_code, media_type, body, charset
            except TimeoutError:
                # `any`, not a non-empty list: a chunk that inflated to nothing
                # (only the gzip header arrived) is no page at all.
                if not (reading_html and any(partial)):
                    raise
                logger.debug(
                    "Response body cut short by the deadline; keeping what was read.",
                    extra={"url": target},
                )
                return final_url, status_code, media_type, self._joined(partial), charset
        raise httpx.TooManyRedirects("Too many redirects.")

    async def post_json(
        self, url: str, body: object, *, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        """POST JSON to a fixed API endpoint (no redirects, no private-network guard).

        Only for configured service endpoints, never for a scraped URL: the SSRF
        guard and the hand-followed redirects exist for untrusted targets.
        """
        try:
            async with asyncio.timeout(self._total_timeout_s):
                response = await self._client.post(
                    url, json=body, headers=headers, follow_redirects=False
                )
        except (httpx.RequestError, httpx.InvalidURL, ValueError, TimeoutError, OSError) as exc:
            raise WebsiteUnreachableError(
                f"Could not reach {url}.", details={"url": url}, cause=exc
            ) from exc
        return HttpResponse(
            url=str(response.url),
            status_code=response.status_code,
            content_type=_media_type(response),
            text=_decode(response.content, response.charset_encoding),
        )

    def _open(self, target: str) -> _StreamOpener:
        """Open a streamed GET, pinned to a vetted address when the guard is on."""
        return _StreamOpener(self, target)

    async def _read_body(self, response: httpx.Response, chunks: list[bytes]) -> bytes:
        """Read the body, stopping at `max_body_bytes` (the rest is never fetched).

        Each decoded chunk is also appended to `chunks` as it arrives, so a caller
        whose deadline interrupts the read still has the part already read.

        With a cap, the raw bytes are read and any gzip/deflate is inflated here
        with an output limit, so a compressed "bomb" can never expand past the cap
        in memory. The compressed input is capped too (bytes after the end of the
        compressed stream are never read), so a hostile site cannot make the
        server download and hold an unbounded body that inflates to nothing.
        A coding that cannot be inflated here (brotli, zstd) raises
        `_UnreadableEncodingError`; a token that is not a compression at all is
        read as-is.
        """
        cap = self._max_body_bytes
        if cap is None:
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
            return b"".join(chunks)
        codings = _content_codings(response.headers.get("content-encoding", ""))
        raw_limit = cap + _RAW_SLACK_BYTES
        # Every layer's output is charged to one budget: the body itself (up to
        # the cap) plus the intermediate streams, which -- like the raw input --
        # need no more bytes than the text they inflate to, give or take framing.
        inflater = _InflaterChain(codings, budget=cap + raw_limit) if codings else None
        size = raw_size = 0
        async for raw in response.aiter_raw():
            raw_size += len(raw)
            chunk = raw if inflater is None else inflater.feed(raw, cap - size)
            chunks.append(chunk)
            size += len(chunk)
            if size >= cap or raw_size >= raw_limit:
                logger.debug(
                    "Response body truncated at the size cap.",
                    extra={"url": str(response.url), "cap_bytes": cap},
                )
                break
            if inflater is not None and inflater.eof:
                break  # trailing bytes after the compressed stream are junk
        return self._joined(chunks)

    def _joined(self, chunks: list[bytes]) -> bytes:
        """The chunks read so far, cut at the size cap."""
        body = b"".join(chunks)
        return body if self._max_body_bytes is None else body[: self._max_body_bytes]

    async def aclose(self) -> None:
        await self._client.aclose()


def _is_permanent(exc: BaseException) -> bool:
    """Whether retrying the same fetch is certain to fail the same way."""
    if isinstance(exc, _PERMANENT_FAILURES):
        return True
    return isinstance(exc, httpx.RemoteProtocolError) and str(exc).startswith(_BAD_LOCATION_PREFIX)


def _media_type(response: httpx.Response) -> str:
    """The response's lowercased media type, stripped of any parameters."""
    raw: str = response.headers.get("content-type", "")
    return raw.split(";", 1)[0].strip().lower()


def _is_texty(media_type: str) -> bool:
    """Whether a body of this media type is worth decoding to text.

    HTML/XML/plain text for enrichment, and JSON for the OpenStreetMap provider
    (Milestone 3), which fetches Nominatim/Overpass responses through this same
    port. A binary body (a PDF, an image) is still left undecoded.
    """
    return (
        media_type.startswith("text/")
        or "html" in media_type
        or "xml" in media_type
        or "json" in media_type
    )


class _StreamOpener:
    """Async context manager: vet the URL, then stream a GET to it.

    With the guard on, the URL's shape is checked first (scheme, single-label
    names, literal internal IPs), so an obviously internal target never leaves the
    process. The hostname stays in the URL; on direct egress the resolved
    addresses are vetted and pinned by `_GuardedBackend` at connect time.
    """

    def __init__(self, client: HttpxClient, target: str) -> None:
        self._client = client
        self._target = target
        self._stream: contextlib.AbstractAsyncContextManager[httpx.Response] | None = None

    async def __aenter__(self) -> httpx.Response:
        http = self._client._client  # a private helper of HttpxClient
        if self._client._block_private:
            _require_public_url(self._target)
        self._stream = http.stream("GET", self._target)
        return await self._stream.__aenter__()

    async def __aexit__(self, *exc_info: object) -> None:
        if self._stream is not None:
            await self._stream.__aexit__(*exc_info)  # type: ignore[arg-type]


def _known_encoding(charset: str | None) -> str:
    """The response charset if it is a WHATWG web encoding, else utf-8.

    Unknown names (``utf8mb4``), codecs that are not text encodings at all
    (``base64``, ``rot13``, ``zlib`` -- all `codecs.lookup` would accept) and text
    codecs no browser honours (``utf-7``, ``punycode``) fall back. A standard
    label is decoded with the superset a browser uses (``Shift_JIS`` as cp932).
    """
    if charset:
        try:
            name = codecs.lookup(charset).name
        except LookupError:
            return "utf-8"
        if name in _WHATWG_CHARSETS:
            return _WHATWG_DECODERS.get(name, name)
    return "utf-8"


def _decode(body: bytes, charset: str | None) -> str:
    """Decode a body, never raising: a codec that still fails (``idna``) falls back."""
    try:
        return body.decode(_known_encoding(charset), errors="replace")
    except (LookupError, UnicodeError, ValueError):
        return body.decode("utf-8", errors="replace")


class _UnreadableEncodingError(Exception):
    """The body uses a content coding this client cannot inflate under a cap."""


def _content_codings(header: str) -> list[str]:
    """The compressions named by a Content-Encoding header, in the order applied.

    ``gzip, identity`` is gzip; ``identity``, an empty header and non-codings real
    servers send (``none``, ``utf-8``, ``binary``) are no compression at all.
    More than `_MAX_CODINGS` stacked compressions is refused as unreadable.
    """
    codings: list[str] = []
    for token in header.split(","):
        coding = token.strip().lower()
        if coding in _INFLATABLE_CODINGS:
            codings.append(coding)
        elif coding in _UNREADABLE_CODINGS:
            raise _UnreadableEncodingError(f"unsupported content-encoding {coding!r}")
    if len(codings) > _MAX_CODINGS:
        raise _UnreadableEncodingError(f"{len(codings)} stacked content-encodings")
    return codings


class _BoundedInflater:
    """Inflates gzip/deflate incrementally, never producing more than asked for.

    Input that could not be inflated within the limit (zlib's
    ``unconsumed_tail``) is kept and fed first next time, so a layer cut short
    by the limit loses nothing -- which matters when layers are stacked and an
    outer one is cut short while the cap is still far off.
    """

    # A zlib header is two bytes; fewer cannot tell zlib from raw deflate.
    _ZLIB_HEADER_BYTES = 2

    def __init__(self, encoding: str) -> None:
        # gzip: gzip header. deflate: zlib header, or (common in the wild) none.
        self._raw_fallback = encoding == "deflate"
        self._decompressor = zlib.decompressobj(
            zlib.MAX_WBITS | 16 if encoding != "deflate" else zlib.MAX_WBITS
        )
        self._started = False
        # Input not inflated yet: a header too short to classify, or the tail
        # left over when the output limit was reached.
        self._pending = b""

    @property
    def eof(self) -> bool:
        """Whether the compressed stream has ended (anything after it is ignored)."""
        return self._decompressor.eof

    @property
    def backlog(self) -> int:
        """Bytes of input held back, waiting to be inflated."""
        return 0 if self._decompressor.eof else len(self._pending)

    def feed(self, data: bytes, limit: int) -> bytes:
        """Inflate `data`, returning at most `limit` bytes (the rest is kept)."""
        if self._decompressor.eof:
            return b""
        data, self._pending = self._pending + data, b""
        if limit <= 0:
            self._pending = data
            return b""
        if not self._started and self._raw_fallback and len(data) < self._ZLIB_HEADER_BYTES:
            # Hold input until the zlib-or-raw decision can be made: a 1-byte
            # first chunk decodes as nothing, and would lock in the wrong format.
            self._pending = data
            return b""
        try:
            out = self._decompressor.decompress(data, limit)
        except zlib.error as exc:
            if self._raw_fallback and not self._started:
                self._raw_fallback = False
                self._decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                return self.feed(data, limit)
            raise httpx.DecodingError(f"Could not decompress the body: {exc}") from exc
        self._started = True
        self._pending = self._decompressor.unconsumed_tail
        return out


class _InflaterChain:
    """Undoes a list of content codings (``gzip, deflate``) in reverse order.

    The bytes every layer produces -- the intermediate streams as well as the
    body -- are charged to one per-response `budget`; going over it raises
    `httpx.DecodingError`. Without it an outer layer could inflate a few KB into
    gigabytes of padding that the inner layer turns into nothing, which never
    reaches the body cap but blocks the event loop for seconds.
    """

    def __init__(self, codings: Sequence[str], *, budget: int) -> None:
        self._layers = [_BoundedInflater(coding) for coding in reversed(codings)]
        self._budget = budget
        self._inflated = 0

    @property
    def eof(self) -> bool:
        """Whether any layer's stream has ended.

        `_layers` runs outermost first. Once an inner layer (the page itself)
        ends, whatever the outer layers still hold is trailing junk; once an outer
        layer ends, the inner ones can get no more input. Either way nothing more
        of the page can come.
        """
        return any(layer.eof for layer in self._layers)

    def feed(self, data: bytes, limit: int) -> bytes:
        """Push `data` through every layer, draining held-back input up to `limit`."""
        out: list[bytes] = []
        produced = 0
        while True:
            backlog = self._backlog()
            chunk = data
            for index, layer in enumerate(self._layers):
                # No layer produces more than the caller still wants. Past that,
                # the body layer stops at the budget, and an intermediate one at
                # one byte over it -- which is how "over" is told from "exactly at".
                remaining = self._budget - self._inflated
                if index < len(self._layers) - 1:
                    remaining += 1
                chunk = layer.feed(chunk, min(limit - produced, remaining))
                self._inflated += len(chunk)
                if self._inflated > self._budget:
                    raise httpx.DecodingError(
                        "Compressed body inflates past the size budget across its layers."
                    )
            data = b""
            out.append(chunk)
            produced += len(chunk)
            if produced >= limit or self.eof or self._backlog() == 0:
                break
            if not chunk and self._backlog() == backlog:
                break  # no layer can make progress without more input
        return b"".join(out)

    def _backlog(self) -> int:
        return sum(layer.backlog for layer in self._layers)


# The NAT64 well-known prefix (RFC 6052): DNS64 networks map every IPv4-only
# site into it, so it is allowed exactly when the embedded IPv4 address would be.
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_IPV4_BITS = 0xFFFFFFFF
# Ranges that can reach an internal IPv4 host through a translator and whose
# target cannot be read off the address: local-use NAT64 and 6to4.
_TRANSLATED_RANGES = (
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("2002::/16"),
)
# A host made only of numeric labels (decimal, octal, 0x-hex) is an IPv4 literal
# to the WHATWG URL parser and to inet_aton, however few labels it has (127.1).
_NUMERIC_LABEL = re.compile(r"(?:0[xX][0-9a-fA-F]*|[0-9]+)")
_IPV4_PARTS = 4


class _BlockedHostError(Exception):
    """The URL points at a host the enrichment client must not reach."""


def _require_public_url(url: str) -> None:
    """Refuse a URL whose shape alone marks it internal; raise `_BlockedHostError`.

    Refuses non-http(s) schemes, single-label names (``localhost``, ``n8n``,
    ``lead-generator`` -- the shape of in-cluster service names) and literal IPs
    that are not public, in every spelling a resolver accepts (``127.1``,
    ``0x7f.0.0.1``, ``127.0.0\u30021``). The host checked is the one httpx will
    send, so a proxy is never handed a name that differs from what was vetted.
    Needs no DNS, so it also works behind a proxy.
    """
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise _BlockedHostError("malformed URL") from exc
    host = parsed.raw_host.decode("ascii", errors="replace").rstrip(".").lower()
    if parsed.scheme not in ("http", "https") or not host:
        raise _BlockedHostError("not an http(s) URL")
    literal = _ip_literal(host)
    if literal is None:
        if "." not in host:
            raise _BlockedHostError("single-label host names are internal")
        return
    _require_public_address(host, literal)


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """`host` as an IP address if any resolver would read it as one, else None.

    Raises `_BlockedHostError` for an all-numeric host that is not a valid
    address: it can never be a real domain, and resolvers disagree about it.
    """
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    labels = host.split(".")
    if not all(_NUMERIC_LABEL.fullmatch(label) for label in labels):
        return None
    address = _legacy_ipv4(labels)
    if address is None:
        raise _BlockedHostError(f"{host} is not a valid IP address")
    return address


def _legacy_ipv4(labels: list[str]) -> ipaddress.IPv4Address | None:
    """Parse inet_aton's 1-4 part form (``127.1``, ``0x7f.1``, ``017.0.0.1``)."""
    if len(labels) > _IPV4_PARTS:
        return None
    numbers: list[int] = []
    for label in labels:
        if label[:2].lower() == "0x":
            numbers.append(int(label[2:] or "0", 16))
        elif len(label) > 1 and label.startswith("0"):
            try:
                numbers.append(int(label, 8))
            except ValueError:
                return None
        else:
            numbers.append(int(label))
    *head, last = numbers
    if any(number > 0xFF for number in head) or last >= 1 << (8 * (_IPV4_PARTS - len(head))):
        return None
    value = 0
    for number in head:
        value = value << 8 | number
    return ipaddress.IPv4Address(value << (8 * (_IPV4_PARTS - len(head))) | last)


def _require_public_address(
    host: str, address: ipaddress.IPv4Address | ipaddress.IPv6Address
) -> None:
    """Raise `_BlockedHostError` unless `address` is a public unicast address.

    Refuses loopback, private, link-local, reserved, site-local, multicast and
    unspecified addresses (including ``169.254.169.254``), the IPv4-compatible and
    IPv4-translated forms, and the local-use NAT64 and 6to4 ranges that can reach
    an internal IPv4 host through a translator. IPv4-mapped and well-known-prefix
    NAT64 addresses are judged by the IPv4 address they carry, so an IPv6-only
    host behind DNS64 can still reach public IPv4-only sites.
    """
    if isinstance(address, ipaddress.IPv6Address):
        embedded = address.ipv4_mapped
        if embedded is None and address in _NAT64_WELL_KNOWN:
            embedded = ipaddress.IPv4Address(int(address) & _IPV4_BITS)
        if embedded is not None:
            _require_public_address(host, embedded)
            return
        if address.is_site_local or any(address in network for network in _TRANSLATED_RANGES):
            raise _BlockedHostError(f"{host} resolves to a non-public address")
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise _BlockedHostError(f"{host} resolves to a non-public address")


async def _vetted_addresses(
    host: str, port: int
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve `host` and return its addresses, all of which must be public."""
    name = host.rstrip(".").lower()
    try:
        addresses = [ipaddress.ip_address(name)]
    except ValueError:
        if "." not in name:
            raise _BlockedHostError("single-label host names are internal") from None
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                name, port, type=socket.SOCK_STREAM
            )
        except OSError as exc:
            raise httpcore.ConnectError(f"DNS lookup failed for {name}: {exc}") from exc
        addresses = list(dict.fromkeys(ipaddress.ip_address(info[4][0]) for info in infos))
    if not addresses:
        raise httpcore.ConnectError(f"DNS lookup returned no address for {name}")
    for address in addresses:
        _require_public_address(name, address)
    return addresses


class _GuardedBackend(httpcore.AsyncNetworkBackend):
    """Connects only to vetted public addresses, racing them Happy-Eyeballs style.

    httpcore asks this backend for a TCP connection to the URL's *hostname*. It
    resolves the name once, refuses it if any address is internal, then dials the
    vetted addresses directly (so a second lookup cannot be steered elsewhere --
    DNS rebinding). TLS, SNI, the Host header and the connection pool all keep
    using the hostname, because the URL is never rewritten.

    The addresses are raced (IPv6 and IPv4 interleaved, each started
    `_CONNECTION_ATTEMPT_DELAY_S` after the previous one, or at once when it
    fails), and one `timeout` covers the lookup and every attempt -- so a dead
    address family cannot multiply the connect timeout.
    """

    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None) -> None:
        self._inner = inner if inner is not None else httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            async with asyncio.timeout(timeout):
                addresses = await _vetted_addresses(host, port)
                return await self._race(
                    _interleave_families(addresses),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(f"Timed out connecting to {host}") from exc

    async def _race(
        self,
        addresses: Sequence[ipaddress.IPv4Address | ipaddress.IPv6Address],
        port: int,
        *,
        timeout: float | None,  # noqa: ASYNC109 - passed through to the dialer
        local_address: str | None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None,
    ) -> httpcore.AsyncNetworkStream:
        """Dial staggered attempts; the first to connect wins, the rest are closed."""
        queue = deque(addresses)
        pending: set[asyncio.Task[httpcore.AsyncNetworkStream]] = set()
        errors: list[BaseException] = []
        try:
            while queue or pending:
                if queue:
                    address = queue.popleft()
                    pending.add(
                        asyncio.create_task(
                            self._inner.connect_tcp(
                                str(address),
                                port,
                                timeout=timeout,
                                local_address=local_address,
                                socket_options=socket_options,
                            )
                        )
                    )
                # Wait for a winner, a failure (dial the next address now) or the
                # stagger delay (dial the next address alongside this one).
                done, pending = await asyncio.wait(
                    pending,
                    timeout=_CONNECTION_ATTEMPT_DELAY_S if queue else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                streams: list[httpcore.AsyncNetworkStream] = []
                for task in done:
                    error = task.exception()
                    if error is None:
                        streams.append(task.result())
                    else:
                        errors.append(error)
                if streams:
                    for extra in streams[1:]:
                        await _close_quietly(extra)
                    return streams[0]
        finally:
            for task in pending:
                task.cancel()
            for result in await asyncio.gather(*pending, return_exceptions=True):
                if not isinstance(result, BaseException):
                    await _close_quietly(result)
        last = errors[-1] if errors else None
        if isinstance(last, (httpcore.ConnectError, httpcore.ConnectTimeout)):
            raise last
        raise httpcore.ConnectError(f"Could not connect to any address: {last}")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise _BlockedHostError("unix sockets are internal")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _interleave_families(
    addresses: Sequence[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Alternate address families, starting with the resolver's first choice."""
    if not addresses:
        return []
    first = [address for address in addresses if address.version == addresses[0].version]
    other = [address for address in addresses if address.version != addresses[0].version]
    ordered: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for index in range(max(len(first), len(other))):
        ordered.extend(family[index] for family in (first, other) if index < len(family))
    return ordered


async def _close_quietly(stream: object) -> None:
    """Close a connection that lost the race; it was never used."""
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        with contextlib.suppress(Exception):
            await aclose()


def _environment_proxy_mounts() -> dict[str, httpx.AsyncBaseTransport | None] | None:
    """The HTTP(S)_PROXY / ALL_PROXY / NO_PROXY settings as httpx mounts, or None.

    Read the way httpx itself would read them. A proxied pattern gets a plain
    proxy transport (the proxy resolves names from its own network, so only the
    URL's shape is vetted, as with a configured proxy); a NO_PROXY bypass gets
    the guarded direct transport.
    """
    proxies = get_environment_proxies()
    if not proxies:
        return None
    return {
        pattern: _guarded_transport() if proxy is None else httpx.AsyncHTTPTransport(proxy=proxy)
        for pattern, proxy in proxies.items()
    }


def _guarded_transport() -> httpx.AsyncHTTPTransport:
    """An httpx transport whose connections go through `_GuardedBackend`.

    httpx takes no network backend argument, so its default connection pool is
    swapped for an identical one (same TLS context, same default limits) built
    on the guarded backend.
    """
    transport = httpx.AsyncHTTPTransport()
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0)
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(),
        max_connections=limits.max_connections,
        max_keepalive_connections=limits.max_keepalive_connections,
        keepalive_expiry=limits.keepalive_expiry,
        network_backend=_GuardedBackend(),
    )
    return transport
