"""Full-stack enrichment integration test (Step 4, Module 5).

Serves a homepage + contact page over a real loopback HTTP server and drives the
**container-wired** enricher through **real httpx** end to end: it resolves the
homepage, checks robots.txt, follows the contact link, harvests emails from both
pages, and returns the lead ENRICHED. Only the loopback server is local; every
layer under the enricher is the real, wired implementation.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.core.config import Settings
from app.core.container import build_container
from app.domain.entities import Lead
from app.domain.enums import LeadStatus, SourceType
from app.domain.value_objects import Fingerprint, Website

pytestmark = pytest.mark.integration

_HOMEPAGE_HTML = (
    "<html><body>"
    '<p>General enquiries: <a href="mailto:info@acme.example">info@acme.example</a></p>'
    '<a href="/contact">Contact us</a>'
    "</body></html>"
)
_CONTACT_HTML = "<html><body><p>Sales team: sales@acme.example</p></body></html>"
_ROUTES = {"/": _HOMEPAGE_HTML, "/contact": _CONTACT_HTML}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = _ROUTES.get(self.path.split("?", 1)[0])
        if body is None:
            # Includes /robots.txt: a 404 makes the robots gate fail open (allow).
            self.send_response(404)
            self.end_headers()
            return
        encoded = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - base API name
        return None  # keep the test output quiet


@pytest.fixture
def website() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _lead(website_url: str) -> Lead:
    return Lead(
        fingerprint=Fingerprint.of("google_maps", "ref-1"),
        source=SourceType.GOOGLE_MAPS,
        name="Acme Dental",
        website=Website(website_url),
    )


class TestEnrichmentEndToEnd:
    async def test_it_enriches_a_lead_from_a_live_local_site(
        self, settings: Settings, website: str
    ) -> None:
        # The site is served from 127.0.0.1, which the SSRF guard (rightly)
        # refuses in production; this test opts out to exercise real httpx.
        settings = settings.model_copy(
            update={
                "enrichment": settings.enrichment.model_copy(
                    update={"block_private_networks": False}
                )
            }
        )
        container = build_container(settings)
        try:
            result = await container.enricher.enrich(_lead(website))
        finally:
            await container.http_client.aclose()

        assert result.status is LeadStatus.ENRICHED
        # Homepage (mailto) + followed contact page, merged and de-duplicated.
        assert {email.value for email in result.emails} == {
            "info@acme.example",
            "sales@acme.example",
        }
        assert result.primary_email is not None
