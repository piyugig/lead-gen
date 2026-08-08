"""Tests for the resource-blocking decision.

`should_block` is the whole policy in one pure function, so it is pinned
exhaustively here: blocking by request category, blocking by URL keyword
(case-insensitive substring), and allowing everything else. The Playwright wiring
in `install` is covered by the browser integration smoke test.
"""

from __future__ import annotations

import pytest

from app.infrastructure.browser.resource_blocking import should_block

pytestmark = pytest.mark.unit

_TYPES = ("image", "media", "font")
_KEYWORDS = ("google-analytics", "doubleclick")


class TestByCategory:
    def test_blocks_a_configured_resource_type(self) -> None:
        assert should_block(
            "image", "https://x.com/a.png", blocked_types=_TYPES, blocked_keywords=()
        )

    def test_allows_an_unlisted_resource_type(self) -> None:
        assert not should_block(
            "document", "https://x.com/", blocked_types=_TYPES, blocked_keywords=()
        )

    def test_allows_a_script_when_only_media_is_blocked(self) -> None:
        assert not should_block(
            "script", "https://x.com/app.js", blocked_types=("media",), blocked_keywords=()
        )


class TestByKeyword:
    def test_blocks_a_url_containing_a_keyword(self) -> None:
        assert should_block(
            "script",
            "https://www.google-analytics.com/ga.js",
            blocked_types=(),
            blocked_keywords=_KEYWORDS,
        )

    def test_keyword_match_is_case_insensitive(self) -> None:
        assert should_block(
            "script",
            "https://cdn.DoubleClick.net/x",
            blocked_types=(),
            blocked_keywords=_KEYWORDS,
        )

    def test_allows_a_url_without_any_keyword(self) -> None:
        assert not should_block(
            "script", "https://shop.com/app.js", blocked_types=(), blocked_keywords=_KEYWORDS
        )


class TestNothingConfigured:
    def test_allows_everything_when_no_rules(self) -> None:
        assert not should_block(
            "image", "https://x.com/a.png", blocked_types=(), blocked_keywords=()
        )
