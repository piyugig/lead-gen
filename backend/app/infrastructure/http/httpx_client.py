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

import httpx

from app.core.exceptions import WebsiteUnreachableError
from app.core.logging_config import get_logger
from app.domain.ports.http_client import HttpClientPort, HttpResponse

logger = get_logger(__name__)

# Milliseconds per second, for turning the config timeout into httpx's seconds.
_MS_PER_S = 1000.0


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
    ) -> None:
        self._client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(request_timeout_ms / _MS_PER_S),
            headers={"User-Agent": user_agent},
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
        try:
            response = await self._client.get(url)
        except httpx.RequestError as exc:
            # DNS, connection, timeout, TLS, too-many-redirects: the site could not
            # be reached. Retryable, so the enricher can ride out a transient blip.
            raise WebsiteUnreachableError(
                f"Could not reach {url}.", details={"url": url}, cause=exc
            ) from exc

        media_type = _media_type(response)
        return HttpResponse(
            url=str(response.url),
            status_code=response.status_code,
            content_type=media_type,
            text=response.text if _is_texty(media_type) else "",
        )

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
