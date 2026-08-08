"""Turn raw email candidates into clean, validated `EmailAddress` values (Step 4).

Pure. Given the raw strings `email_extractor` found, this:

* validates each through the domain `EmailAddress` (dropping anything malformed),
* removes junk -- addresses whose text contains a configured denylist fragment, or
  that are really asset filenames like ``logo@2x.png`` (which validate as emails
  but are never mailboxes),
* de-duplicates preserving discovery order (so the first, most-prominent address
  becomes the lead's primary), and
* caps the count.

The denylist and cap are configuration, so what counts as junk and how many to
keep are operator knobs, not constants baked into the code.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from app.domain.errors import InvalidEmailError
from app.domain.value_objects import EmailAddress

# Domains that are really static assets, not mailboxes: "sprite@2x.png" satisfies
# the email grammar but is never a contact. A structural fact, not a business knob.
_ASSET_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".css", ".js")


def clean_emails(
    candidates: Iterable[str], *, denylist: Sequence[str], limit: int
) -> tuple[EmailAddress, ...]:
    """Validate, filter, de-duplicate and cap raw email candidates.

    Args:
        candidates: Raw address strings, in discovery order.
        denylist: Case-insensitive junk fragments; an address containing any is
            dropped.
        limit: The maximum number of addresses to keep.

    Returns:
        Unique, valid, non-junk `EmailAddress` values, in discovery order, at most
        `limit` of them.

    Raises:
        ValueError: if `limit` is less than 1.
    """
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}.")

    lowered_denylist = tuple(fragment.lower() for fragment in denylist if fragment)
    cleaned: dict[str, EmailAddress] = {}
    for candidate in candidates:
        email = _validate(candidate)
        if email is None or _is_junk(email.value, lowered_denylist):
            continue
        cleaned.setdefault(email.value, email)
        if len(cleaned) >= limit:
            break
    return tuple(cleaned.values())


def _validate(candidate: str) -> EmailAddress | None:
    """The candidate as a normalised `EmailAddress`, or None if it is malformed."""
    try:
        return EmailAddress(candidate)
    except InvalidEmailError:
        return None


def _is_junk(email_value: str, denylist: tuple[str, ...]) -> bool:
    """Whether a validated (lowercased) address is an asset or a denylisted one."""
    if email_value.endswith(_ASSET_SUFFIXES):
        return True
    return any(fragment in email_value for fragment in denylist)
