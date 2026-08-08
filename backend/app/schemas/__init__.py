"""Wire-format DTOs.

These are Pydantic models describing what goes *over the HTTP boundary*. They
are intentionally separate from `app.domain.entities`: the API contract the
Chrome extension depends on must be free to stay stable while the domain model
evolves, and vice versa. The small cost is a mapping function per schema; the
payoff is that a database refactor never silently breaks a client.
"""
