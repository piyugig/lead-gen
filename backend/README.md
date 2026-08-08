# Lead Generator — Backend

The FastAPI service behind the Lead Generator Chrome extension. It scrapes
business leads from pluggable providers, enriches them with email addresses
harvested from the business's own website, and stores them locally in SQLite.

Setup, run and test instructions live in the [project README](../README.md).

## Layout

```
app/
  core/            configuration, logging, exceptions, DI container
  domain/          entities, enums, ports  (plain Python -- no frameworks)
  modules/         feature modules: system (health), scraping
  api/             FastAPI routers, DTO translation, error handling
  schemas/         Pydantic wire-format DTOs
  infrastructure/  adapters: SQLAlchemy, Playwright, httpx, CSV
  common/          shared utilities
tests/
  unit/            fast, isolated
  integration/     drive the real ASGI app
```

## The rule

The dependency arrow points inwards. `domain` imports nothing. `modules` import
`domain` and `core`. `infrastructure` implements the ports `domain` declares.
`api` translates HTTP and holds no business logic. `core/container.py` is the
only place that binds a port to an adapter.

`tests/unit/test_architecture.py` enforces this mechanically — the layering is a
build failure, not a code-review argument.
