"""Ports: the abstract interfaces the application depends on.

Every one of these is implemented by an adapter in `app.infrastructure` (or, for
scrapers, in `app.modules.scraping.providers`). The application layer talks only
to the port, which is why Google Maps can be swapped for JustDial, and SQLite
for Postgres, without a single change to business logic.

Step 1 defines `HealthCheckPort`. Step 2 adds the persistence ports
(`LeadRepositoryPort`, `JobRepositoryPort`). Step 3 adds `ScraperPort` and
`BrowserPort`. Step 4 adds `HttpClientPort` and `EnricherPort`. Step 5 adds
`JobLeadRepositoryPort` (and, in a later module, `ExporterPort`).
"""

from app.domain.ports.auth import EntitlementPort, TokenValidatorPort
from app.domain.ports.browser import BrowserPort
from app.domain.ports.client_scrape import ClientScrapeBrokerPort
from app.domain.ports.enricher import EnricherPort
from app.domain.ports.exporter import ExporterPort
from app.domain.ports.health import HealthCheckPort
from app.domain.ports.http_client import HttpClientPort, HttpResponse
from app.domain.ports.repository import (
    JobLeadRepositoryPort,
    JobRepositoryPort,
    LeadRepositoryPort,
)
from app.domain.ports.scraper import ScraperPort

__all__ = [
    "BrowserPort",
    "ClientScrapeBrokerPort",
    "EnricherPort",
    "EntitlementPort",
    "ExporterPort",
    "HealthCheckPort",
    "HttpClientPort",
    "HttpResponse",
    "JobLeadRepositoryPort",
    "JobRepositoryPort",
    "LeadRepositoryPort",
    "ScraperPort",
    "TokenValidatorPort",
]
