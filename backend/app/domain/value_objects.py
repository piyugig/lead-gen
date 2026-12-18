"""Domain value objects.

A value object is defined entirely by its value: two `EmailAddress` instances
holding the same address are the same object, and none of them has an identity
of its own. They are immutable, they validate themselves on construction, and
they normalise their input so that equality is meaningful -- ``Foo@BAR.com`` and
``foo@bar.com`` must dedupe to one lead, not two.

Everything here is plain Python (stdlib only), which is what lets the domain
stay free of any web, ORM, or third-party phone/email library. Parsing is
therefore pragmatic rather than exhaustive: it handles the shapes real scraped
data takes, and rejects the rest loudly with a `DomainError`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

from app.domain.errors import (
    InvalidEmailError,
    InvalidFingerprintError,
    InvalidPhoneNumberError,
    InvalidWebsiteError,
)

# E.164: a leading '+', a non-zero country-code digit, then up to 14 more
# digits -- 15 digits maximum in total, per the ITU spec.
_E164_RE: re.Pattern[str] = re.compile(r"^\+[1-9]\d{6,14}$")

# Deliberately permissive: one '@', a dot in the domain, and no whitespace. The
# domain has no business reimplementing RFC 5322; it only needs to reject the
# obviously-broken and normalise the rest. Deliverability is checked, if ever,
# by actually sending mail -- not by a regex.
_EMAIL_RE: re.Pattern[str] = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# A SHA-256 hex digest: 64 lowercase hex characters.
_FINGERPRINT_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{64}$")

# A DNS-style hostname: dot-separated labels of letters, digits and hyphens.
# Deliberately rejects spaces and other junk, which `urlparse` would otherwise
# happily accept as a "hostname" (e.g. it reads "not a url" as a host).
_HOSTNAME_RE: re.Pattern[str] = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$"
)

_NON_DIGITS: re.Pattern[str] = re.compile(r"\D")

# National significant number lengths for the regions this tool searches. Used
# only to spot a "national" number that already carries its country code (a
# listing showing "1-800-555-0199" or "91 98765 43210" with no "+"), so the code
# is not prepended a second time. A region missing here falls back to the
# E.164 length ceiling alone.
_NATIONAL_LENGTHS: dict[str, frozenset[int]] = {
    "1": frozenset({10}),  # US / Canada (NANP)
    "91": frozenset({10}),  # India
    "44": frozenset({9, 10}),  # UK
    "971": frozenset({8, 9}),  # UAE
}
# E.164 allows at most 15 digits after the "+".
_E164_MAX_DIGITS = 15
# Regions whose national numbers are dialled with a trunk "0" that must be
# dropped after the country code: "+91 (0)141 ...", "+44 (0)20 ...", "+971 (0)4
# ...". NANP has no trunk prefix, so "1" is deliberately absent.
_TRUNK_ZERO_REGIONS: tuple[str, ...] = ("91", "44", "971")


@dataclass(frozen=True, slots=True)
class PhoneNumber:
    """A phone number stored in canonical E.164 form (e.g. ``+919876543210``).

    Two numbers are equal iff their E.164 form is equal, which is exactly the
    property the deduplicator relies on. The raw, as-scraped string is *not*
    kept here -- `RawBusiness` preserves that for audit; this object is the
    cleaned identity.
    """

    e164: str

    def __post_init__(self) -> None:
        if not _E164_RE.match(self.e164):
            raise InvalidPhoneNumberError(self.e164)

    @classmethod
    def parse(cls, raw: str, *, default_country_code: str) -> PhoneNumber:
        """Best-effort normalisation of a scraped phone string into E.164.

        Rules, in order:

        * ``+...`` or ``00...`` is treated as already international; the digits
          are kept and prefixed with a single ``+``.
        * Anything else is treated as a national number in the caller's region:
          a single leading trunk ``0`` is dropped and `default_country_code` is
          prepended.

        `default_country_code` is required, never guessed: the target region is
        a fact the scraping layer knows from configuration, and baking a default
        into the domain would be exactly the kind of hidden assumption this
        project forbids. Pass the digits only, e.g. ``"91"`` for India.

        Raises:
            InvalidPhoneNumberError: if the result is not valid E.164.
        """
        text = raw.strip()
        if not text:
            raise InvalidPhoneNumberError(raw, reason="empty")

        if text.startswith("00"):
            text = f"+{text[2:]}"

        if text.startswith("+"):
            e164 = f"+{_strip_trunk_zero(_NON_DIGITS.sub('', text))}"
        else:
            national = _NON_DIGITS.sub("", text).lstrip("0")
            if not national:
                raise InvalidPhoneNumberError(raw, reason="no digits")
            country = _NON_DIGITS.sub("", default_country_code)
            if not country:
                raise InvalidPhoneNumberError(raw, reason="a national number needs a country code")
            national = _strip_repeated_country_code(national, country)
            e164 = f"+{country}{national}"

        return cls(e164)

    def __str__(self) -> str:
        return self.e164


def _strip_trunk_zero(digits: str) -> str:
    """Drop one trunk ``0`` written after a country code that never takes one.

    ``+91 (0)141 234 5678`` is ``9101412345678`` once the punctuation is gone; the
    ``0`` is the domestic trunk prefix and must not survive into E.164. Only for
    the regions in `_TRUNK_ZERO_REGIONS`, and only when what remains is a valid
    national length there, so nothing else is ever rewritten.
    """
    for country in _TRUNK_ZERO_REGIONS:
        if digits.startswith(f"{country}0"):
            rest = digits[len(country) + 1 :]
            if len(rest) in _NATIONAL_LENGTHS[country]:
                return f"{country}{rest}"
    return digits


def _strip_repeated_country_code(national: str, country: str) -> str:
    """Drop a country code the "national" digits already start with.

    Only when the evidence is clear: the digits start with the code, their own
    length is *not* a valid national length for that region, and what remains
    after removing the code *is*. So a genuine Indian mobile that happens to
    start with 91 (``9198765432``, 10 digits) is left alone, while
    ``919876543210`` (12 digits) loses its leading ``91``. For a region without
    known lengths, the code is dropped only if keeping it would overflow E.164.
    """
    if not national.startswith(country) or len(national) == len(country):
        return national
    remainder = national[len(country) :]
    lengths = _NATIONAL_LENGTHS.get(country)
    if lengths is not None:
        # "91 0141 234 5678": the code, then the trunk 0, then the number. Checked
        # first: in regions with several valid lengths, "0" + number can itself be
        # a valid length ("971 04 1234567" -> "041234567" is 9 digits), and the
        # trunk 0 must not survive into E.164.
        if (
            country in _TRUNK_ZERO_REGIONS
            and len(national) not in lengths
            and remainder.startswith("0")
            and len(remainder) - 1 in lengths
        ):
            return remainder[1:]
        if len(national) not in lengths and len(remainder) in lengths:
            return remainder
        return national
    if len(country) + len(national) > _E164_MAX_DIGITS:
        return remainder
    return national


@dataclass(frozen=True, slots=True)
class EmailAddress:
    """A syntactically valid, lower-cased email address.

    The whole address is lower-cased, not just the domain. The local part is
    technically case-sensitive per the RFC, but no real mail system treats it
    that way, and case-folding is what makes ``Info@Shop.com`` and
    ``info@shop.com`` deduplicate to a single contact.
    """

    value: str

    def __post_init__(self) -> None:
        normalised = self.value.strip().lower()
        if not _EMAIL_RE.match(normalised):
            raise InvalidEmailError(self.value)
        object.__setattr__(self, "value", normalised)

    @property
    def domain(self) -> str:
        """The part after the ``@`` -- useful for grouping leads by company."""
        return self.value.rsplit("@", 1)[1]

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class Website:
    """A normalised http(s) website URL.

    Normalisation makes the scheme and host lower-case, supplies ``https://``
    when the scraped value omits a scheme, and drops any fragment. Two URLs that
    differ only in casing or a trailing ``#section`` collapse to one.
    """

    url: str

    def __post_init__(self) -> None:
        raw = self.url.strip()
        if not raw:
            raise InvalidWebsiteError(self.url, reason="empty")

        candidate = raw if "://" in raw else f"https://{raw}"
        try:
            parsed = urlparse(candidate)
            hostname = parsed.hostname
            # `.port` raises ValueError for a non-numeric or out-of-range port
            # ("shop.com:abc", ":99999"), as `urlparse` does for a malformed IPv6
            # bracket. Either must surface as this value object's own error, or it
            # escapes every caller that only expects `InvalidWebsiteError`.
            port = parsed.port
        except ValueError as exc:
            raise InvalidWebsiteError(self.url, reason=f"malformed URL ({exc})") from exc
        if parsed.scheme not in ("http", "https") or not hostname:
            raise InvalidWebsiteError(self.url)

        host = hostname.lower()
        if not _HOSTNAME_RE.match(host):
            raise InvalidWebsiteError(self.url, reason="not a valid hostname")
        netloc = f"{host}:{port}" if port else host
        normalised = urlunparse(
            (parsed.scheme.lower(), netloc, parsed.path, parsed.params, parsed.query, "")
        )
        object.__setattr__(self, "url", normalised)

    @property
    def domain(self) -> str:
        """The host without a leading ``www.`` -- the site's identity."""
        host = urlparse(self.url).hostname or ""
        return host.removeprefix("www.")

    def __str__(self) -> str:
        return self.url


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """A deterministic deduplication key: the SHA-256 of normalised components.

    This object only holds and validates the digest. *Which* components make up
    the fingerprint (source id, else phone, else name+address) is a policy that
    lives in `app.modules.scraping.deduplicator`, so the strategy can evolve
    without touching the value object -- and vice versa.
    """

    value: str

    def __post_init__(self) -> None:
        if not _FINGERPRINT_RE.match(self.value):
            raise InvalidFingerprintError(self.value)

    @classmethod
    def of(cls, *parts: str) -> Fingerprint:
        """Hash the given parts into a fingerprint.

        Each part is trimmed and lower-cased, blanks are dropped, and the rest
        are joined with a delimiter that cannot appear in the normalised parts,
        so ``("ab", "c")`` and ``("a", "bc")`` never collide.

        Raises:
            InvalidFingerprintError: if every part is blank -- a fingerprint of
                nothing would silently merge unrelated leads.
        """
        normalised = "\x1f".join(cleaned for part in parts if (cleaned := part.strip().lower()))
        if not normalised:
            raise InvalidFingerprintError("", reason="no non-empty parts")
        digest = hashlib.sha256(normalised.encode("utf-8")).hexdigest()
        return cls(digest)

    def __str__(self) -> str:
        return self.value
