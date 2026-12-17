"""Harvest candidate contact emails from a web page (Step 4).

Pure and browser-free: given a page's HTML, return the raw email-address strings
it advertises, in discovery order, from two sources --

* ``mailto:`` links (the most reliable signal), then
* visible text, scanned for plain addresses and lightly-obfuscated ones
  (``name [at] domain [dot] com`` and the ``(at)`` / ``{at}`` variants).

`<script>`/`<style>` contents are stripped first, so a tracking snippet's own
address is never harvested. HTML-entity obfuscation (``info&#64;acme.com``) is
handled for free, because the parser decodes entities when it reads text.

This returns **raw candidates** -- possibly malformed, junk, or duplicated.
Validation, junk-filtering, de-duplication and capping are `email_filter`'s job.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from selectolax.parser import HTMLParser

_MAILTO_PREFIX = "mailto:"

# A plain email address embedded in free text. Kept close to the domain
# `EmailAddress` rule, but un-anchored so it can be *scanned* for, not matched
# against a whole string.
#
# Every quantifier is bounded and a match may only start where a local part
# starts (the lookbehind), so a scan is linear in the text: an unbounded
# ``[...]+`` re-scanned a long run of word characters from every position in it,
# which took seconds on one page -- and `re` holds the GIL, so a worker thread
# did not keep the event loop (or the health probe) responsive. The bounds are
# RFC 5321's: a local part is at most 64 characters, a domain at most 253.
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,63}"
)

# Bracketed / parenthesised / curly "at" and "dot" obfuscation, e.g. " [at] ",
# "(dot)", "{AT}". Deliberately narrow: bare " at "/" dot " is left alone, because
# turning every "meet at noon" into an "@" would manufacture junk addresses.
# Whitespace is collapsed before these run, so a bounded ``\s{0,3}`` loses
# nothing -- and a leading unbounded ``\s*`` was quadratic on a long blank run.
_OBFUSCATED_AT = re.compile(r"\s{0,3}[\[({]\s{0,3}at\s{0,3}[\])}]\s{0,3}", re.IGNORECASE)
_OBFUSCATED_DOT = re.compile(r"\s{0,3}[\[({]\s{0,3}dot\s{0,3}[\])}]\s{0,3}", re.IGNORECASE)

# Their contents are code/CSS, never contact text.
_STRIP_TAGS = ("script", "style", "noscript", "template")


def extract_emails(html: str) -> list[str]:
    """Return raw candidate email strings from `html`, in discovery order."""
    tree = HTMLParser(html)
    candidates: list[str] = []
    candidates.extend(_mailto_addresses(tree))
    candidates.extend(_text_addresses(tree))
    return candidates


def _mailto_addresses(tree: HTMLParser) -> list[str]:
    """Addresses from ``mailto:`` links, splitting multi-recipient hrefs."""
    found: list[str] = []
    for anchor in tree.css("a"):
        href = anchor.attributes.get("href")
        if not href or not href.strip().lower().startswith(_MAILTO_PREFIX):
            continue
        # mailto:a@b.com,c@d.com?subject=Hi -> ["a@b.com", "c@d.com"]
        target = href.strip()[len(_MAILTO_PREFIX) :].split("?", 1)[0]
        for part in target.split(","):
            address = unquote(part).strip()
            if address:
                found.append(address)
    return found


def _text_addresses(tree: HTMLParser) -> list[str]:
    """Addresses scanned from the visible text, after de-obfuscation."""
    for tag in _STRIP_TAGS:
        for node in tree.css(tag):
            node.decompose()
    body = tree.body
    text: str = body.text(separator=" ") if body is not None else tree.text(separator=" ")
    # One separator per text node leaves long blank runs (an empty grid, an inline
    # SVG sprite); collapse them so the scans below see ordinary prose.
    text = " ".join(text.split())
    deobfuscated = _OBFUSCATED_DOT.sub(".", _OBFUSCATED_AT.sub("@", text))
    matches: list[str] = _EMAIL_RE.findall(deobfuscated)
    return matches
