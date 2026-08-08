"""The extension's parser must agree with the server's, record for record (M7.3).

Milestone 7 leaves two implementations of one contract: `parser.py`, which reads a
saved snapshot on the server, and `extension/scraping/parser.js`, which reads a
live page in the user's browser. Design risk R5 is that they drift -- and drift
here does not raise anything. It quietly halves somebody's leads, or fills a field
with the wrong string, and the first sign is a customer complaint.

So they are pinned to the same evidence: every fixture in
`tests/fixtures/google_maps/` is parsed by both and the outputs compared field by
field.

Why real Chromium rather than a Node DOM library
------------------------------------------------
The JavaScript parser's whole job is `querySelector` against a rendered page, and
what actually runs it is Chromium. A Node DOM emulator would test agreement with
*that emulator's* CSS engine, which is precisely the thing not in production;
`nth-child` behaviour, `closest()` and attribute matching are exactly where such
libraries differ. Chromium is already a dependency of this suite (see
`test_scraping_end_to_end.py`), so using it costs nothing and removes the
emulator from the chain of trust. It also keeps the extension dependency-free:
adding jsdom would mean npm and a node_modules tree in a project that has
deliberately had neither.

The JS is loaded from `extension/scraping/parser.js` -- the file that ships. No
copy is inlined here, because a copy is the drift this test exists to prevent.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from app.domain.entities import SearchQuery
from app.domain.enums import SourceType
from app.modules.scraping.providers.google_maps.client_instructions import (
    google_maps_instructions,
)
from app.modules.scraping.providers.google_maps.parser import parse_snapshot

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).parent.parent / "fixtures" / "google_maps"
_PARSER_JS = Path(__file__).parents[3] / "extension" / "scraping" / "parser.js"

# Every fixture that represents a *results* page. `detail_page.html` is excluded:
# the detail fallback is a server-side concern (the client scrapes list feeds), so
# there is no JS counterpart to compare it against.
_RESULT_FIXTURES = (
    "results_feed.html",
    "missing_fields.html",
    "layout_variation.html",
    "duplicates.html",
    "live_card_rows.html",
    "no_results.html",
    "consent_wall.html",
    "captcha.html",
)

# The fields both implementations produce. `extra` is server-only (it carries the
# place URL for the detail fallback) and has no client equivalent.
_COMPARED = ("name", "source_ref", "category", "raw_phone", "raw_website", "address")

# Parses one page of HTML with the shipped JS and reports what it saw.
ParseWithClient = Callable[[str], Awaitable[dict[str, Any]]]


@pytest.fixture(scope="session")
def chromium_available() -> None:
    """Skip this module unless Playwright's Chromium is actually installed."""
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Playwright is unavailable: {exc}")
    if not executable.exists():  # pragma: no cover - environment dependent
        pytest.skip("Chromium is not installed; run 'playwright install chromium'.")


@pytest.fixture(scope="session")
def instructions() -> dict[str, Any]:
    """The very payload the server hands a client, built from `selectors.py`."""
    query = SearchQuery(
        category="dentist",
        location="Jaipur",
        max_results=50,
        providers=(SourceType.GOOGLE_MAPS_CLIENT,),
        expand=False,
    )
    return dict(google_maps_instructions(query))


_EVALUATE = """
({ source, instructions }) => {
    const module = new Function(source + `
        ; return { parsePage, detectPageState, supportsInstructions };
    `)();
    try {
        return {
            state: module.detectPageState(document, instructions),
            records: module.parsePage(document, instructions),
            error: null,
        };
    } catch (err) {
        return { state: null, records: [], error: String(err.message) };
    }
}
"""


@pytest.fixture
async def run_client_parser(
    chromium_available: None, instructions: dict[str, Any]
) -> AsyncIterator[ParseWithClient]:
    """An async callable that parses fixture HTML with the shipped JS, in Chromium.

    Async, and function-scoped, deliberately. The suite runs `asyncio_mode = auto`,
    and holding Playwright's *sync* API open across a session leaves its own loop
    installed on the main thread -- which silently stops every later async test
    from being awaited at all. Using the async API keeps this test inside the one
    event loop pytest already manages.
    """
    from playwright.async_api import async_playwright

    module_source = _PARSER_JS.read_text(encoding="utf-8")
    # The file is an ES module; strip the `export` keywords so it can be evaluated
    # as a plain script inside the page, then hand back its entry points.
    inlined = module_source.replace("export function", "function")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()

        async def parse(html: str) -> dict[str, Any]:
            await page.set_content(html, wait_until="load")
            result: dict[str, Any] = await page.evaluate(
                _EVALUATE, {"source": inlined, "instructions": instructions}
            )
            return result

        try:
            yield parse
        finally:
            await browser.close()


def _normalise(record: dict[str, Any]) -> dict[str, Any]:
    """Compare only the shared fields, with falsy-empty treated as absent."""
    return {key: (record.get(key) or None) for key in _COMPARED}


@pytest.mark.parametrize("fixture", _RESULT_FIXTURES)
async def test_both_parsers_agree_on_every_fixture(
    fixture: str, run_client_parser: ParseWithClient
) -> None:
    html = (_FIXTURES / fixture).read_text(encoding="utf-8")

    server = [
        _normalise(
            {
                "name": business.name,
                "source_ref": business.source_ref,
                "category": business.category,
                "raw_phone": business.raw_phone,
                "raw_website": business.raw_website,
                "address": business.address,
            }
        )
        for business in parse_snapshot(html)
    ]
    client_result = await run_client_parser(html)
    assert client_result["error"] is None, f"the client parser raised: {client_result['error']}"
    client = [_normalise(record) for record in client_result["records"]]

    assert client == server, (
        f"{fixture}: the two parsers disagree.\n"
        f"server: {json.dumps(server, indent=2, ensure_ascii=False)}\n"
        f"client: {json.dumps(client, indent=2, ensure_ascii=False)}"
    )


async def test_the_comparison_is_not_vacuous(run_client_parser: ParseWithClient) -> None:
    # Two parsers that both return nothing agree perfectly and prove nothing. This
    # guards the file above from degrading into that if a card selector ever goes
    # stale: the fixtures must keep yielding real records for the parity checks to
    # mean anything.
    total = 0
    for fixture in _RESULT_FIXTURES:
        parsed = await run_client_parser((_FIXTURES / fixture).read_text(encoding="utf-8"))
        total += len(parsed["records"])

    assert total >= 10, f"the client parser found only {total} records across all fixtures"


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("no_results.html", "no_results"),
        ("captcha.html", "captcha"),
        ("results_feed.html", "ok"),
    ],
)
async def test_the_client_classifies_pages_the_way_the_server_does(
    fixture: str, expected: str, run_client_parser: ParseWithClient
) -> None:
    # The classification matters as much as the records: reporting a bot wall as
    # an empty search would tell the user their category has no businesses in it.
    html = (_FIXTURES / fixture).read_text(encoding="utf-8")

    assert (await run_client_parser(html))["state"] == expected


async def test_ratings_and_review_counts_survive_the_round_trip(
    run_client_parser: ParseWithClient,
) -> None:
    # Numeric coercion is the easiest thing to get subtly wrong across two
    # languages ("(1,234)" -> 1234), and it is compared nowhere above.
    html = (_FIXTURES / "results_feed.html").read_text(encoding="utf-8")

    server = parse_snapshot(html)
    client = (await run_client_parser(html))["records"]

    assert [b.rating for b in server] == [record["rating"] for record in client]
    assert [b.reviews_count for b in server] == [record["reviews_count"] for record in client]
