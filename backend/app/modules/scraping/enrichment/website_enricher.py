"""`WebsiteEnricher` -- the reference `EnricherPort` (Step 4).

It ties the Step-4 pieces together for one lead: gate each fetch on robots.txt,
fetch the homepage (retrying a transient failure, since the initial GET is
idempotent), harvest its emails, follow a bounded set of contact/about pages
(best-effort -- a sub-page that will not load is skipped, never fatal), then
validate, filter, de-duplicate and cap the addresses.

It owns error *meaning*, not mechanism: a homepage that cannot be reached becomes
`enrichment_failed()` (ENRICHMENT_FAILED); anything else -- reachable but empty, a
non-2xx status, a robots-disallowed page -- is a reachable site that simply
yielded no emails, so the lead becomes `enriched_with(...)` (ENRICHED). `enrich`
therefore never raises for a site-level failure, which is what lets the Step-5 job
runner keep going lead by lead.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable

from app.common.retry import RetryPolicy, retry_async
from app.core.config import EnrichmentSection
from app.core.exceptions import EnrichmentError
from app.core.logging_config import get_logger
from app.domain.entities import Lead
from app.domain.ports.enricher import EnricherPort
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.domain.value_objects import EmailAddress
from app.modules.scraping.enrichment.email_extractor import extract_emails
from app.modules.scraping.enrichment.email_filter import clean_emails
from app.modules.scraping.enrichment.link_finder import find_contact_links
from app.modules.scraping.enrichment.robots import RobotsGate
from app.modules.scraping.enrichment.social_extractor import extract_socials

logger = get_logger(__name__)


def _default_jitter() -> float:
    return random.random()  # noqa: S311 - backoff jitter, not a security primitive


class WebsiteEnricher(EnricherPort):
    """Enriches a lead by fetching its website and harvesting contact emails."""

    def __init__(
        self,
        http: HttpClientPort,
        *,
        config: EnrichmentSection,
        retry_policy: RetryPolicy,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter_source: Callable[[], float] = _default_jitter,
    ) -> None:
        self._http = http
        self._config = config
        self._retry_policy = retry_policy
        self._sleep = sleep
        self._jitter_source = jitter_source

    async def enrich(self, lead: Lead) -> Lead:
        if not self._config.enabled or lead.website is None:
            return lead

        website = lead.website.url
        try:
            emails, socials = await self._collect_contacts(website)
        except EnrichmentError as exc:
            logger.info(
                "Enrichment failed; keeping the lead unenriched.",
                extra={"website": website, "reason": f"{type(exc).__name__}: {exc}"},
            )
            return lead.enrichment_failed()
        except Exception:
            # A bug in parsing one hostile page (a malformed href, an odd charset)
            # must cost this lead its enrichment, never the lead itself: the
            # runner treats an escaping exception as fatal for the lead.
            logger.warning(
                "Enrichment crashed; keeping the lead unenriched.",
                extra={"website": website},
                exc_info=True,
            )
            return lead.enrichment_failed()

        logger.info(
            "Lead enriched.",
            extra={"website": website, "emails": len(emails), "socials": len(socials)},
        )
        return lead.enriched_with(emails, socials=socials)

    async def _collect_contacts(
        self, homepage_url: str
    ) -> tuple[tuple[EmailAddress, ...], dict[str, str]]:
        """Harvest emails and social profiles from the homepage and contact pages.

        Socials live overwhelmingly in the homepage footer, so the homepage's map
        wins; a contact page only *fills* a platform the homepage did not link.
        """
        robots = RobotsGate(
            self._http,
            user_agent=self._config.user_agent,
            enabled=self._config.respect_robots,
        )
        candidates: list[str] = []
        socials: dict[str, str] = {}
        homepage = await self._fetch_homepage(robots, homepage_url)
        if homepage is not None and homepage.is_html:
            page_emails, page_socials = await _harvest(homepage.text)
            candidates.extend(page_emails)
            socials.update(page_socials)
            sub_emails, sub_socials = await self._collect_from_contact_pages(robots, homepage)
            candidates.extend(sub_emails)
            for platform, url in sub_socials.items():
                socials.setdefault(platform, url)
        emails = clean_emails(
            candidates,
            denylist=self._config.email_denylist,
            limit=self._config.max_emails_per_lead,
        )
        return emails, socials

    async def _fetch_homepage(self, robots: RobotsGate, url: str) -> HttpResponse | None:
        """Fetch the homepage, retrying transient failures; None if robots forbids it.

        A `WebsiteUnreachableError` here (after retries) propagates -- it is what
        turns the lead into ENRICHMENT_FAILED.
        """
        if not await robots.allows(url):
            logger.info("robots.txt disallows the homepage; skipping.", extra={"url": url})
            return None
        return await retry_async(
            lambda: self._http.get(url),
            policy=self._retry_policy,
            sleep=self._sleep,
            jitter_source=self._jitter_source,
            description="enrichment homepage fetch",
        )

    async def _collect_from_contact_pages(
        self, robots: RobotsGate, homepage: HttpResponse
    ) -> tuple[list[str], dict[str, str]]:
        links = await asyncio.to_thread(
            find_contact_links,
            homepage.text,
            base_url=homepage.url,
            keywords=self._config.contact_link_keywords,
            limit=self._config.max_contact_pages,
        )
        emails: list[str] = []
        socials: dict[str, str] = {}
        for link in links:
            page_emails, page_socials = await self._fetch_subpage(robots, link)
            emails.extend(page_emails)
            for platform, url in page_socials.items():
                socials.setdefault(platform, url)
        return emails, socials

    async def _fetch_subpage(
        self, robots: RobotsGate, url: str
    ) -> tuple[list[str], dict[str, str]]:
        """Best-effort harvest of one contact page; a failure is skipped, not fatal."""
        if not await robots.allows(url):
            return [], {}
        try:
            response = await self._http.get(url)
        except EnrichmentError:
            logger.debug("A contact page could not be fetched; skipping.", extra={"url": url})
            return [], {}
        if not response.is_html:
            return [], {}
        return await _harvest(response.text)


async def _harvest(html: str) -> tuple[list[str], dict[str, str]]:
    """Extract emails and socials from one page in a worker thread.

    Parsing a large page is CPU-bound. The thread keeps the event loop free only
    while the work releases the GIL, which `re` does not -- so the extractors'
    scans must stay linear in the page size (see `email_extractor`), not merely run
    off the loop.
    """

    def work() -> tuple[list[str], dict[str, str]]:
        return list(extract_emails(html)), dict(extract_socials(html))

    return await asyncio.to_thread(work)
