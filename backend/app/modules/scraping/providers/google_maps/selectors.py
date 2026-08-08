"""The Google Maps DOM contract -- pure, declarative data.

This is the **only** file to edit when Google changes its results markup. It holds
no logic: just the search-URL template, the structural selectors the engine needs
(all opaque strings to it), the field map the parser reads each card with, and the
text signatures that mark a consent / empty / blocked page. Editing a selector
here changes nothing else -- not the engine, not the extractor, not the parser
logic -- and a parser/fixture test tells you exactly which field regressed.

Every selector group below documents **why it exists** and **when its fallbacks
are expected to fire**, because the person editing this file six months from now
(possibly after a Google redesign) needs that context, not just a CSS string.

Selector strategy: prefer *stable* hooks -- ARIA roles, `aria-label`, `data-*`,
`role="feed"` -- over hashed class names (`Nv2PK`, `qBF1Pd`), which Google rotates.
Where a hashed class is the only handle, it is listed first (it is what works
today) with a structural/ARIA fallback after it, so a class rotation degrades to
the fallback instead of returning nothing.

Nothing here is imported by any shared module: these are Google's assumptions, and
they stay inside this provider package.
"""

from __future__ import annotations

from urllib.parse import quote_plus

from app.modules.scraping.extraction import TEXT, FieldMap, FieldSpec

# The origin used to absolutize any relative link a card carries. Google's own
# links are absolute, so this is belt-and-suspenders for the `clean_url` transform.
GOOGLE_MAPS_ORIGIN = "https://www.google.com"

# The search URL. `{query}` is filled with the URL-encoded search term by the
# provider. `hl=en` pins the UI language, which keeps the text signatures below
# (an English "no results" / block wall) meaningful.
SEARCH_URL_TEMPLATE = "https://www.google.com/maps/search/{query}?hl=en"


def build_search_url(term: str) -> str:
    """The Maps search URL for a term, correctly escaped.

    A function rather than a bare template because two callers need it and they
    must not diverge: the server-side provider, and the client-instruction builder
    that hands the URL to a browser doing the fetch (Milestone 7). A second copy
    of this line would drift, and the drift would show up as an empty scrape
    rather than as a failing test.
    """
    return SEARCH_URL_TEMPLATE.format(query=quote_plus(term))


# --- Structural selectors (handed to the engine via the NavigationPlan) --------
# The engine treats each of these as an opaque string; only their *structural*
# role matters to it (what to scroll, what repeats, what ends the list).

# The scroll container that holds the results. `role="feed"` is an ARIA landmark
# Google has kept stable for years -- far safer than the container's hashed class.
RESULTS_FEED = 'div[role="feed"]'

# One result card. `.Nv2PK` is the current card class; it is the record selector
# the extractor iterates. If Google rotates it, this is the first string to update
# (the fixtures will start yielding zero cards and the parser will raise
# ParseError, pointing straight here).
RESULT_CARD = "div.Nv2PK"

# The "you've reached the end of the list" marker Google appends once the feed is
# exhausted. Presence stops pagination immediately. Text-and-class based, so it is
# a hint, not a hard requirement -- the engine's no-progress guard stops the feed
# anyway if this class rotates.
END_SENTINEL = "span.HlvSq"

# --- Detail page (opened per result only when its list card showed no phone) ---
# The place panel that opens on a result. Phone, website and address there sit in
# buttons/links keyed by a stable `data-item-id`, which is language-independent and
# far more robust than the localised visible label -- so we read the id, not the
# text. LIVE-DOM NOTE: like the card selectors, these are validated against a saved
# fixture here and must be confirmed against live Maps; if Google rotates them, the
# detail fallback simply finds nothing (it never aborts a scrape).
DETAIL_READY_SELECTOR = "h1.DUwDvf"  # the business title -- the panel has rendered
DETAIL_PHONE_SELECTOR = 'button[data-item-id^="phone:tel:"]'
DETAIL_PHONE_ATTR = "data-item-id"  # value: "phone:tel:+911234567890"
DETAIL_PHONE_PREFIX = "phone:tel:"
DETAIL_WEBSITE_SELECTOR = 'a[data-item-id="authority"]'
DETAIL_ADDRESS_SELECTOR = 'button[data-item-id="address"]'
DETAIL_ADDRESS_ATTR = "aria-label"  # value: "Address: 169-170, Akshardham Mandir Rd"
DETAIL_ADDRESS_PREFIX = "Address:"

# Consent / cookie wall controls, most-preferred first. Google's consent page
# (shown on a first visit from some regions) sits on `consent.google.com` with
# ARIA-labelled buttons. We prefer "Reject all" second so we accept the least.
# Fallback: any submit button inside the consent form, for layout variants.
CONSENT_BUTTONS: tuple[str, ...] = (
    'button[aria-label="Accept all"]',
    'button[aria-label="Reject all"]',
    'form[action*="consent"] button[type="submit"]',
)

# --- Field map (read from each RESULT_CARD by the parser) ----------------------
# Each spec lists selectors most-preferred first; the extractor tries them in
# order and applies the named transform. See each field's note for its fallbacks.

FIELD_MAP = FieldMap(
    (
        # Name: the card headline. `.qBF1Pd`/`.fontHeadlineSmall` are the current
        # headline classes; `name_aria` (below) is the fallback when both rotate,
        # since the link's aria-label is the business name too.
        FieldSpec(
            field="name",
            selectors=("div.qBF1Pd", "div.fontHeadlineSmall"),
            attribute=TEXT,
            transform="whitespace",
        ),
        # Name fallback, read from the card link's ARIA label -- a far more stable
        # hook than the headline class. The parser uses this only when `name` is
        # empty, so a headline-class rotation still yields a named lead.
        FieldSpec(
            field="name_aria",
            selectors=("a.hfpxzc",),
            attribute="aria-label",
            transform="whitespace",
        ),
        # The place link. Its href carries Google's stable feature id, which the
        # parser turns into `source_ref` (the strongest dedup key). `a.hfpxzc` is
        # the card's main anchor; no fallback, because without this link a card
        # has no stable id and dedup falls back to phone/name downstream.
        FieldSpec(
            field="place_url",
            selectors=("a.hfpxzc",),
            attribute="href",
        ),
        # Rating, e.g. "4.6". `.MW4etd` is the rating span; `decimal` pulls the
        # number out of whatever surrounds it. Often absent (a new business with
        # no reviews) -- that is a legitimate None, not a failure.
        FieldSpec(
            field="rating",
            selectors=("span.MW4etd",),
            attribute=TEXT,
            transform="decimal",
        ),
        # Review count, e.g. "(128)" -> "128". `.UY7F9` is the count span;
        # `integer` strips the parentheses and separators. Absent alongside rating
        # for an unreviewed business.
        FieldSpec(
            field="reviews",
            selectors=("span.UY7F9",),
            attribute=TEXT,
            transform="integer",
        ),
        # The category + short address line, e.g. "Dental clinic · MI Road".
        # The parser splits it on the middle dot into category and address.
        #
        # `.W4Efsd` is Google's generic info-row class and a card carries four of
        # them, *nested*:
        #
        #     div.W4Efsd            the rating row ("5.0")
        #     div.W4Efsd            a wrapper holding the next two
        #       div.W4Efsd          category · address   <-- this one
        #       div.W4Efsd          hours · phone
        #
        # So a bare `div.W4Efsd` matches the rating row first and silently yields
        # the rating as the category with no address at all. Requiring the row to
        # be nested inside another `.W4Efsd` skips the rating and the wrapper and
        # lands on the category line; verified against all 22 cards of a live
        # response (see `tests/fixtures/google_maps/live_card_rows.html`).
        FieldSpec(
            field="category_address",
            selectors=("div.W4Efsd div.W4Efsd",),
            attribute=TEXT,
            transform="whitespace",
        ),
        # Phone, kept raw (validated downstream by the lead builder). `.UsdlK` is
        # the phone span when Google shows it in the list -- which is often *not*
        # the case; a missing phone here is expected and filled by Step 4
        # enrichment from the business website.
        FieldSpec(
            field="raw_phone",
            selectors=("span.UsdlK",),
            attribute=TEXT,
        ),
        # Website, from the card's "Website" action button. Primary matches the
        # stable `data-value="Website"` attribute; the `a.lcr4fd` class is the
        # fallback for layout variants that drop the data attribute. `clean_url`
        # absolutizes and strips tracking params. Often absent -> enrichment.
        FieldSpec(
            field="raw_website",
            selectors=('a[data-value="Website"]', "a.lcr4fd"),
            attribute="href",
            transform="clean_url",
        ),
    )
)

# --- Page-state text signatures (matched case-insensitively on the raw HTML) ---
# Text, not selectors, because a wall's wording survives markup redesigns far
# better than its classes. These distinguish an empty search from a stale-selector
# bug from an anti-bot wall -- three very different outcomes.

# A genuinely empty search: Google says so in words. Zero cards *plus* one of
# these means COMPLETED-empty (NoResults), not a scraper failure.
NO_RESULTS_SIGNATURES: tuple[str, ...] = (
    "no results found",
    "google maps can't find",
    "google maps can’t find",  # noqa: RUF001 - curly-apostrophe variant Google actually emits
)

# An interstitial CAPTCHA / bot check. Yielding stops and the job becomes PARTIAL.
CAPTCHA_SIGNATURES: tuple[str, ...] = (
    "/sorry/",
    "recaptcha",
    "our systems have detected unusual traffic",
    "unusual traffic from your computer network",
)

# An outright block (IP wall / 403). Distinct from a CAPTCHA: there is no puzzle
# to solve, we are simply refused.
BLOCK_SIGNATURES: tuple[str, ...] = (
    "access denied",
    "you have been blocked",
    "error 403",
)
