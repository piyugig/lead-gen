"""The client-executed provider (Milestone 7).

Unlike every other provider in this package, this one does no fetching. It hands
an instruction to the user's browser through the client-scrape broker and streams
back whatever that browser reports -- so the request to the target site leaves the
*user's* IP address, not the server's.
"""

from app.modules.scraping.providers.client.provider import ClientScraper

__all__ = ["ClientScraper"]
