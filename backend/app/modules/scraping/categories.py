"""The curated business-category catalogue (Milestone 2, F1).

A hand-maintained list of the business types a lead-gen search commonly targets,
plus a small prefix-ranked search over it. It is bundled data, not scraped and not
persisted -- serving it from the backend keeps the list curated in one place while
the extension stays a thin consumer.

The catalogue is deliberately *not* "every Google Maps category": a focused,
recognisable set is more useful for autocomplete than an exhaustive taxonomy.
"""

from __future__ import annotations

from collections.abc import Sequence

# One curated entry per business type. Kept lower-case and singular where natural,
# because that is how a user types a category into the search box. Extend freely --
# the catalogue sorts and de-duplicates itself, so order here does not matter.
LEAD_CATEGORIES: tuple[str, ...] = (
    # Health & medical
    "dentist",
    "dental clinic",
    "orthodontist",
    "doctor",
    "physician",
    "hospital",
    "clinic",
    "nursing home",
    "pharmacy",
    "medical store",
    "pathology lab",
    "diagnostic centre",
    "physiotherapist",
    "dermatologist",
    "gynecologist",
    "pediatrician",
    "eye clinic",
    "optician",
    "ayurvedic clinic",
    "veterinary clinic",
    # Food & drink
    "restaurant",
    "cafe",
    "coffee shop",
    "bakery",
    "sweet shop",
    "ice cream parlour",
    "fast food restaurant",
    "pizza restaurant",
    "dhaba",
    "cloud kitchen",
    "caterer",
    "tiffin service",
    "juice bar",
    "bar",
    "food truck",
    # Fitness & beauty
    "gym",
    "fitness centre",
    "yoga studio",
    "dance class",
    "salon",
    "beauty parlour",
    "spa",
    "barber shop",
    "nail studio",
    "tattoo studio",
    # Home & local services
    "plumber",
    "electrician",
    "carpenter",
    "painter",
    "ac repair",
    "appliance repair",
    "interior designer",
    "architect",
    "civil contractor",
    "pest control",
    "cleaning service",
    "packers and movers",
    "courier service",
    "laundry",
    "dry cleaner",
    "gardener",
    "borewell contractor",
    "solar panel dealer",
    # Professional services
    "lawyer",
    "chartered accountant",
    "tax consultant",
    "company secretary",
    "insurance agent",
    "financial advisor",
    "real estate agent",
    "property dealer",
    "builder",
    "loan agent",
    "notary",
    "recruitment agency",
    # Education
    "school",
    "play school",
    "coaching centre",
    "tuition centre",
    "college",
    "computer training institute",
    "driving school",
    "music school",
    "language classes",
    "library",
    # Hospitality & travel
    "hotel",
    "guest house",
    "resort",
    "banquet hall",
    "travel agency",
    "tour operator",
    "car rental",
    "taxi service",
    # Automotive
    "car dealer",
    "used car dealer",
    "car repair",
    "car wash",
    "car accessories",
    "bike showroom",
    "bike service",
    "tyre shop",
    "petrol pump",
    "auto parts store",
    # Retail & shops
    "mobile phone shop",
    "electronics store",
    "computer store",
    "hardware store",
    "furniture store",
    "clothing store",
    "boutique",
    "jewellery shop",
    "footwear store",
    "supermarket",
    "grocery store",
    "kirana store",
    "optical store",
    "pet shop",
    "florist",
    "gift shop",
    "stationery shop",
    "book store",
    "sports shop",
    "toy store",
    "cosmetics store",
    "watch store",
    "sanitary ware shop",
    "tiles showroom",
    "paint shop",
    "electrical shop",
    # Events, media & misc
    "photographer",
    "videographer",
    "event planner",
    "wedding planner",
    "dj service",
    "tent house",
    "printing press",
    "advertising agency",
    "digital marketing agency",
    "web designer",
    "graphic designer",
    "security agency",
    "manpower agency",
    "scrap dealer",
    "waste management",
    "gas agency",
    "water supplier",
    # Technology & IT
    "it company",
    "it services",
    "it consulting",
    "it support",
    "software company",
    "software development company",
    "web development company",
    "web design company",
    "app development company",
    "mobile app developer",
    "digital agency",
    "seo agency",
    "cloud service provider",
    "cybersecurity company",
    "data analytics company",
    "saas company",
    "tech startup",
    "ecommerce company",
    "ui ux design studio",
    "network solutions",
    "it hardware supplier",
)


class CategoryCatalogue:
    """A searchable, sorted, de-duplicated set of business categories."""

    def __init__(self, categories: Sequence[str]) -> None:
        # Sort + de-dupe once, so search results are stable and each category
        # appears at most once regardless of how the source list was written.
        self._categories: tuple[str, ...] = tuple(
            sorted({c.strip() for c in categories if c.strip()})
        )

    @classmethod
    def default(cls) -> CategoryCatalogue:
        """The catalogue built from the bundled `LEAD_CATEGORIES`."""
        return cls(LEAD_CATEGORIES)

    def all(self) -> tuple[str, ...]:
        """Every category, sorted."""
        return self._categories

    def search(self, query: str, *, limit: int) -> list[str]:
        """Return up to `limit` categories matching `query`, prefix hits first.

        A blank query returns the first `limit` categories (what to show when the
        field is focused but empty). Matching is case-insensitive; a category that
        *starts with* the query ranks above one that merely *contains* it, and
        within each rank the alphabetical order of `self._categories` is preserved.
        """
        term = query.strip().lower()
        if not term:
            return list(self._categories[:limit])

        prefix = [c for c in self._categories if c.lower().startswith(term)]
        contains = [
            c for c in self._categories if term in c.lower() and not c.lower().startswith(term)
        ]
        return (prefix + contains)[:limit]
