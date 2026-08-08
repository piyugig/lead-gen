"""Tests for `RobotsGate` -- polite robots.txt enforcement (Step 4, Module 3).

Driven by a fake `HttpClientPort` that serves (or fails to serve) a robots.txt, so
they assert allow/deny, the fail-open defaults, and that robots.txt is fetched only
once per origin -- with no network.
"""

from __future__ import annotations

import pytest

from app.core.exceptions import WebsiteUnreachableError
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.modules.scraping.enrichment.robots import RobotsGate

pytestmark = pytest.mark.unit


class _FakeHttp(HttpClientPort):
    """Serves one canned response (or raises) and records the URLs requested."""

    def __init__(
        self,
        *,
        body: str = "",
        status_code: int = 200,
        content_type: str = "text/plain",
        error: Exception | None = None,
    ) -> None:
        self.calls: list[str] = []
        self._body = body
        self._status_code = status_code
        self._content_type = content_type
        self._error = error

    async def get(self, url: str) -> HttpResponse:
        self.calls.append(url)
        if self._error is not None:
            raise self._error
        return HttpResponse(
            url=url,
            status_code=self._status_code,
            content_type=self._content_type,
            text=self._body,
        )

    async def aclose(self) -> None:
        return None


_DISALLOW_PRIVATE = "User-agent: *\nDisallow: /private/\n"


class TestEnforcement:
    async def test_it_allows_a_permitted_path(self) -> None:
        http = _FakeHttp(body=_DISALLOW_PRIVATE)
        gate = RobotsGate(http, user_agent="TestBot", enabled=True)

        assert await gate.allows("https://acme.example/contact") is True

    async def test_it_denies_a_disallowed_path(self) -> None:
        http = _FakeHttp(body=_DISALLOW_PRIVATE)
        gate = RobotsGate(http, user_agent="TestBot", enabled=True)

        assert await gate.allows("https://acme.example/private/secret") is False

    async def test_it_fetches_robots_once_per_origin(self) -> None:
        http = _FakeHttp(body=_DISALLOW_PRIVATE)
        gate = RobotsGate(http, user_agent="TestBot", enabled=True)

        await gate.allows("https://acme.example/contact")
        await gate.allows("https://acme.example/about")

        assert http.calls == ["https://acme.example/robots.txt"]


class TestFailOpen:
    async def test_a_missing_robots_allows_everything(self) -> None:
        http = _FakeHttp(status_code=404, body="Not found")
        gate = RobotsGate(http, user_agent="TestBot", enabled=True)

        assert await gate.allows("https://acme.example/anything") is True

    async def test_an_unreachable_robots_allows_everything(self) -> None:
        http = _FakeHttp(error=WebsiteUnreachableError("down"))
        gate = RobotsGate(http, user_agent="TestBot", enabled=True)

        assert await gate.allows("https://acme.example/anything") is True


class TestDisabled:
    async def test_when_disabled_it_allows_without_fetching(self) -> None:
        http = _FakeHttp(body=_DISALLOW_PRIVATE)
        gate = RobotsGate(http, user_agent="TestBot", enabled=False)

        assert await gate.allows("https://acme.example/private/secret") is True
        assert http.calls == []
