"""The async HTTP client used by website enrichment (Step 4).

Exposes `HttpxClient`, the httpx-backed `HttpClientPort` that the enricher fetches
business websites through.
"""

from app.infrastructure.http.httpx_client import HttpxClient

__all__ = ["HttpxClient"]
