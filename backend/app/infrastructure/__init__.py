"""Infrastructure adapters: the replaceable half of the system.

Every concrete technology lives here -- SQLAlchemy, Playwright, httpx, the CSV
writer -- each implementing a port declared in `app.domain.ports`. Nothing in
`app.domain` or `app.modules` imports this package directly; they receive an
adapter through the container and see only the interface.

Populated from Step 2 onwards:

    db/           -- engine, session, ORM models, Alembic migrations
    repositories/ -- LeadRepositoryPort, JobRepositoryPort implementations
    browser/      -- the Playwright browser manager
    http/         -- the async HTTP client used by website enrichment
    export/       -- the CSV exporter
"""
