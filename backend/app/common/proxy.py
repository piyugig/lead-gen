"""The outbound proxy every network adapter can route through (Milestone 6, P4.2).

Why this exists: once the backend is one hosted container serving many tenants,
every request leaves from a single server IP -- exactly the signal Google's
anti-bot systems key on, and the reason a shared deployment gets throttled far
sooner than a laptop does. Routing outbound scraping traffic through a proxy (or
a rotating proxy endpoint) spreads that load, so one blocked address does not
take the whole deployment down.

The two consumers want the same proxy in two different shapes: Playwright takes
the endpoint and the credentials as separate fields, while httpx takes one URL
with the credentials embedded. This module owns that translation, so neither
adapter has to know about the other's format and the credentials are encoded in
exactly one place. It is pure stdlib -- no httpx, no Playwright, no config.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

# Marks the boundary between a proxy URL's scheme and its endpoint. Required:
# a proxy without a scheme is ambiguous to both httpx and Chromium.
_SCHEME_SEPARATOR = "://"


@dataclass(frozen=True, slots=True)
class ProxyConfig:
    """One outbound proxy endpoint, with optional credentials.

    `server` is the credential-free URL (`http://proxy.example.com:8080`);
    `username`/`password` are held apart from it because that is the form
    Playwright needs, and splicing them into a URL is lossy to reverse.
    """

    server: str
    username: str = ""
    password: str = ""

    def __post_init__(self) -> None:
        """Reject a server that cannot be turned into either required shape.

        Validated here as well as in configuration because this object is the
        contract the adapters trust: if it exists, both `as_url` and the
        Playwright mapping are guaranteed to produce something usable.
        """
        if not self.server:
            raise ValueError("A proxy needs a server URL.")
        if _SCHEME_SEPARATOR not in self.server:
            raise ValueError(
                f"A proxy server needs a scheme, e.g. http://host:port (got {self.server!r})."
            )

    @property
    def has_credentials(self) -> bool:
        """Whether the proxy authenticates. A blank username means anonymous."""
        return bool(self.username)

    def as_url(self) -> str:
        """The proxy as one URL with any credentials embedded -- the httpx form.

        Both parts are percent-encoded: proxy passwords routinely contain `@`,
        `:` and `/`, which would otherwise break the URL apart at the wrong place.
        """
        if not self.has_credentials:
            return self.server
        scheme, _, endpoint = self.server.partition(_SCHEME_SEPARATOR)
        userinfo = f"{quote(self.username, safe='')}:{quote(self.password, safe='')}"
        return f"{scheme}{_SCHEME_SEPARATOR}{userinfo}@{endpoint}"

    def describe(self) -> str:
        """A log-safe rendering: the endpoint, never the credentials.

        Used in the launch/startup log lines so an operator can confirm which
        proxy is in force without the password reaching a log file.
        """
        return f"{self.server} (authenticated)" if self.has_credentials else self.server
