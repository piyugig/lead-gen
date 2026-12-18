"""Find the contact/about pages worth following from a homepage (Step 4).

Pure and browser-free. Emails often live on a "Contact" or "About" page rather
than the landing page, so after fetching the homepage the enricher follows a small
bounded set of same-site links whose URL path or anchor text names one of the
configured keywords. This module chooses *which* links; it fetches nothing.

Only same-site `http(s)` links are returned (a "Contact" link to Facebook is not
this business's contact page), fragments are dropped, the homepage itself is
skipped, duplicates are removed preserving order, and the list is capped.
"""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urldefrag, urljoin, urlsplit

from selectolax.parser import HTMLParser

_WEB_SCHEMES = ("http", "https")


def find_contact_links(
    html: str, *, base_url: str, keywords: Sequence[str], limit: int
) -> list[str]:
    """Return up to `limit` same-site contact/about URLs found in `html`.

    Args:
        html: The homepage HTML.
        base_url: The homepage's (final) URL, used to resolve relative links and
            to decide what counts as "same site".
        keywords: Lowercased-compared markers (e.g. "contact", "about"); a link
            qualifies if any appears in its path or anchor text.
        limit: The maximum number of links to return. `0` returns none.

    Returns:
        Absolute, de-duplicated, fragment-free URLs in document order.
    """
    lowered_keywords = tuple(keyword.lower() for keyword in keywords if keyword)
    if limit < 1 or not lowered_keywords:
        return []

    base_host = urlsplit(base_url).hostname or ""
    base_normalized = urldefrag(base_url).url
    found: list[str] = []
    seen: set[str] = set()

    for anchor in HTMLParser(html).css("a"):
        href = anchor.attributes.get("href")
        if not href or not href.strip():
            continue
        try:
            absolute = urljoin(base_url, href.strip())
            parts = urlsplit(absolute)
            link_host = parts.hostname or ""
        except ValueError:
            continue  # a malformed href (``http://[your-domain]/``) links nowhere
        if parts.scheme not in _WEB_SCHEMES or not _same_site(base_host, link_host):
            continue
        anchor_text: str = anchor.text(strip=True) or ""
        if not _matches(f"{parts.path} {anchor_text}".lower(), lowered_keywords):
            continue
        normalized = urldefrag(absolute).url
        if normalized == base_normalized or normalized in seen:
            continue
        seen.add(normalized)
        found.append(normalized)
        if len(found) >= limit:
            break
    return found


def _matches(haystack: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword in haystack for keyword in keywords)


def _same_site(base_host: str, link_host: str) -> bool:
    """Whether two hosts belong to the same site (ignoring a `www.` prefix).

    A pragmatic, dependency-free stand-in for registrable-domain matching: equal
    hosts, or one a sub-domain of the other, count as the same site -- which covers
    ``acme.com`` / ``www.acme.com`` / ``blog.acme.com`` without a public-suffix
    list. Contact pages virtually never live off the business's own host.
    """
    base = base_host.removeprefix("www.")
    link = link_host.removeprefix("www.")
    if not base or not link:
        return False
    return link == base or link.endswith(f".{base}") or base.endswith(f".{link}")
