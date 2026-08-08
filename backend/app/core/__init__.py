"""Cross-cutting concerns: configuration, logging, errors, and the DI container.

Nothing in this package may import from `app.api`, `app.modules` or
`app.infrastructure` -- the dependency arrow points inwards only.
"""
