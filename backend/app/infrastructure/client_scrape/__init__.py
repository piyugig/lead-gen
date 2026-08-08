"""In-process implementation of the client-scrape broker (Milestone 7).

Holds the live state of scrapes being executed by users' browsers. Nothing here
is persisted: a task is meaningful only while both the job that opened it and the
browser executing it are alive, so a restart correctly forgets every one of them.
"""

from app.infrastructure.client_scrape.broker import InMemoryClientScrapeBroker

__all__ = ["InMemoryClientScrapeBroker"]
