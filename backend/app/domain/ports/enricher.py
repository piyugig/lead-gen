"""The enricher port -- turning a scraped lead into an enriched one.

Website enrichment (Step 4) visits a lead's website and attaches the contact
emails it publishes. Keeping it a port means the Step-5 job runner depends on the
*capability*, not the implementation, and can stub or swap it freely -- the same
inversion that lets Google Maps stand in for JustDial behind `ScraperPort`.

The exception it mentions lives in `app.core`; like the other ports, this one
names it in the docstring without importing it, so the domain layer stays free of
the application layer.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.entities import Lead


class EnricherPort(ABC):
    """Enriches a single lead from its website."""

    @abstractmethod
    async def enrich(self, lead: Lead) -> Lead:
        """Return `lead` enriched with emails discovered on its website.

        Never raises for a site-level failure: an unreachable website yields
        `lead.enrichment_failed()` (status ENRICHMENT_FAILED), while a reachable
        one yields `lead.enriched_with(...)` (status ENRICHED) even when it
        published no address. A lead with no website -- or enrichment switched off
        -- is returned unchanged.
        """
