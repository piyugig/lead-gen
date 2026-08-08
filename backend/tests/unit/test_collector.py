"""Tests for the `ResultCollector`.

The collector is exercised with a fake snapshot source (an async generator) and a
fake parse function, so no browser is involved. These pin the four behaviours the
providers rely on: fingerprint dedup, the `max_results` cap with prompt teardown,
skipping unidentifiable records, and -- crucially -- that a mid-stream CAPTCHA
still leaves every record found before it with the consumer (PARTIAL semantics).
"""

from __future__ import annotations

import functools
from collections.abc import AsyncIterator, Callable

import pytest

from app.core.exceptions import CaptchaDetectedError, ParseError
from app.domain.entities import RawBusiness
from app.domain.enums import SourceType
from app.domain.navigation import PageSnapshot
from app.modules.scraping.collector import ResultCollector
from app.modules.scraping.deduplicator import fingerprint_for

pytestmark = pytest.mark.unit

# The real fingerprint strategy, bound to a region, so dedup here matches the
# repository's dedup exactly.
_fingerprint = functools.partial(fingerprint_for, default_country_code="91")


def _biz(
    name: str = "Biz",
    *,
    source_ref: str | None = None,
    raw_phone: str | None = None,
    address: str | None = None,
    city: str | None = None,
) -> RawBusiness:
    return RawBusiness(
        source=SourceType.GOOGLE_MAPS,
        name=name,
        source_ref=source_ref,
        raw_phone=raw_phone,
        address=address,
        city=city,
    )


def _snapshot(key: str, step: int = 0) -> PageSnapshot:
    # `html` doubles as the lookup key for the fake parser below.
    return PageSnapshot(html=key, url="https://maps.example.com/search", step=step)


def _parser(
    mapping: dict[str, list[RawBusiness] | Exception],
    *,
    calls: list[str] | None = None,
) -> Callable[[str], list[RawBusiness]]:
    """A fake parse function: snapshot HTML -> records, keyed by the html string."""

    def parse(html: str) -> list[RawBusiness]:
        if calls is not None:
            calls.append(html)
        result = mapping[html]
        if isinstance(result, Exception):
            raise result
        return list(result)

    return parse


def _source(
    snapshots: list[PageSnapshot],
    *,
    on_close: Callable[[], None] | None = None,
    raise_captcha_after: int | None = None,
) -> AsyncIterator[PageSnapshot]:
    """An async generator of snapshots, optionally erroring or noting closure."""

    async def gen() -> AsyncIterator[PageSnapshot]:
        try:
            for index, snapshot in enumerate(snapshots):
                yield snapshot
                if raise_captcha_after is not None and index == raise_captcha_after:
                    raise CaptchaDetectedError(details={"provider": "fake"})
        finally:
            if on_close is not None:
                on_close()

    return gen()


async def _drain(stream: AsyncIterator[RawBusiness]) -> list[RawBusiness]:
    return [business async for business in stream]


class TestDeduplication:
    async def test_records_are_deduplicated_across_snapshots(self) -> None:
        a, b, c = _biz(source_ref="a"), _biz(source_ref="b"), _biz(source_ref="c")
        parse = _parser({"p1": [a, b], "p2": [b, c]})  # 'b' appears twice
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        results = await _drain(
            collector.collect(_source([_snapshot("p1"), _snapshot("p2")]), limit=10)
        )

        assert [r.source_ref for r in results] == ["a", "b", "c"]
        assert collector.count == 3

    async def test_duplicate_within_one_snapshot_is_collapsed(self) -> None:
        dup = _biz(source_ref="x")
        parse = _parser({"p": [dup, dup]})
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        results = await _drain(collector.collect(_source([_snapshot("p")]), limit=10))

        assert len(results) == 1


class TestLimit:
    async def test_stops_at_the_limit_and_leaves_later_snapshots_unparsed(self) -> None:
        calls: list[str] = []
        page_one = [_biz(source_ref=str(n)) for n in range(5)]
        parse = _parser({"p1": page_one, "p2": [_biz(source_ref="late")]}, calls=calls)
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        results = await _drain(
            collector.collect(_source([_snapshot("p1"), _snapshot("p2")]), limit=2)
        )

        assert [r.source_ref for r in results] == ["0", "1"]
        assert collector.count == 2
        assert calls == ["p1"]  # the second snapshot was never parsed

    async def test_reaching_the_limit_closes_the_snapshot_source(self) -> None:
        closed = {"value": False}
        parse = _parser({"p": [_biz(source_ref="a"), _biz(source_ref="b")]})
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        source = _source([_snapshot("p")], on_close=lambda: closed.__setitem__("value", True))
        await _drain(collector.collect(source, limit=1))

        assert closed["value"] is True

    async def test_a_non_positive_limit_is_rejected(self) -> None:
        collector = ResultCollector(_parser({}), fingerprint=_fingerprint)
        with pytest.raises(ValueError, match="limit must be at least 1"):
            await _drain(collector.collect(_source([]), limit=0))


class TestUnidentifiableRecords:
    async def test_a_record_with_no_identity_is_skipped_not_fatal(self) -> None:
        good = _biz(name="Acme", source_ref="ok")
        unidentifiable = _biz(name="")  # no id, no phone, blank name/address/city
        parse = _parser({"p": [unidentifiable, good]})
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        results = await _drain(collector.collect(_source([_snapshot("p")]), limit=10))

        assert [r.name for r in results] == ["Acme"]


class TestErrorPropagation:
    async def test_parse_error_propagates(self) -> None:
        parse = _parser({"p": ParseError(details={"provider": "fake"})})
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        with pytest.raises(ParseError):
            await _drain(collector.collect(_source([_snapshot("p")]), limit=10))

    async def test_a_mid_stream_captcha_keeps_records_yielded_before_it(self) -> None:
        a, b = _biz(source_ref="a"), _biz(source_ref="b")
        parse = _parser({"p": [a, b]})
        collector = ResultCollector(parse, fingerprint=_fingerprint)

        collected: list[RawBusiness] = []
        with pytest.raises(CaptchaDetectedError):
            async for business in collector.collect(
                _source([_snapshot("p")], raise_captcha_after=0), limit=10
            ):
                collected.append(business)

        # The CAPTCHA interrupted the source, but both records found before it
        # are already in hand -- exactly the PARTIAL-results guarantee.
        assert [r.source_ref for r in collected] == ["a", "b"]
        assert collector.count == 2
