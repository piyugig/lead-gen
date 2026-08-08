"""Turn one rendered Google Maps snapshot into `RawBusiness` records.

Pure and browser-free: `parse_snapshot(html) -> list[RawBusiness]`. It uses the
shared generic extractor for the mechanical work (selector ladders, `nth-child`
degradation, whitespace, transforms) and adds only the handful of **Google-Maps
quirks** a generic extractor cannot know:

* deriving the stable `source_ref` from the place link's feature id,
* splitting Google's "category · address" line,
* coercing "4.6" / "(128)" into a rating float and a review-count int,
* telling an empty search from stale selectors from an anti-bot wall.

Everything Google-specific lives here and in `selectors.py`; the shared modules it
calls stay provider-agnostic. Because it is a pure `str -> list[RawBusiness]`, it
is tested entirely against saved fixture HTML, with no browser.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from app.core.exceptions import ParseError
from app.core.logging_config import get_logger
from app.domain.entities import RawBusiness
from app.domain.enums import SourceType
from app.modules.scraping.extraction import (
    NormalizationContext,
    apply_field_transforms,
    element_attribute,
    element_present,
    extract_records,
    normalize_value,
)
from app.modules.scraping.providers.google_maps import selectors

logger = get_logger(__name__)

# The normalization context: Google's links are absolute, but a base lets the
# `clean_url` transform absolutize a relative one defensively.
_CONTEXT = NormalizationContext(base_url=selectors.GOOGLE_MAPS_ORIGIN)

# Google's stable place id lives in the link's data blob as `!1s<id>` where the
# id is a `0x..:0x..` hex pair; capture up to the next `!` delimiter.
_SOURCE_REF = re.compile(r"!1s([^!]+)")

# The separators Google uses between category and address (middle dot / dot
# operator), tolerating surrounding spaces.
_CATEGORY_ADDRESS_SPLIT = re.compile(r"\s*[·⋅]\s*")

# Google renders small badges (wheelchair access and friends) with an icon font,
# so the glyph arrives in the text as a Unicode private-use codepoint sitting in
# its own segment of the info line:
#
#     "Dental clinic \u00b7 \ue934 \u00b7 169-170, Akshardham Mandir Rd"
#
# The codepoint means nothing without Google's font, and left in place it becomes
# the first thing in the address. Stripping it before the split also empties the
# icon-only segment, so that segment drops out instead of shifting the address.
# 6 of the 22 cards in a captured live response carried one.
_ICON_GLYPH = re.compile("[\ue000-\uf8ff]")


# A sponsored card points its "Website" button at Google's ad click-through
# redirector instead of the business:
#
#     https://www.google.com/aclk?sa=L&ai=...&sig=...&gclid=...
#
# Two reasons this must not survive as the lead's website. Fetching one is a
# *billable ad click* against the advertiser, so enrichment must never follow it;
# and even setting that aside it strands enrichment on a Google interstitial, so
# the lead is marked enriched having learnt nothing. Some redirector variants do
# carry the real destination (`adurl` on ads, `q`/`url` on the generic wrapper),
# and those are unwrapped; the Maps ones observed carry no destination at all, so
# they resolve to "no website" -- which is the truth, the card never showed one.
_GOOGLE_REDIRECT_HOST = re.compile(
    r"(?:^|\.)(?:google(?:\.[a-z]{2,3}){1,2}|googleadservices\.com)$", re.IGNORECASE
)
_REDIRECT_PATHS = ("/aclk", "/pagead/aclk", "/url")
_DESTINATION_PARAMS = ("adurl", "q", "url")


def parse_snapshot(html: str) -> list[RawBusiness]:
    """Parse one snapshot's HTML into the businesses it shows.

    Returns an empty list for a genuinely empty search, a consent page, or an
    anti-bot wall (the provider's snapshot guard raises for the last). Raises
    `ParseError` only for the "selectors are stale" case: the results feed is
    present but no card matched and there is no other explanation.
    """
    records = extract_records(
        html, record_selector=selectors.RESULT_CARD, field_map=selectors.FIELD_MAP
    )
    if records:
        return _build_businesses(records)

    lowered = html.lower()
    if _contains_any(lowered, selectors.NO_RESULTS_SIGNATURES):
        return []  # a real empty search -- COMPLETED-empty, not a failure
    if _contains_any(lowered, selectors.CAPTCHA_SIGNATURES + selectors.BLOCK_SIGNATURES):
        return []  # the provider's guard raises the right CAPTCHA/block error
    if element_present(html, selectors.RESULTS_FEED):
        raise ParseError(
            "The Google Maps results feed is present but no result cards matched. "
            "The card selector is likely stale -- update selectors.py.",
            details={"record_selector": selectors.RESULT_CARD},
        )
    return []  # the feed has not rendered yet (an early/partial snapshot)


def detect_block(html: str) -> str | None:
    """Classify an anti-bot wall from Google-specific signatures.

    Returns ``"captcha"`` for an interstitial bot check, ``"block"`` for an
    outright refusal, or ``None`` if the page is normal. The provider maps these
    onto `CaptchaDetectedError` / `BlockedByTargetError`.
    """
    lowered = html.lower()
    if _contains_any(lowered, selectors.CAPTCHA_SIGNATURES):
        return "captcha"
    if _contains_any(lowered, selectors.BLOCK_SIGNATURES):
        return "block"
    return None


def _build_businesses(records: list[dict[str, str | None]]) -> list[RawBusiness]:
    businesses: list[RawBusiness] = []
    for record in records:
        normalized = apply_field_transforms(record, selectors.FIELD_MAP, context=_CONTEXT)
        business = _to_business(normalized)
        if business is None:
            logger.debug("Skipping a Google Maps card with no usable name.")
            continue
        businesses.append(business)
    return businesses


def _to_business(record: dict[str, str | None]) -> RawBusiness | None:
    """Map one normalized record dict to a `RawBusiness`, applying Maps quirks."""
    name = record.get("name") or record.get("name_aria")
    if not name:
        return None  # a card with no name cannot become a lead

    category, address = _split_category_address(record.get("category_address"))
    # Keep the place link so the provider can open the detail page later to fill a
    # phone the list card did not show (I1). The source_ref is derived from it, but
    # the full URL is what a detail fetch needs, so it is retained in `extra`.
    place_url = record.get("place_url")
    extra = {"place_url": place_url} if place_url else {}
    return RawBusiness(
        source=SourceType.GOOGLE_MAPS,
        name=name,
        source_ref=_extract_source_ref(place_url),
        category=category,
        raw_phone=record.get("raw_phone"),
        raw_website=_resolve_website(record.get("raw_website")),
        address=address,
        rating=_to_float(record.get("rating")),
        reviews_count=_to_int(record.get("reviews")),
        extra=extra,
    )


@dataclass(frozen=True, slots=True)
class DetailFields:
    """The fields a place detail page can add to a lead. All optional."""

    phone: str | None = None
    website: str | None = None
    address: str | None = None


def parse_detail(html: str) -> DetailFields:
    """Extract phone/website/address from a Google Maps place detail page.

    Browser-free and non-raising: any field Google did not render comes back None,
    so a stale detail selector degrades to "learnt nothing", never an error. Reads
    the stable `data-item-id`-keyed elements rather than localised visible labels.
    """
    phone_id = element_attribute(html, selectors.DETAIL_PHONE_SELECTOR, selectors.DETAIL_PHONE_ATTR)
    website = _resolve_website(element_attribute(html, selectors.DETAIL_WEBSITE_SELECTOR, "href"))
    address_label = element_attribute(
        html, selectors.DETAIL_ADDRESS_SELECTOR, selectors.DETAIL_ADDRESS_ATTR
    )
    return DetailFields(
        phone=_strip_prefix(phone_id, selectors.DETAIL_PHONE_PREFIX),
        website=website,
        address=_strip_prefix(address_label, selectors.DETAIL_ADDRESS_PREFIX),
    )


def _strip_prefix(value: str | None, prefix: str) -> str | None:
    if not value:
        return None
    trimmed = value[len(prefix) :] if value.startswith(prefix) else value
    return trimmed.strip() or None


def _resolve_website(raw: str | None) -> str | None:
    """Return the business's own site, never a Google ad redirector.

    Unwraps the destination when the redirector carries one, and yields None when
    it does not, so enrichment neither follows an ad click nor wastes a fetch.
    A normal URL is returned untouched.
    """
    if not raw:
        return None

    parts = urlsplit(raw)
    host = parts.hostname or ""
    is_redirect = bool(_GOOGLE_REDIRECT_HOST.search(host)) and parts.path.startswith(
        _REDIRECT_PATHS
    )
    if not is_redirect:
        return raw

    params = parse_qs(parts.query)
    for key in _DESTINATION_PARAMS:
        for candidate in params.get(key, ()):
            if candidate.startswith(("http://", "https://")):
                # The destination arrives raw, so give it the same de-tracking a
                # directly-linked website gets.
                return normalize_value(candidate, "clean_url", context=_CONTEXT)

    logger.debug("Dropped a Google ad redirector standing in for a website.")
    return None


def _extract_source_ref(place_url: str | None) -> str | None:
    if not place_url:
        return None
    match = _SOURCE_REF.search(place_url)
    return match.group(1) if match else None


def _split_category_address(value: str | None) -> tuple[str | None, str | None]:
    """Split "Dental clinic · MI Road" into (category, address).

    With no separator the single value is taken as the category (Google shows the
    category alone for some listings); an empty value yields (None, None).
    Icon-font glyphs are dropped, including the segments that hold only one.
    """
    if not value:
        return None, None
    parts = [
        stripped
        for part in _CATEGORY_ADDRESS_SPLIT.split(value)
        if (stripped := _ICON_GLYPH.sub("", part).strip())
    ]
    if not parts:
        return None, None
    category = parts[0]
    address = ", ".join(parts[1:]) if len(parts) > 1 else None
    return category, address


def _to_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _contains_any(haystack: str, needles: tuple[str, ...]) -> bool:
    return any(needle in haystack for needle in needles)
