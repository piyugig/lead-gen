"""The HTTP client port -- fetching a URL's content, behind an abstraction.

Website enrichment (Step 4) needs to GET business websites to look for contact
emails; this is the narrow outbound capability it depends on. Keeping it a port
means the enricher is unit-tested against a fake, while the real httpx adapter
lives in `app.infrastructure.http` and nothing above that layer imports httpx.

It mirrors `BrowserPort`: a domain-level contract with a stdlib-only response DTO,
and no knowledge of who fetches or why. The exceptions it documents live in
`app.core`; like `BrowserPort`, this port names them without importing them, so
the domain layer stays free of the application layer.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

# A 2xx status is the "success" band; anything else is a completed exchange the
# caller must interpret, not a transport failure.
_OK_MIN = 200
_OK_MAX = 300


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """One completed HTTP GET, reduced to what enrichment needs.

    A stdlib-only value (like `PageSnapshot`), so it is a legitimate domain DTO.
    `text` holds the decoded body for HTML/text responses and is empty otherwise:
    a binary body (a PDF, an image) is never decoded, because enrichment only ever
    reads HTML.

    Attributes:
        url: The final URL after any redirects were followed.
        status_code: The HTTP status of the final response.
        content_type: The lowercased media type (no parameters), e.g. "text/html".
        text: The decoded body for a text/HTML response, else "".
    """

    url: str
    status_code: int
    content_type: str
    text: str

    @property
    def ok(self) -> bool:
        """True for a 2xx status."""
        return _OK_MIN <= self.status_code < _OK_MAX

    @property
    def is_html(self) -> bool:
        """True for a 2xx HTML response -- the only kind worth parsing for emails."""
        return self.ok and "html" in self.content_type


class HttpClientPort(ABC):
    """Fetches the content of a URL over HTTP."""

    @abstractmethod
    async def get(self, url: str) -> HttpResponse:
        """GET `url`, following redirects, and return the response.

        A completed exchange returns an `HttpResponse` for *any* status, including
        4xx and 5xx -- what a status means is the caller's decision. Only a
        transport-level failure (DNS, connection, timeout, TLS) raises.

        Raises:
            WebsiteUnreachableError: the request could not be completed. It is
                retryable, so the enricher's retry policy can ride out a blip.
        """

    async def post_json(
        self, url: str, body: object, *, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        """POST `body` as JSON and return the response, with `get`'s contract.

        For JSON APIs that only take POST (Google Places). Not abstract, so the many
        GET-only fakes need not implement it.

        Raises:
            WebsiteUnreachableError: the request could not be completed.
        """
        raise NotImplementedError

    @abstractmethod
    async def aclose(self) -> None:
        """Release the underlying connection pool. Registered as a shutdown hook."""
