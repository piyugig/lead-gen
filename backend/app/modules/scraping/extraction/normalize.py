"""Value-level normalization -- a reusable, provider-agnostic library.

The generic `html_extractor` reads *raw* strings off a page; this module turns
those raw strings into clean values. It is deliberately the shared, reusable
half of extraction, built to serve every current and future provider -- Google
Maps today, and business websites, JustDial, IndiaMART, Yellow Pages and company
directories later -- without a single line of provider-specific code.

Two design rules keep it reusable:

1. **Named, not embedded.** A `FieldSpec` names a transform as a *string*
   (``"digits"``, ``"clean_url"``); this module resolves that name to a pure
   function. The field map stays declarative data, and the same transform is
   shared by every provider that names it.

2. **Provider-agnostic only.** Every transform here is a general text or URL
   operation that any directory-style source needs: collapse whitespace, pull
   the digits out of a phone-ish string, read a rating number, absolutize and
   de-track a URL. Nothing here knows what "Google Maps" is. A transform that is
   genuinely specific to one source does **not** belong here -- it lives in that
   provider's parser, applied as a local quirk, so this library never accretes
   per-provider special cases.

A transform is a pure ``(value, context) -> cleaned | None`` function. The
`NormalizationContext` carries the little state a stateless string cannot supply
on its own -- currently just the page's base URL, needed to absolutize a
relative link. Everything is total and side-effect-free, so the whole layer is
trivially unit-testable without a browser.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from app.modules.scraping.extraction.field_map import FieldMap

_WHITESPACE = re.compile(r"\s+")
_NON_DIGITS = re.compile(r"\D")
# The first integer token, tolerating thousands separators ("1,234" -> "1234").
_INTEGER = re.compile(r"\d[\d,]*")
# The first decimal (or integer) number, e.g. "4.5" out of "4.5 stars (128)".
_DECIMAL = re.compile(r"\d+(?:\.\d+)?")

# Query parameters that only track a click and never identify a resource. Any
# provider's outbound links may carry these; stripping them canonicalises a URL
# so two links to the same page deduplicate. Prefix matches (``utm_*``) and
# exact matches are both handled.
_TRACKING_PREFIXES: tuple[str, ...] = ("utm_",)
_TRACKING_PARAMS: frozenset[str] = frozenset(
    {
        "gclid",
        "gclsrc",
        "dclid",
        "fbclid",
        "msclkid",
        "yclid",
        "twclid",
        "ttclid",
        "igshid",
        "mc_eid",
        "mc_cid",
        "scid",
        "wickedid",
        "_ga",
        "_gl",
        "ref",
        "ref_src",
    }
)


@dataclass(frozen=True, slots=True)
class NormalizationContext:
    """The out-of-band state a value-level transform may need.

    Attributes:
        base_url: The absolute URL of the page a value was scraped from, used to
            resolve a relative link (``/place/abc`` -> ``https://host/place/abc``).
            ``None`` when the caller has no base, in which case URL transforms
            leave an already-relative value untouched rather than guessing.
    """

    base_url: str | None = None


type Transform = Callable[[str, NormalizationContext], str | None]

_DEFAULT_CONTEXT = NormalizationContext()


def _whitespace(value: str, _context: NormalizationContext) -> str | None:
    """Trim, and collapse internal runs of whitespace to single spaces."""
    collapsed = _WHITESPACE.sub(" ", value).strip()
    return collapsed or None


def _lowercase(value: str, _context: NormalizationContext) -> str | None:
    """Lower-case and trim -- e.g. to canonicalise a category label."""
    lowered = value.strip().lower()
    return lowered or None


def _digits(value: str, _context: NormalizationContext) -> str | None:
    """Keep only the digit characters (every separator and symbol dropped)."""
    digits = _NON_DIGITS.sub("", value)
    return digits or None


def _integer(value: str, _context: NormalizationContext) -> str | None:
    """The first integer in the text, thousands separators removed.

    ``"1,234 reviews"`` -> ``"1234"``; ``"(128)"`` -> ``"128"``. Ideal for a
    review count, where the surrounding label is noise.
    """
    match = _INTEGER.search(value)
    if match is None:
        return None
    digits = match.group().replace(",", "")
    return digits or None


def _decimal(value: str, _context: NormalizationContext) -> str | None:
    """The first decimal (or integer) number in the text.

    ``"4.5 stars"`` -> ``"4.5"``. A rating is the archetypal use, but nothing
    here is rating-specific -- it reads any leading number.
    """
    match = _DECIMAL.search(value)
    return match.group() if match else None


def _absolute_url(value: str, context: NormalizationContext) -> str | None:
    """Resolve a possibly-relative URL against the context base; drop fragment.

    With a `NormalizationContext.base_url`, a relative link is made absolute;
    without one, an already-relative value is returned unchanged (never guessed).
    The fragment (``#section``) is always dropped -- it never changes which
    resource the URL identifies.
    """
    raw = value.strip()
    if not raw:
        return None
    joined = urljoin(context.base_url, raw) if context.base_url else raw
    return _drop_fragment(joined)


def _strip_tracking_params(value: str, _context: NormalizationContext) -> str | None:
    """Remove tracking query parameters (``utm_*``, ``gclid``, ...); drop fragment.

    Order of the surviving parameters is preserved, so the result is stable.
    """
    raw = value.strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    kept = [(key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True) if _keep(key)]
    query = urlencode(kept)
    cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    return cleaned or None


def _clean_url(value: str, context: NormalizationContext) -> str | None:
    """Absolutize *and* de-track a URL -- the canonical-link convenience.

    A `FieldSpec` names a single transform, so this composes the two URL steps
    a link field almost always wants together into one name.
    """
    absolute = _absolute_url(value, context)
    if absolute is None:
        return None
    return _strip_tracking_params(absolute, context)


def _drop_fragment(url: str) -> str | None:
    parts = urlsplit(url)
    cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    return cleaned or None


def _keep(param_key: str) -> bool:
    low = param_key.lower()
    return low not in _TRACKING_PARAMS and not low.startswith(_TRACKING_PREFIXES)


# The registry: transform name -> pure function. This is the whole vocabulary a
# provider's `selectors.py` may draw on. Adding a genuinely generic transform is
# a one-line addition here; a provider-specific transform belongs in that
# provider, not in this table.
_TRANSFORMS: dict[str, Transform] = {
    "whitespace": _whitespace,
    "lowercase": _lowercase,
    "digits": _digits,
    "integer": _integer,
    "decimal": _decimal,
    "absolute_url": _absolute_url,
    "strip_tracking_params": _strip_tracking_params,
    "clean_url": _clean_url,
}

# The available transform names, exposed so a provider or test can validate a
# field map against the vocabulary up front.
TRANSFORM_NAMES: frozenset[str] = frozenset(_TRANSFORMS)


class UnknownTransformError(ValueError):
    """A field map named a normalization transform this library does not define.

    Almost always a typo in a provider's `selectors.py`; raised loudly so it is
    caught the moment the field map is used (or validated), not silently ignored.
    """

    def __init__(self, names: str | list[str] | tuple[str, ...]) -> None:
        self.names: tuple[str, ...] = (names,) if isinstance(names, str) else tuple(names)
        named = ", ".join(repr(name) for name in self.names)
        available = ", ".join(sorted(TRANSFORM_NAMES))
        super().__init__(f"Unknown normalization transform(s): {named}. Available: {available}.")


def normalize_value(
    value: str | None,
    transform: str | None,
    *,
    context: NormalizationContext = _DEFAULT_CONTEXT,
) -> str | None:
    """Apply one named transform to one value.

    A ``None`` value passes straight through (a missing field stays missing), and
    a ``None`` transform is the identity (the field wanted no normalization).

    Raises:
        UnknownTransformError: if `transform` names no registered transform.
    """
    if value is None:
        return None
    if transform is None:
        return value
    function = _TRANSFORMS.get(transform)
    if function is None:
        raise UnknownTransformError(transform)
    return function(value, context)


def apply_field_transforms(
    record: Mapping[str, str | None],
    field_map: FieldMap,
    *,
    context: NormalizationContext = _DEFAULT_CONTEXT,
) -> dict[str, str | None]:
    """Return a copy of `record` with each field's named transform applied.

    Fields whose spec names no transform, and fields absent from the record, are
    passed through unchanged. This is the bridge from the extractor's raw dicts
    to clean values, called by a provider's parser before it builds records.

    Raises:
        UnknownTransformError: if any applied field names an unknown transform.
    """
    result: dict[str, str | None] = dict(record)
    for spec in field_map:
        if spec.transform is None or spec.field not in result:
            continue
        result[spec.field] = normalize_value(result[spec.field], spec.transform, context=context)
    return result


def validate_transforms(field_map: FieldMap) -> None:
    """Fail fast if a field map references any unknown transform.

    Intended to be called once, when a provider's selectors are loaded, so a
    stale transform name surfaces immediately instead of mid-scrape.

    Raises:
        UnknownTransformError: listing every unknown name found.
    """
    unknown = sorted(
        {
            spec.transform
            for spec in field_map
            if spec.transform is not None and spec.transform not in _TRANSFORMS
        }
    )
    if unknown:
        raise UnknownTransformError(unknown)
