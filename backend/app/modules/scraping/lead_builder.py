"""Turning a scraped `RawBusiness` into a domain `Lead`.

This is the boundary where messy, provider-shaped strings become validated
domain values. It parses the phone into E.164 and the website into a normalised
URL, and it computes the deduplication fingerprint. Emails are *not* set here --
a freshly scraped lead has none; enrichment (Step 4) visits the website and
fills them in, moving the lead from `NEW` to `ENRICHED`.

The parsing is forgiving on a per-field basis: a phone number that will not
normalise becomes `None`, and the lead is kept, because a business with a name
and an address is still a lead. It is *unforgiving* about identity: a business
with nothing to fingerprint (no id, no phone, no name/address) raises, because
storing it under a meaningless key would silently merge unrelated leads. The job
runner catches that and skips the record.
"""

from __future__ import annotations

from app.core.logging_config import get_logger
from app.domain.entities import Lead, RawBusiness
from app.domain.enums import LeadStatus
from app.domain.errors import InvalidPhoneNumberError, InvalidWebsiteError
from app.domain.value_objects import PhoneNumber, Website
from app.modules.scraping.deduplicator import fingerprint_for

logger = get_logger(__name__)


def build_lead(business: RawBusiness, *, default_country_code: str) -> Lead:
    """Construct a validated `Lead` from a scraped `RawBusiness`.

    Args:
        business: The raw scraped record.
        default_country_code: Region code (digits, e.g. ``"91"``) used to
            normalise a national phone number. Sourced from configuration by the
            caller.

    Raises:
        InvalidFingerprintError: if the business has no identifying information.
        InvalidLeadError: if the business name is blank.
    """
    fingerprint = fingerprint_for(business, default_country_code=default_country_code)
    phone = _parse_phone(business.raw_phone, default_country_code=default_country_code)
    website = _parse_website(business.raw_website)

    return Lead(
        fingerprint=fingerprint,
        source=business.source,
        name=business.name.strip(),
        category=business.category,
        phone=phone,
        website=website,
        address=business.address,
        city=business.city,
        state=business.state,
        postal_code=business.postal_code,
        country=business.country,
        latitude=business.latitude,
        longitude=business.longitude,
        rating=business.rating,
        reviews_count=business.reviews_count,
        source_ref=business.source_ref,
        status=LeadStatus.NEW,
    )


def _parse_phone(raw: str | None, *, default_country_code: str) -> PhoneNumber | None:
    """Parse a phone number, or return `None` if it will not normalise."""
    if not raw or not raw.strip():
        return None
    try:
        return PhoneNumber.parse(raw, default_country_code=default_country_code)
    except InvalidPhoneNumberError:
        logger.debug("Dropping an unparseable phone number.", extra={"raw_phone": raw})
        return None


def _parse_website(raw: str | None) -> Website | None:
    """Parse a website URL, or return `None` if it is not usable."""
    if not raw or not raw.strip():
        return None
    try:
        return Website(raw)
    except InvalidWebsiteError:
        logger.debug("Dropping an unusable website URL.", extra={"raw_website": raw})
        return None
