"""Harvest social / contact profile links from a web page (Milestone 4).

Pure and browser-free, mirroring `email_extractor`: given a page's HTML, return the
business's social profiles as a ``{platform: url}`` map -- Instagram, WhatsApp,
LinkedIn, Facebook, Twitter/X, YouTube. These are exactly the handles a user needs
to reach out, and they live in the same page the enricher already downloads for
emails, so no extra fetch is required.

Only anchor ``href``s are read. The **first** genuine profile link per platform
wins (a share/intent widget, or a bare-domain link with no handle, is skipped).
External links only -- a relative ``/about`` is this site's own page, not a social
profile. URLs are returned raw-but-absolute; validation is deliberately light
because the host allow-list is itself the filter.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from selectolax.parser import HTMLParser

from app.domain.social import (
    FACEBOOK,
    INSTAGRAM,
    LINKEDIN,
    SOCIAL_PLATFORMS,
    TWITTER,
    WHATSAPP,
    YOUTUBE,
)

# Host (registrable-ish) -> platform. Matched against the link's hostname, so an
# unrelated host that merely contains the word cannot slip through.
_HOST_PLATFORM: tuple[tuple[str, str], ...] = (
    ("instagram.com", INSTAGRAM),
    ("instagr.am", INSTAGRAM),
    ("wa.me", WHATSAPP),
    ("whatsapp.com", WHATSAPP),
    ("linkedin.com", LINKEDIN),
    ("lnkd.in", LINKEDIN),
    ("facebook.com", FACEBOOK),
    ("fb.com", FACEBOOK),
    ("fb.me", FACEBOOK),
    ("twitter.com", TWITTER),
    ("x.com", TWITTER),
    ("youtube.com", YOUTUBE),
    ("youtu.be", YOUTUBE),
)

# Path fragments that mark a share/intent widget rather than the business's profile.
_SHARE_MARKERS: tuple[str, ...] = ("sharer", "/share", "intent", "sharearticle", "/dialog/")

_WEB_SCHEMES = ("http", "https", "")  # "" -> a protocol-relative //host/... link


def extract_socials(html: str) -> dict[str, str]:
    """Return a ``{platform: url}`` map of the social profiles linked in `html`.

    At most one URL per platform (the first found, in document order). Platforms
    with no link are absent from the map.
    """
    found: dict[str, str] = {}
    for anchor in HTMLParser(html).css("a"):
        href = anchor.attributes.get("href")
        if not href or not href.strip():
            continue
        url = href.strip()
        try:
            parts = urlsplit(url)
            hostname = parts.hostname
        except ValueError:
            continue  # a malformed href (``http://[your-domain]/``) links nowhere
        if parts.scheme.lower() not in _WEB_SCHEMES:
            continue  # skip mailto:, tel:, javascript:, etc.
        host = (hostname or "").lower().removeprefix("www.")
        if not host:
            continue  # a relative link -> this site's own page, not a social profile
        platform = _platform_for(host)
        if platform is None or platform in found:
            continue
        path = parts.path.lower()
        if _is_share_widget(path) or not path.strip("/"):
            continue  # a share button, or a bare-domain link with no handle
        found[platform] = url
        if len(found) == len(SOCIAL_PLATFORMS):
            break
    return found


def _platform_for(host: str) -> str | None:
    for domain, platform in _HOST_PLATFORM:
        if host == domain or host.endswith(f".{domain}"):
            return platform
    return None


def _is_share_widget(path: str) -> bool:
    return any(marker in path for marker in _SHARE_MARKERS)
