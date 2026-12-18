"""A robots.txt gate for polite enrichment (Step 4).

Enrichment fetches third-party business websites, so it asks each site's
robots.txt for permission first (decision D4). `RobotsGate` fetches and parses a
site's rules **once per origin** (a lead's homepage and its contact/about pages
share an origin, so that is one fetch), then answers `allows(url)` for the
configured User-Agent.

It is deliberately fail-open: a missing, empty, error, or unreachable robots.txt
means "allowed" -- the standard interpretation, and the safe default for a tool
whose job is to read a business's own public site. Parsing uses the stdlib
`urllib.robotparser`, so there is no new dependency and no network code here beyond
the injected `HttpClientPort`.
"""

from __future__ import annotations

from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from app.core.exceptions import WebsiteUnreachableError
from app.core.logging_config import get_logger
from app.domain.ports.http_client import HttpClientPort

logger = get_logger(__name__)


class RobotsGate:
    """Answers whether a URL may be fetched, per its site's robots.txt."""

    def __init__(self, http: HttpClientPort, *, user_agent: str, enabled: bool) -> None:
        self._http = http
        self._user_agent = user_agent
        self._enabled = enabled
        # One parser per origin (scheme://host[:port]); an origin is absent until
        # its robots.txt has been fetched, then cached so it is fetched only once.
        self._parsers: dict[str, RobotFileParser] = {}

    async def allows(self, url: str) -> bool:
        """Whether `url` may be fetched. Always True when robots checking is off."""
        if not self._enabled:
            return True
        origin = _origin(url)
        parser = self._parsers.get(origin)
        if parser is None:
            parser = await self._load(origin)
            self._parsers[origin] = parser
        try:
            return parser.can_fetch(self._user_agent, url)
        except ValueError:
            # The stdlib re-quotes the URL and each rule; a lone surrogate or a
            # malformed URL raises (UnicodeError is a ValueError). Fail open.
            logger.debug("robots.txt check failed; allowing.", extra={"url": url})
            return True

    async def _load(self, origin: str) -> RobotFileParser:
        """Fetch and parse `origin`'s robots.txt; fail-open to allow-all."""
        parser = RobotFileParser()
        robots_url = f"{origin}/robots.txt"
        try:
            response = await self._http.get(robots_url)
        except WebsiteUnreachableError:
            logger.debug("robots.txt unreachable; allowing.", extra={"origin": origin})
            parser.parse([])  # no rules -> allow all
            return parser

        if response.ok and response.text:
            try:
                parser.parse(response.text.splitlines())
            except ValueError:
                # A rule the stdlib cannot re-quote (a lone surrogate, which some
                # charsets decode to) is unreadable: fail open, as for a 404.
                logger.debug("robots.txt unparsable; allowing.", extra={"origin": origin})
                parser = RobotFileParser()
                parser.parse([])
        else:
            # Missing (404), empty, or an error status: allow all, per convention.
            parser.parse([])
        return parser


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"
