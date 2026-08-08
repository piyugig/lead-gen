"""The Playwright browser adapter (Step 3).

Exposes `PlaywrightBrowser`, the concrete `BrowserPort` the scraper providers
render pages with. Constructed and owned by the container, which starts it
lazily and stops it on shutdown.
"""

from app.infrastructure.browser.playwright_browser import PlaywrightBrowser

__all__ = ["PlaywrightBrowser"]
