"""The generic, provider-agnostic HTML record extractor.

Given a rendered HTML snapshot, a CSS selector that matches each repeating
result "card", and a `FieldMap`, this produces one plain dict per card. It owns
the *robustness* that keeps scraping alive across small markup changes, so no
provider has to reimplement it:

* **Selector priority ladder** -- each field's candidate selectors are tried in
  order until one yields a value.
* **`nth-child` degradation** -- a selector ending in ``:nth-child(k)`` is
  automatically retried with that constraint stripped, recovering when a site
  reorders or inserts an element.
* **`href` climb** -- reading ``href`` off a non-anchor element climbs to the
  nearest ancestor ``<a>``.
* **Whitespace collapse** -- text values are trimmed and internal runs of
  whitespace collapsed to single spaces.

It returns **raw string values** (or ``None``). It does *not* apply the field's
named `transform` (that is `normalize.py`, invoked by the provider parser), and
it knows nothing about `RawBusiness`, leads, or any specific provider. Its output
is a list of dicts; turning those into domain objects is the parser's job.

selectolax (Lexbor) is used for parsing: it is fast, and it is wrapped entirely
behind this module's fully-typed `extract_records`, so its lack of type stubs
does not leak outward.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from selectolax.parser import HTMLParser, Node

from app.modules.scraping.extraction.field_map import TEXT, FieldMap, FieldSpec

_WHITESPACE = re.compile(r"\s+")
# Matches a single trailing ``:nth-child(<n>)`` (optionally with surrounding
# space), so it can be stripped to loosen an over-specific selector.
_TRAILING_NTH_CHILD = re.compile(r"\s*:nth-child\(\s*\d+\s*\)\s*$")


def element_present(html: str, selector: str) -> bool:
    """Whether any element matching `selector` exists in `html`.

    A small, provider-agnostic companion to `extract_records`: a parser uses it to
    tell "the container loaded but held no items" (a stale-selector signal) apart
    from "the container is not here" (a partial page), without importing
    selectolax itself -- the parser stays free of the HTML backend.
    """
    return HTMLParser(html).css_first(selector) is not None


def element_attribute(html: str, selector: str, attribute: str) -> str | None:
    """Read one attribute (or text, via `TEXT`) off the first matching element.

    The single-subject companion to `extract_records`, for a page built around one
    entity rather than a repeating list -- a Google Maps place *detail* page. Reuses
    the same value reading (whitespace collapse, `href` anchor-climb) and returns
    None when the element or attribute is absent. Provider-agnostic; keeps
    selectolax behind this module so the parser stays free of the HTML backend.
    """
    node = HTMLParser(html).css_first(selector)
    if node is None:
        return None
    return _read_value(node, attribute)


def extract_records(
    html: str,
    *,
    record_selector: str,
    field_map: FieldMap,
) -> list[dict[str, str | None]]:
    """Extract one record dict per element matching `record_selector`.

    Args:
        html: A rendered HTML snapshot.
        record_selector: CSS selector matching each repeating result card.
        field_map: The fields to read from each card.

    Returns:
        A list with one ``{field_name: value|None}`` dict per matched card, in
        document order. An empty list means the record selector matched nothing
        -- which the caller (the provider parser) interprets: on an otherwise
        loaded page, that is the "selectors are stale" signal.
    """
    tree = HTMLParser(html)
    return [_extract_record(node, field_map) for node in tree.css(record_selector)]


def _extract_record(record: Node, field_map: FieldMap) -> dict[str, str | None]:
    return {spec.field: _resolve_field(record, spec) for spec in field_map}


def _resolve_field(record: Node, spec: FieldSpec) -> str | None:
    """Return the first non-empty value across a field's selector ladder."""
    for selector in _candidate_selectors(spec.selectors):
        match = record.css_first(selector)
        if match is None:
            continue
        value = _read_value(match, spec.attribute)
        if value:
            return value
    return None


def _candidate_selectors(selectors: tuple[str, ...]) -> Iterator[str]:
    """Yield each selector, followed by its `nth-child`-degraded form if any.

    De-duplicates so a selector without an ``nth-child`` is not tried twice.
    """
    seen: set[str] = set()
    for selector in selectors:
        for candidate in (selector, _degrade_nth_child(selector)):
            if candidate and candidate not in seen:
                seen.add(candidate)
                yield candidate


def _degrade_nth_child(selector: str) -> str | None:
    """Strip a single trailing ``:nth-child(k)``; return None if there is none."""
    degraded = _TRAILING_NTH_CHILD.sub("", selector).strip()
    if degraded and degraded != selector.strip():
        return degraded
    return None


def _read_value(node: Node, attribute: str) -> str | None:
    """Read text or an attribute off a node, with `href` anchor-climb."""
    if attribute == TEXT:
        return _clean(node.text(strip=True))

    raw = node.attributes.get(attribute)
    if raw is None and attribute == "href":
        anchor = _closest_anchor(node)
        if anchor is not None:
            raw = anchor.attributes.get("href")
    return _clean(raw)


def _closest_anchor(node: Node) -> Node | None:
    """The node itself or its nearest ancestor that is an ``<a>``, else None."""
    current: Node | None = node
    while current is not None:
        if current.tag == "a":
            return current
        current = current.parent
    return None


def _clean(value: str | None) -> str | None:
    """Trim and collapse internal whitespace; empty becomes None."""
    if value is None:
        return None
    collapsed = _WHITESPACE.sub(" ", value).strip()
    return collapsed or None
