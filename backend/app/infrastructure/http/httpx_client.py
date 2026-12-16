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
import socket
import zlib
from collections.abc import Iterable
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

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

# Redirect hops followed by hand when the private-network guard is on (each hop
# is re-checked, so a public URL cannot bounce the fetch onto an internal host).
_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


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
            # Ask for an uncompressed body: the size cap must bound what is held in
            # memory, and one compressed chunk can inflate ~1000x. A server that
            # compresses anyway is decompressed under the cap (`_read_body`).
            headers["Accept-Encoding"] = "identity"
        if transport is None and block_private_networks and proxy_url is None:
            # Direct egress: vet and pin addresses inside the connection layer, so
            # the URL keeps its hostname (correct TLS SNI, certificate check, Host
            # header and per-host connection pooling) while the socket only ever
            # opens to an address that was checked. Behind a proxy the proxy does
            # the resolving, from its own network, and only the URL is vetted.
            transport = _guarded_transport()
        self._client = httpx.AsyncClient(
            # With the guard on, redirects are followed by hand so every hop is
            # checked; otherwise httpx follows them.
            follow_redirects=not block_private_networks,
            timeout=httpx.Timeout(request_timeout_ms / _MS_PER_S),
            headers=headers,
            # See the class docstring: a supplied transport replaces the network,
            # and httpx would mount the proxy in front of it.
            proxy=proxy_url if transport is None else None,
            transport=transport,
        )
        # The URL itself is never logged: it carries the proxy password.
        logger.debug(
            "HTTP client created.",
            extra={"user_agent": user_agent, "proxied": proxy_url is not None},
        )

    async def get(self, url: str) -> HttpResponse:
        target = url
        try:
            async with asyncio.timeout(self._total_timeout_s):
                for _hop in range(_MAX_REDIRECTS + 1):
                    async with self._open(target) as response:
                        location = response.headers.get("location")
                        if (
                            self._block_private
                            and response.status_code in _REDIRECT_STATUSES
                            and location
                        ):
                            target = urljoin(target, location)
                            continue
                        final_url = target if self._block_private else str(response.url)
                        status_code = response.status_code
                        media_type = _media_type(response)
                        charset = response.charset_encoding
                        body = await self._read_body(response) if _is_texty(media_type) else b""
                        break
                else:
                    raise httpx.TooManyRedirects("Too many redirects.")
        except _BlockedHostError as exc:
            raise WebsiteUnreachableError(
                f"Refusing to fetch {url}: {exc}", details={"url": url}, cause=exc
            ) from exc
        except (httpx.RequestError, httpx.InvalidURL, ValueError, TimeoutError) as exc:
            # DNS, connection, timeout, TLS, too-many-redirects -- and a malformed
            # URL or redirect target (ValueError covers UnicodeError from IDNA):
            # the site could not be reached. Retryable, and never an unhandled
            # error that would lose the lead.
            raise WebsiteUnreachableError(
                f"Could not reach {url}.", details={"url": url}, cause=exc
            ) from exc

        return HttpResponse(
            url=final_url,
            status_code=status_code,
            content_type=media_type,
            text=_decode(body, charset),
        )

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
        except (httpx.RequestError, httpx.InvalidURL, ValueError, TimeoutError) as exc:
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

    async def _read_body(self, response: httpx.Response) -> bytes:
        """Read the body, stopping at `max_body_bytes` (the rest is never fetched).

        With a cap, the raw bytes are read and any gzip/deflate is inflated here
        with an output limit, so a compressed "bomb" can never expand past the cap
        in memory. An encoding that cannot be bounded this way yields no body.
        """
        cap = self._max_body_bytes
        if cap is None:
            return await response.aread()
        encoding = response.headers.get("content-encoding", "").strip().lower()
        if encoding in ("", "identity"):
            inflater: _BoundedInflater | None = None
        elif encoding in ("gzip", "x-gzip", "deflate"):
            inflater = _BoundedInflater(encoding)
        else:
            logger.debug(
                "Skipping a body with an unsupported content-encoding.",
                extra={"url": str(response.url), "encoding": encoding},
            )
            return b""
        chunks: list[bytes] = []
        size = 0
        async for raw in response.aiter_raw():
            chunk = raw if inflater is None else inflater.feed(raw, cap - size)
            chunks.append(chunk)
            size += len(chunk)
            if size >= cap:
                logger.debug(
                    "Response body truncated at the size cap.",
                    extra={"url": str(response.url), "cap_bytes": cap},
                )
                break
        return b"".join(chunks)[:cap]

    async def aclose(self) -> None:
        await self._client.aclose()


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
    """The response charset if Python knows it as a text encoding, else utf-8.

    Unknown names (``utf8mb4``) and codecs that are not text encodings at all
    (``base64``, ``rot13``, ``zlib`` -- all `codecs.lookup` would accept) fall back.
    """
    if charset:
        try:
            info = codecs.lookup(charset)
        except LookupError:
            return "utf-8"
        if getattr(info, "_is_text_encoding", True):
            return info.name
    return "utf-8"


def _decode(body: bytes, charset: str | None) -> str:
    """Decode a body, never raising: a codec that still fails (``idna``) falls back."""
    try:
        return body.decode(_known_encoding(charset), errors="replace")
    except (LookupError, UnicodeError, ValueError):
        return body.decode("utf-8", errors="replace")


class _BoundedInflater:
    """Inflates gzip/deflate incrementally, never producing more than asked for."""

    def __init__(self, encoding: str) -> None:
        # gzip: gzip header. deflate: zlib header, or (common in the wild) none.
        self._raw_fallback = encoding == "deflate"
        self._decompressor = zlib.decompressobj(
            zlib.MAX_WBITS | 16 if encoding != "deflate" else zlib.MAX_WBITS
        )
        self._started = False

    def feed(self, data: bytes, limit: int) -> bytes:
        """Inflate `data`, returning at most `limit` bytes (the rest is dropped)."""
        if limit <= 0:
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
        return out


# Ranges that `is_global` lets through but that can still reach internal IPv4
# hosts through a translator: NAT64 well-known prefix and 6to4.
_TRANSLATED_RANGES = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("2002::/16"),
)


class _BlockedHostError(Exception):
    """The URL points at a host the enrichment client must not reach."""


def _require_public_url(url: str) -> None:
    """Refuse a URL whose shape alone marks it internal; raise `_BlockedHostError`.

    Refuses non-http(s) schemes, single-label names (``localhost``, ``n8n``,
    ``lead-generator`` -- the shape of in-cluster service names) and literal IPs
    that are not public. Needs no DNS, so it also works behind a proxy.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise _BlockedHostError("not an http(s) URL")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host:
            raise _BlockedHostError("single-label host names are internal") from None
        return
    _require_public_address(host, literal)


def _require_public_address(
    host: str, address: ipaddress.IPv4Address | ipaddress.IPv6Address
) -> None:
    """Raise `_BlockedHostError` unless `address` is a public unicast address.

    Refuses loopback, private, link-local, reserved, multicast and unspecified
    addresses (including ``169.254.169.254``) and the NAT64/6to4 ranges that can
    reach an internal IPv4 host through a translator.
    """
    translated = address.version == 6 and any(address in network for network in _TRANSLATED_RANGES)
    if not address.is_global or address.is_multicast or translated:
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
    """Connects only to vetted public addresses, trying each in turn.

    httpcore asks this backend for a TCP connection to the URL's *hostname*. It
    resolves the name once, refuses it if any address is internal, then dials the
    vetted addresses directly (so a second lookup cannot be steered elsewhere --
    DNS rebinding). TLS, SNI, the Host header and the connection pool all keep
    using the hostname, because the URL is never rewritten.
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
        addresses = await _vetted_addresses(host, port)
        last_error: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc  # try the host's next address
        if last_error is None:  # unreachable: _vetted_addresses never returns []
            raise httpcore.ConnectError(f"No address to connect to for {host}")
        raise last_error

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise _BlockedHostError("unix sockets are internal")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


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
