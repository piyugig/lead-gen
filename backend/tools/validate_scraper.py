"""Local validation utility for the Google Maps scraping framework.

Executes the checks in `docs/VALIDATION-PLAN.md` against the *existing* public
interfaces -- it changes no architecture, it only drives it. Offline checks run
deterministically (fake `BrowserPort`, real parser/collector/provider, and real
Chromium against local `file://` pages); the opt-in `--live` tier drives one real
Google Maps query for the checks that need the live DOM.

    python -m tools.validate_scraper                 # offline checks
    python -m tools.validate_scraper --live          # + one real Google query
    python -m tools.validate_scraper --live \
        --query "dentist in Jaipur" --query "cafe in Mumbai" --report report.md
    python -m tools.validate_scraper --only stealth,blocking

Exits non-zero if any correctness check FAILs, so it can gate the pre-Module-6
checklist.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import functools
import logging
import os
import time
import tracemalloc
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from types import TracebackType

from app.common.retry import RetryPolicy
from app.core.config import Settings, reset_settings_cache
from app.core.exceptions import (
    BlockedByTargetError,
    BrowserError,
    CaptchaDetectedError,
    NoResultsError,
    OperationTimeoutError,
    ParseError,
)
from app.domain.entities import RawBusiness, SearchQuery
from app.domain.navigation import NavigationPlan, PageSnapshot, PaginationStrategy
from app.domain.ports.browser import BrowserPort
from app.domain.value_objects import Fingerprint
from app.infrastructure.browser import PlaywrightBrowser
from app.infrastructure.browser import pagination as pagination_engine
from app.modules.scraping.deduplicator import fingerprint_for
from app.modules.scraping.providers.google_maps.parser import detect_block, parse_snapshot
from app.modules.scraping.providers.google_maps.provider import GoogleMapsScraper

# --- Thresholds (see the validation plan; performance/memory are WARN, not FAIL) ---
_MIN_CARDS_PER_SEC = 2_000.0
_MAX_MS_PER_SNAPSHOT = 100.0
_MAX_MEMORY_MB = 64.0
_LIVE_MIN_NAME_RATE = 0.95
_LIVE_MIN_SOURCE_REF_RATE = 0.90

# The default live term when none is given, and the polite pause between two live
# queries so a multi-category run never hammers the target.
_DEFAULT_LIVE_QUERY = "dentist in Jaipur"
_LIVE_QUERY_DELAY_S = 5.0

# A valid 1x1 PNG so that, absent blocking, the browser would load it.
_PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class Status(StrEnum):
    PASS = "PASS"  # noqa: S105 - a status label, not a secret
    FAIL = "FAIL"
    WARN = "WARN"
    SKIP = "SKIP"


@dataclass(frozen=True)
class Result:
    area: str
    title: str
    status: Status
    detail: str
    metrics: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LiveQueryReport:
    """One live query's measured outcome -- a row in the validation report."""

    query: str
    leads: int
    duplicates_removed: int
    unidentifiable: int
    parser_failures: int
    selector_failures: int
    consent: str
    captcha: str
    retries: int
    stop_reason: str
    seconds: float
    peak_mb: float
    name_rate: float
    source_ref_rate: float
    status: Status
    note: str


@dataclass(frozen=True)
class Args:
    live: bool
    headful: bool
    queries: tuple[str, ...]
    max_results: int
    only: tuple[str, ...]
    verbose: bool
    report: str


@dataclass(frozen=True)
class Env:
    settings: Settings
    fixtures: Path
    workdir: Path
    args: Args
    chromium: bool


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
async def _instant_sleep(_delay: float) -> None:
    return None


def _fingerprint(settings: Settings) -> Callable[[RawBusiness], Fingerprint]:
    return functools.partial(
        fingerprint_for, default_country_code=settings.scraping.default_country_code
    )


def _offline_scraper(
    browser: BrowserPort, settings: Settings, *, attempts: int = 3
) -> GoogleMapsScraper:
    return GoogleMapsScraper(
        browser,
        fingerprint=_fingerprint(settings),
        retry_policy=RetryPolicy(max_attempts=attempts, base_delay_seconds=0.0, jitter=0.0),
        sleep=_instant_sleep,
        jitter_source=lambda: 0.0,
    )


async def _run_scrape(
    scraper: GoogleMapsScraper, query: SearchQuery
) -> tuple[list[RawBusiness], Exception | None]:
    """Drain a scrape, capturing any error (a validation harness records outcomes)."""
    businesses: list[RawBusiness] = []
    try:
        # No job exists here -- this harness drives the provider directly against
        # live Maps. A server-side provider ignores the id (Milestone 7).
        async for business in scraper.scrape(query, job_id="validation-harness"):
            businesses.append(business)
    except Exception as exc:  # the harness classifies whatever is raised
        return businesses, exc
    return businesses, None


_QUERY = SearchQuery(category="dentist", location="Jaipur", max_results=50)


# A "run" is one paginate() call: raise, yield htmls, or yield then raise.
type Run = Exception | list[str] | tuple[list[str], Exception]


class FakeBrowser(BrowserPort):
    """A scripted `BrowserPort`: replays fixture snapshots or injects engine errors."""

    def __init__(self, runs: Sequence[Run]) -> None:
        self._runs = list(runs)
        self._index = 0
        self.calls: list[tuple[str, NavigationPlan]] = []

    async def fetch(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_selector: str | None = None,
        max_scrolls: int = 0,
    ) -> str:
        raise NotImplementedError

    async def paginate(self, url: str, plan: NavigationPlan) -> AsyncIterator[PageSnapshot]:
        self.calls.append((url, plan))
        run = self._runs[self._index]
        self._index += 1
        if isinstance(run, Exception):
            raise run
        htmls, error = (run, None) if isinstance(run, list) else run
        for step, html in enumerate(htmls):
            yield PageSnapshot(html=html, url=url, step=step)
        if error is not None:
            raise error


class LogCapture:
    """Capture the records of one or more named loggers for the duration of a block."""

    def __init__(self, *logger_names: str) -> None:
        self._names = logger_names
        self.records: list[logging.LogRecord] = []
        self._handler = _ListHandler(self.records)
        self._restore: list[tuple[logging.Logger, int, bool]] = []

    def __enter__(self) -> LogCapture:
        for name in self._names:
            logger = logging.getLogger(name)
            # Capture into our handler only; do not let records reach the console.
            self._restore.append((logger, logger.level, logger.propagate))
            logger.setLevel(logging.DEBUG)
            logger.propagate = False
            logger.addHandler(self._handler)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        for logger, level, propagate in self._restore:
            logger.removeHandler(self._handler)
            logger.setLevel(level)
            logger.propagate = propagate


class _ListHandler(logging.Handler):
    def __init__(self, sink: list[logging.LogRecord]) -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        self._sink.append(record)


def _synthetic_card(index: int) -> str:
    ref = f"0x{index:016x}:0x{index:016x}"
    href = f"https://www.google.com/maps/place/Biz+{index}/data=!4m5!3m4!1s{ref}!8m2!3d26!4d75"
    return (
        '<div class="Nv2PK">'
        f'<a class="hfpxzc" href="{href}" aria-label="Biz {index}"></a>'
        f'<div class="qBF1Pd fontHeadlineSmall">Biz {index}</div>'
        '<span class="MW4etd">4.5</span><span class="UY7F9">(10)</span>'
        f'<div class="W4Efsd">Dentist · Street {index}</div>'
        "</div>"
    )


def _synthetic_feed(cards: int) -> str:
    return f'<div role="feed">{"".join(_synthetic_card(i) for i in range(cards))}</div>'


def _fixture(env: Env, name: str) -> str:
    return (env.fixtures / name).read_text(encoding="utf-8")


def _population_rates(businesses: list[RawBusiness]) -> dict[str, str]:
    if not businesses:
        return {}
    total = len(businesses)
    fields = ("name", "source_ref", "category", "address", "rating", "reviews_count", "raw_website")
    rates: dict[str, str] = {}
    for name in fields:
        present = sum(1 for b in businesses if getattr(b, name) is not None)
        rates[name] = f"{present / total:.0%}"
    return rates


# ---------------------------------------------------------------------------
# Checks (grouped by validation-plan section)
# ---------------------------------------------------------------------------
async def check_selectors(env: Env) -> list[Result]:
    """§3 offline: every fixture parses to the expected field set."""
    feed = parse_snapshot(_fixture(env, "results_feed.html"))
    missing = parse_snapshot(_fixture(env, "missing_fields.html"))
    variation = parse_snapshot(_fixture(env, "layout_variation.html"))
    ok = (
        len(feed) == 3
        and feed[0].name == "Acme Dental Clinic"
        and feed[0].source_ref == "0x396c4b1234567890:0xabcdef1234567890"
        and feed[0].rating == 4.6
        and feed[0].reviews_count == 128
        and feed[0].raw_website == "https://acmedental.example.com/"
        and len(missing) == 2
        and missing[0].rating is None
        and len(variation) == 2
        and variation[0].name == "Green Valley Dental"  # .fontHeadlineSmall fallback
        and variation[1].name == "Sunrise Dental"  # aria-label fallback
    )
    status = Status.PASS if ok else Status.FAIL
    return [
        Result(
            "selectors",
            "Selector stability (fixtures)",
            status,
            "all fixtures parse to their expected fields"
            if ok
            else "a fixture parsed unexpectedly",
            {"feed_cards": str(len(feed)), **_population_rates(feed)},
        )
    ]


async def check_failures(env: Env) -> list[Result]:
    """§4: injected engine failures surface as the right domain error, with context."""
    _, timeout_exc = await _run_scrape(
        _offline_scraper(FakeBrowser([OperationTimeoutError("x")] * 3), env.settings), _QUERY
    )
    _, browser_exc = await _run_scrape(
        _offline_scraper(FakeBrowser([BrowserError("x")] * 3), env.settings), _QUERY
    )
    _, parse_exc = await _run_scrape(
        _offline_scraper(
            FakeBrowser([['<div role="feed"><div class="X"></div></div>']]), env.settings
        ),
        _QUERY,
    )

    typed = (
        isinstance(timeout_exc, OperationTimeoutError)
        and isinstance(browser_exc, BrowserError)
        and isinstance(parse_exc, ParseError)
    )
    context_ok = all(
        isinstance(exc, (OperationTimeoutError, BrowserError, ParseError))
        and exc.details.get("provider") == "google_maps"
        for exc in (timeout_exc, browser_exc, parse_exc)
    )
    ok = typed and context_ok
    return [
        Result(
            "failures",
            "Failure scenarios",
            Status.PASS if ok else Status.FAIL,
            "timeout/browser/parse errors are typed and carry provider context"
            if ok
            else "an injected failure did not translate correctly",
        )
    ]


async def check_captcha(env: Env) -> list[Result]:
    """§5: CAPTCHA/block classification and provider errors."""
    kind = detect_block(_fixture(env, "captcha.html"))
    block_kind = detect_block("<html><body>Error 403: access denied</body></html>")

    _, captcha_exc = await _run_scrape(
        _offline_scraper(FakeBrowser([[_fixture(env, "captcha.html")]]), env.settings), _QUERY
    )
    _, block_exc = await _run_scrape(
        _offline_scraper(FakeBrowser([["<html>Error 403: access denied</html>"]]), env.settings),
        _QUERY,
    )
    ok = (
        kind == "captcha"
        and block_kind == "block"
        and isinstance(captcha_exc, CaptchaDetectedError)
        and isinstance(block_exc, BlockedByTargetError)
    )
    return [
        Result(
            "captcha",
            "CAPTCHA / block scenarios",
            Status.PASS if ok else Status.FAIL,
            "captcha->CaptchaDetectedError, block->BlockedByTargetError"
            if ok
            else "a wall was not classified/raised correctly",
        )
    ]


async def check_empty(env: Env) -> list[Result]:
    """§6: an empty search is NoResultsError; an early no-feed snapshot is not."""
    _, empty_exc = await _run_scrape(
        _offline_scraper(FakeBrowser([[_fixture(env, "no_results.html")]]), env.settings), _QUERY
    )
    early_ok = parse_snapshot("<html><body>loading</body></html>") == []
    ok = isinstance(empty_exc, NoResultsError) and early_ok
    return [
        Result(
            "empty",
            "Empty-result scenarios",
            Status.PASS if ok else Status.FAIL,
            "empty search -> NoResultsError; early snapshot -> []"
            if ok
            else "empty handling wrong",
        )
    ]


async def check_duplicates(env: Env) -> list[Result]:
    """§7: duplicate businesses collapse via fingerprint dedup."""
    businesses, _ = await _run_scrape(
        _offline_scraper(FakeBrowser([[_fixture(env, "duplicates.html")]]), env.settings), _QUERY
    )
    names = [b.name for b in businesses]
    ok = names == ["Dup Dental", "Unique Dental"]
    return [
        Result(
            "duplicates",
            "Duplicate detection",
            Status.PASS if ok else Status.FAIL,
            f"3 cards -> {len(names)} unique leads" if ok else f"unexpected dedup: {names}",
        )
    ]


async def check_retry(env: Env) -> list[Result]:
    """§10: retry only while idempotent, bounded, not after a yield."""
    retried = FakeBrowser([OperationTimeoutError("blip"), [_fixture(env, "results_feed.html")]])
    r_businesses, r_exc = await _run_scrape(_offline_scraper(retried, env.settings), _QUERY)
    retry_ok = r_exc is None and len(r_businesses) == 3 and len(retried.calls) == 2

    after = FakeBrowser([([_fixture(env, "results_feed.html")], OperationTimeoutError("mid"))])
    a_businesses, a_exc = await _run_scrape(_offline_scraper(after, env.settings), _QUERY)
    after_ok = (
        isinstance(a_exc, OperationTimeoutError)
        and len(a_businesses) == 3
        and len(after.calls) == 1
    )

    exhausted = FakeBrowser(
        [OperationTimeoutError("1"), OperationTimeoutError("2"), OperationTimeoutError("3")]
    )
    _, e_exc = await _run_scrape(_offline_scraper(exhausted, env.settings), _QUERY)
    exhausted_ok = isinstance(e_exc, OperationTimeoutError) and len(exhausted.calls) == 3

    ok = retry_ok and after_ok and exhausted_ok
    return [
        Result(
            "retry",
            "Retry verification",
            Status.PASS if ok else Status.FAIL,
            "retries before first yield, bounded, never after a yield"
            if ok
            else "retry behaviour incorrect",
        )
    ]


async def check_partial(env: Env) -> list[Result]:
    """§11: a mid-stream CAPTCHA keeps every lead found before it."""
    browser = FakeBrowser([[_fixture(env, "results_feed.html"), _fixture(env, "captcha.html")]])
    businesses, exc = await _run_scrape(_offline_scraper(browser, env.settings), _QUERY)
    ok = isinstance(exc, CaptchaDetectedError) and len(businesses) == 3
    return [
        Result(
            "partial",
            "Partial-result verification",
            Status.PASS if ok else Status.FAIL,
            f"{len(businesses)} leads kept before the mid-stream CAPTCHA"
            if ok
            else "partial results were lost",
        )
    ]


async def check_logging(env: Env) -> list[Result]:
    """§12: provider and pagination emit structured records with their fields."""
    # Provider: a retry warning with reason/attempt.
    with LogCapture("app.modules.scraping.providers.google_maps.provider") as provider_logs:
        browser = FakeBrowser([OperationTimeoutError("blip"), [_fixture(env, "results_feed.html")]])
        await _run_scrape(_offline_scraper(browser, env.settings), _QUERY)
    retries = [r for r in provider_logs.records if r.getMessage().startswith("Retrying")]
    provider_ok = bool(retries) and all(
        hasattr(r, "reason") and hasattr(r, "attempt") for r in retries
    )

    # Pagination: a step line and a stop line with their fields.
    with LogCapture("app.infrastructure.browser.pagination") as pag_logs:
        await _drain_pagination()
    steps = [r for r in pag_logs.records if r.getMessage() == "Pagination step."]
    stops = [r for r in pag_logs.records if r.getMessage() == "Pagination stopped."]
    pagination_ok = (
        bool(steps)
        and all(hasattr(r, "strategy") and hasattr(r, "step") for r in steps)
        and all(hasattr(r, "signature_changed") and hasattr(r, "elapsed_ms") for r in steps)
        and bool(stops)
        and all(hasattr(r, "reason") for r in stops)
    )
    ok = provider_ok and pagination_ok
    return [
        Result(
            "logging",
            "Logging verification",
            Status.PASS if ok else Status.FAIL,
            "provider retry + pagination step/stop records carry their fields"
            if ok
            else "a structured log field was missing",
        )
    ]


async def _drain_pagination() -> None:
    plan = NavigationPlan(
        strategy=PaginationStrategy.SCROLL_FEED,
        item_selector="div.card",
        scroll_selector="div.feed",
    )
    limits = pagination_engine.PaginationLimits(
        max_steps=100, max_no_progress_steps=2, max_time_s=1000.0
    )
    controller = _LogFakeController(["a", "b", "b", "b"])
    async for _snapshot in pagination_engine.paginate(controller, plan, limits=limits):
        pass


class _LogFakeController:
    def __init__(self, signatures: Sequence[str]) -> None:
        self._sigs = list(signatures)
        self._i = 0

    async def dismiss_consent(self, selectors_: Sequence[str]) -> None:
        return None

    async def wait_ready(self, selector: str | None) -> None:
        return None

    async def stabilize(self, item_selector: str) -> None:
        return None

    async def observe(self, item_selector: str) -> pagination_engine.StepObservation:
        signature = self._sigs[min(self._i, len(self._sigs) - 1)]
        return pagination_engine.StepObservation(
            html="<html></html>", url="https://x/", count=1, signature=signature
        )

    async def is_present(self, selector: str) -> bool:
        return False

    async def scroll(self, selector: str) -> bool:
        self._i += 1
        return True

    async def click(self, selector: str) -> bool:
        self._i += 1
        return True


async def check_memory(env: Env) -> list[Result]:
    """§8: peak memory parsing a large feed stays within budget."""
    feed = _synthetic_feed(500)
    tracemalloc.start()
    for _ in range(3):
        parse_snapshot(feed)
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    peak_mb = peak / 1_000_000
    status = Status.PASS if peak_mb <= _MAX_MEMORY_MB else Status.WARN
    return [
        Result(
            "memory",
            "Memory usage (500-card parse)",
            status,
            f"peak {peak_mb:.1f} MB (budget {_MAX_MEMORY_MB:.0f} MB)",
            {"peak_mb": f"{peak_mb:.1f}"},
        )
    ]


async def check_performance(env: Env) -> list[Result]:
    """§2 offline: parser and collector throughput."""
    feed = _synthetic_feed(200)
    reps = 20
    start = time.perf_counter()
    for _ in range(reps):
        parse_snapshot(feed)
    elapsed = time.perf_counter() - start
    cards_per_sec = 200 * reps / elapsed
    ms_per_snapshot = elapsed / reps * 1_000

    collector_start = time.perf_counter()
    businesses, _ = await _run_scrape(
        _offline_scraper(FakeBrowser([[feed]]), env.settings),
        SearchQuery(category="x", location="y", max_results=1_000),
    )
    collector_elapsed = time.perf_counter() - collector_start
    biz_per_sec = len(businesses) / collector_elapsed if collector_elapsed else 0.0

    within = cards_per_sec >= _MIN_CARDS_PER_SEC and ms_per_snapshot <= _MAX_MS_PER_SNAPSHOT
    return [
        Result(
            "perf",
            "Performance benchmarks",
            Status.PASS if within else Status.WARN,
            f"parse {cards_per_sec:,.0f} cards/s, {ms_per_snapshot:.1f} ms/snapshot; "
            f"collector {biz_per_sec:,.0f} leads/s",
            {
                "cards_per_sec": f"{cards_per_sec:,.0f}",
                "ms_per_snapshot": f"{ms_per_snapshot:.1f}",
                "collector_leads_per_sec": f"{biz_per_sec:,.0f}",
            },
        )
    ]


async def check_lifecycle(env: Env) -> list[Result]:
    """§9: lazy launch, reuse, and clean stop."""
    if not env.chromium:
        return [_skip("lifecycle", "Browser lifecycle", "Chromium not installed")]
    browser = PlaywrightBrowser(env.settings)
    try:
        idle_before = browser.health_snapshot()["state"]
        url = _local_page(env, "life.html", "<html><body><h1>ok</h1></body></html>")
        await browser.fetch(url)
        running = browser.health_snapshot()["state"]
        await browser.fetch(url)  # reuse
        still_running = browser.health_snapshot()["state"]
    finally:
        await browser.stop()
    idle_after = browser.health_snapshot()["state"]
    ok = (
        idle_before == "idle"
        and running == "running"
        and still_running == "running"
        and idle_after == "idle"
    )
    return [
        Result(
            "lifecycle",
            "Browser lifecycle",
            Status.PASS if ok else Status.FAIL,
            f"idle->{running}->reuse->{idle_after}" if ok else "unexpected lifecycle states",
        )
    ]


async def check_stealth(env: Env) -> list[Result]:
    """§14: navigator.webdriver is hidden with stealth on."""
    if not env.chromium:
        return [_skip("stealth", "Stealth effectiveness", "Chromium not installed")]
    if not env.settings.scraping.stealth_enabled:
        return [_skip("stealth", "Stealth effectiveness", "stealth disabled in config")]
    browser = PlaywrightBrowser(env.settings)
    try:
        url = _local_page(
            env,
            "wd.html",
            "<html><body><div id='out'></div><script>"
            "document.getElementById('out').textContent='wd:'+String(navigator.webdriver);"
            "</script></body></html>",
        )
        html = await browser.fetch(url, wait_for_selector="#out")
    finally:
        await browser.stop()
    ok = "wd:undefined" in html
    return [
        Result(
            "stealth",
            "Stealth effectiveness",
            Status.PASS if ok else Status.FAIL,
            "navigator.webdriver is undefined" if ok else "webdriver flag was exposed",
        )
    ]


async def check_blocking(env: Env) -> list[Result]:
    """§13: a blocked category's request is aborted end-to-end."""
    if not env.chromium:
        return [_skip("blocking", "Resource-blocking effectiveness", "Chromium not installed")]
    if "image" not in env.settings.scraping.blocked_resource_types:
        return [
            _skip("blocking", "Resource-blocking effectiveness", "images not in blocked categories")
        ]
    browser = PlaywrightBrowser(env.settings)
    try:
        (env.workdir / "pixel.png").write_bytes(_PNG_1x1)
        url = _local_page(
            env,
            "img.html",
            "<html><body><img src='pixel.png' "
            "onload=\"document.body.setAttribute('data-img','load')\" "
            "onerror=\"document.body.setAttribute('data-img','error')\"></body></html>",
        )
        html = await browser.fetch(url, wait_for_selector="body[data-img]")
    finally:
        await browser.stop()
    ok = 'data-img="error"' in html  # the image request was aborted
    return [
        Result(
            "blocking",
            "Resource-blocking effectiveness",
            Status.PASS if ok else Status.FAIL,
            "the image request was blocked (onerror fired)" if ok else "the image was not blocked",
        )
    ]


async def check_live(env: Env) -> list[Result]:
    """§1/§2/§3 live: one real Google Maps query per configured term.

    Runs every ``--query`` in turn (politely spaced), measuring each end to end,
    and -- if ``--report`` was given -- writes a markdown validation report with
    the per-query table the sign-off records.
    """
    if not env.args.live:
        return [_skip("live", "Live validation", "pass --live to run (authorized use only)")]
    if not env.chromium:
        return [_skip("live", "Live validation", "Chromium not installed")]

    reports: list[LiveQueryReport] = []
    results: list[Result] = []
    for index, term in enumerate(env.args.queries):
        if index > 0:
            await asyncio.sleep(_LIVE_QUERY_DELAY_S)  # be gentle between live queries
        report = await _run_live_query(env, term)
        reports.append(report)
        results.append(_live_result(report))

    if env.args.report:
        _write_live_report(Path(env.args.report), reports, env)

    return results


async def _run_live_query(env: Env, term: str) -> LiveQueryReport:
    """Drive one real Google Maps search, measuring every reportable signal."""
    query = _parse_query(term, env.args.max_results)
    browser = PlaywrightBrowser(env.settings)
    scraper = GoogleMapsScraper(
        browser, fingerprint=_fingerprint(env.settings), retry_policy=RetryPolicy()
    )

    tracemalloc.start()
    start = time.perf_counter()
    with LogCapture(
        "app.modules.scraping.collector",
        "app.infrastructure.browser.consent",
        "app.infrastructure.browser.pagination",
        "app.modules.scraping.providers.google_maps.provider",
    ) as logs:
        try:
            businesses, exc = await _run_scrape(scraper, query)
        finally:
            await browser.stop()
    elapsed = time.perf_counter() - start
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    name_rate = _rate(businesses, "name")
    ref_rate = _rate(businesses, "source_ref")
    status, note = _classify_live(exc, len(businesses), name_rate, ref_rate)

    return LiveQueryReport(
        query=term,
        leads=len(businesses),
        duplicates_removed=_sum_int_field(logs.records, "Snapshot collected.", "duplicates"),
        unidentifiable=_sum_int_field(logs.records, "Snapshot collected.", "unidentifiable"),
        parser_failures=1 if isinstance(exc, ParseError) else 0,
        selector_failures=_selector_failures(exc, name_rate, ref_rate, has_leads=bool(businesses)),
        consent="dismissed"
        if _any_message(logs.records, "Dismissed a consent overlay.")
        else "none",
        captcha=_captcha_outcome(exc),
        retries=_count_prefixed(logs.records, "Retrying"),
        stop_reason=_last_str_field(logs.records, "Pagination stopped.", "reason") or "n/a",
        seconds=elapsed,
        peak_mb=peak / 1_000_000,
        name_rate=name_rate,
        source_ref_rate=ref_rate,
        status=status,
        note=note,
    )


def _classify_live(
    exc: Exception | None, leads: int, name_rate: float, source_ref_rate: float
) -> tuple[Status, str]:
    """Turn a live run's outcome into a status + a human note (see §1/§3/§5)."""
    if isinstance(exc, ParseError):
        return Status.FAIL, "stale selectors: feed loaded but no cards parsed (ParseError)"
    if isinstance(exc, CaptchaDetectedError):
        return Status.WARN, f"CAPTCHA wall after {leads} leads (expected; retry later)"
    if isinstance(exc, BlockedByTargetError):
        return Status.WARN, f"block wall after {leads} leads (expected; retry later)"
    if isinstance(exc, NoResultsError):
        return Status.WARN, "clean finish, no results for this query"
    if exc is not None:
        return Status.FAIL, f"unexpected error after retries: {type(exc).__name__}"
    if leads == 0:
        return Status.WARN, "clean finish but zero leads"
    if name_rate >= _LIVE_MIN_NAME_RATE and source_ref_rate >= _LIVE_MIN_SOURCE_REF_RATE:
        return Status.PASS, f"{leads} leads streamed, fields populated, clean finish"
    return Status.WARN, f"{leads} leads but degraded field population -- check selectors.py"


def _selector_failures(
    exc: Exception | None, name_rate: float, source_ref_rate: float, *, has_leads: bool
) -> int:
    """Count how many critical selectors look broken this run."""
    if isinstance(exc, ParseError):
        return 1  # a loaded feed that parsed to zero cards is a hard selector break
    if not has_leads:
        return 0
    return int(name_rate < _LIVE_MIN_NAME_RATE) + int(source_ref_rate < _LIVE_MIN_SOURCE_REF_RATE)


def _captcha_outcome(exc: Exception | None) -> str:
    if isinstance(exc, CaptchaDetectedError):
        return "captcha"
    if isinstance(exc, BlockedByTargetError):
        return "block"
    return "none"


def _live_result(report: LiveQueryReport) -> Result:
    return Result(
        "live",
        f"Live validation -- {report.query}",
        report.status,
        report.note,
        {
            "leads": str(report.leads),
            "duplicates_removed": str(report.duplicates_removed),
            "consent": report.consent,
            "captcha": report.captcha,
            "seconds": f"{report.seconds:.1f}",
            "peak_mb": f"{report.peak_mb:.1f}",
        },
    )


def _overall_status(reports: list[LiveQueryReport]) -> Status:
    statuses = {report.status for report in reports}
    if Status.FAIL in statuses:
        return Status.FAIL
    if Status.WARN in statuses:
        return Status.WARN
    return Status.PASS


def _write_live_report(path: Path, reports: list[LiveQueryReport], env: Env) -> None:
    """Write a self-contained markdown report of the live queries to ``path``."""
    lines = [
        "### Live validation results",
        "",
        f"- Queries: {len(reports)}  ·  max_results: {env.args.max_results}  "
        f"·  headless: {'no' if env.args.headful else 'yes'}",
        f"- Overall live verdict: **{_overall_status(reports).value}**",
        "",
        "| Query | Leads | Dups removed | Parser fails | Selector fails | "
        "Consent | CAPTCHA | Time (s) | Peak mem (MB) | Result |",
        "|---|---:|---:|---:|---:|---|---|---:|---:|---|",
    ]
    lines += [
        f"| {r.query} | {r.leads} | {r.duplicates_removed} | {r.parser_failures} | "
        f"{r.selector_failures} | {r.consent} | {r.captcha} | {r.seconds:.1f} | "
        f"{r.peak_mb:.1f} | {r.status.value} |"
        for r in reports
    ]
    lines += ["", "Per-query notes:"]
    lines += [
        f"- **{r.query}** — {r.note} "
        f"(name {r.name_rate:.0%}, source_ref {r.source_ref_rate:.0%}, "
        f"unidentifiable {r.unidentifiable}, retries {r.retries}, stop `{r.stop_reason}`)"
        for r in reports
    ]
    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rate(businesses: list[RawBusiness], attribute: str) -> float:
    if not businesses:
        return 0.0
    return sum(1 for b in businesses if getattr(b, attribute) is not None) / len(businesses)


def _sum_int_field(records: list[logging.LogRecord], message: str, field_name: str) -> int:
    return sum(int(getattr(r, field_name, 0)) for r in records if r.getMessage() == message)


def _any_message(records: list[logging.LogRecord], message: str) -> bool:
    return any(r.getMessage() == message for r in records)


def _count_prefixed(records: list[logging.LogRecord], prefix: str) -> int:
    return sum(1 for r in records if r.getMessage().startswith(prefix))


def _last_str_field(records: list[logging.LogRecord], message: str, field_name: str) -> str | None:
    values = [
        str(getattr(r, field_name))
        for r in records
        if r.getMessage() == message and hasattr(r, field_name)
    ]
    return values[-1] if values else None


def _skip(area: str, title: str, why: str) -> Result:
    return Result(area, title, Status.SKIP, why)


def _local_page(env: Env, name: str, html: str) -> str:
    path = env.workdir / name
    path.write_text(html, encoding="utf-8")
    return path.as_uri()


def _parse_query(text: str, max_results: int) -> SearchQuery:
    category, _, location = text.partition(" in ")
    if not location:
        category, location = text, "India"
    return SearchQuery(
        category=category.strip(), location=location.strip(), max_results=max_results
    )


# ---------------------------------------------------------------------------
# Registry + runner
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Check:
    area: str
    run: Callable[[Env], Awaitable[list[Result]]]


_CHECKS: tuple[Check, ...] = (
    Check("selectors", check_selectors),
    Check("failures", check_failures),
    Check("captcha", check_captcha),
    Check("empty", check_empty),
    Check("duplicates", check_duplicates),
    Check("retry", check_retry),
    Check("partial", check_partial),
    Check("logging", check_logging),
    Check("memory", check_memory),
    Check("perf", check_performance),
    Check("lifecycle", check_lifecycle),
    Check("stealth", check_stealth),
    Check("blocking", check_blocking),
    Check("live", check_live),
)

# Areas whose FAIL blocks Module 6 (perf/memory/live are WARN-tolerant).
_CORRECTNESS_AREAS = frozenset(
    {
        "selectors",
        "failures",
        "captcha",
        "empty",
        "duplicates",
        "retry",
        "partial",
        "logging",
        "lifecycle",
        "stealth",
        "blocking",
    }
)

_SYMBOL = {
    Status.PASS: "[PASS]",
    Status.FAIL: "[FAIL]",
    Status.WARN: "[WARN]",
    Status.SKIP: "[SKIP]",
}


async def _safe(check: Check, env: Env) -> list[Result]:
    try:
        return await check.run(env)
    except Exception as exc:  # a crashing check is itself a reportable failure
        return [Result(check.area, check.area, Status.FAIL, f"check crashed: {exc!r}")]


async def _run(args: Args, chromium: bool) -> int:
    reset_settings_cache()
    settings = Settings()  # type: ignore[call-arg]

    with TemporaryDirectory(prefix="lg-validate-") as tmp:
        env = Env(
            settings=settings,
            fixtures=_fixtures_dir(),
            workdir=Path(tmp),
            args=args,
            chromium=chromium,
        )
        selected = [c for c in _CHECKS if not args.only or c.area in args.only]

        print(
            f"\n  Scraping-framework validation  (live={'on' if args.live else 'off'}, "
            f"chromium={'yes' if chromium else 'no'})\n"
        )
        results: list[Result] = []
        for check in selected:
            for result in await _safe(check, env):
                results.append(result)
                print(f"  {_SYMBOL[result.status]}  {result.title}")
                print(f"          {result.detail}")
                if args.verbose and result.metrics:
                    for key, value in result.metrics.items():
                        print(f"            - {key}: {value}")

    return _report(results)


def _report(results: list[Result]) -> int:
    counts = {status: sum(1 for r in results if r.status is status) for status in Status}
    blocking_fail = [r for r in results if r.status is Status.FAIL and r.area in _CORRECTNESS_AREAS]
    skipped_correctness = [
        r for r in results if r.status is Status.SKIP and r.area in _CORRECTNESS_AREAS
    ]

    print(
        f"\n  Summary: {counts[Status.PASS]} pass, {counts[Status.FAIL]} fail, "
        f"{counts[Status.WARN]} warn, {counts[Status.SKIP]} skip"
    )
    if blocking_fail:
        print("\n  GATE: NOT READY for Module 6 -- correctness failures:")
        for result in blocking_fail:
            print(f"        - {result.title}: {result.detail}")
    else:
        print("\n  GATE: offline correctness READY for Module 6.")
        if skipped_correctness:
            names = ", ".join(sorted({r.area for r in skipped_correctness}))
            print(f"        (note: skipped correctness checks need attention: {names})")
        print("        Still required: run `--live` once and confirm the plan's M5/M6 sign-off.")
    print()
    return 1 if blocking_fail else 0


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
    except Exception:  # any failure means "treat browser checks as unavailable"
        return False
    return executable.exists()


def _fixtures_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "google_maps"


def _parse_args(argv: Sequence[str] | None = None) -> Args:
    parser = argparse.ArgumentParser(description="Validate the Google Maps scraping framework.")
    parser.add_argument("--live", action="store_true", help="run real Google Maps queries")
    parser.add_argument("--headful", action="store_true", help="show the browser window (live)")
    parser.add_argument(
        "--query",
        action="append",
        dest="queries",
        default=None,
        help="live search term; repeat --query to validate several categories",
    )
    parser.add_argument("--max-results", type=int, default=40, help="live result cap")
    parser.add_argument("--only", default="", help="comma-separated area keys to run")
    parser.add_argument("--report", default="", help="path to write a markdown live report")
    parser.add_argument("--verbose", action="store_true", help="print per-check metrics")
    namespace = parser.parse_args(argv)
    only = tuple(part.strip() for part in str(namespace.only).split(",") if part.strip())
    raw_queries = namespace.queries or [_DEFAULT_LIVE_QUERY]
    queries = tuple(str(term).strip() for term in raw_queries if str(term).strip())
    return Args(
        live=bool(namespace.live),
        headful=bool(namespace.headful),
        queries=queries or (_DEFAULT_LIVE_QUERY,),
        max_results=int(namespace.max_results),
        only=only,
        verbose=bool(namespace.verbose),
        report=str(namespace.report),
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.headful:
        os.environ["LG_SCRAPING__HEADLESS"] = "false"
    # Keep the console to our own report; app logs are captured where a check
    # needs them. Probe Chromium here, before the event loop -- Playwright's sync
    # API cannot run inside a running asyncio loop.
    logging.getLogger("app").setLevel(logging.ERROR)
    chromium = _chromium_available()
    return asyncio.run(_run(args, chromium))


if __name__ == "__main__":
    raise SystemExit(main())
