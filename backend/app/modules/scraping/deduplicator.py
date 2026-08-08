"""The fingerprinting strategy: how a business becomes a stable identity.

A `Fingerprint` is what the repository deduplicates on, so *what goes into it*
decides when two scraped records are treated as the same business. That policy
lives here, deliberately apart from the `Fingerprint` value object, so it can be
tuned without touching the hashing primitive.

The strategy is strongest-signal-first:

1. **`source` + `source_ref`** -- the provider's own id for the business. The
   most reliable key there is, but only within one provider, so it is namespaced
   by the source. When present (always, for Google Maps) it wins.
2. **Normalised phone** -- a phone number is a global identity, so this key is
   *not* namespaced by source: the same shop found on two providers by the same
   number deduplicates to one lead.
3. **name + address + city** -- the last resort when there is neither an id nor
   a usable phone. Also source-agnostic, for the same cross-provider reason.

Because these are single, precedence-ordered keys, a record identified by
`source_ref` and another identified by phone will not merge even if they are the
same business. That is an accepted limit: in Phase 1 every Google Maps result
carries a `source_ref`, so tier 1 dominates.
"""

from __future__ import annotations

from app.domain.entities import RawBusiness
from app.domain.errors import InvalidPhoneNumberError
from app.domain.value_objects import Fingerprint, PhoneNumber


def fingerprint_for(business: RawBusiness, *, default_country_code: str) -> Fingerprint:
    """Compute the deduplication fingerprint for a scraped business.

    Args:
        business: The raw scraped record.
        default_country_code: Region code (digits only, e.g. ``"91"``) used to
            normalise a national phone number into E.164. Sourced from
            configuration by the caller; never guessed here.

    Raises:
        InvalidFingerprintError: if the business carries no usable identifying
            information at all (no id, no phone, and a blank name/address/city).
            Such a record cannot be safely deduplicated and should be dropped
            upstream rather than stored under a meaningless key.
    """
    source_ref = (business.source_ref or "").strip()
    if source_ref:
        return Fingerprint.of(business.source.value, source_ref)

    if business.raw_phone and business.raw_phone.strip():
        try:
            phone = PhoneNumber.parse(business.raw_phone, default_country_code=default_country_code)
        except InvalidPhoneNumberError:
            pass  # fall through to the name/address key
        else:
            return Fingerprint.of(phone.e164)

    return Fingerprint.of(business.name, business.address or "", business.city or "")
