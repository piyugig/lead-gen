"""Authentication domain types.

`Principal` is who a validated token says the caller is -- the identity the API
attaches to a request once a bearer token checks out. It carries only what the
application needs downstream (a stable user id and the email), independent of how
the token was issued or verified; that "how" lives in an adapter behind
`TokenValidatorPort`. Kept in the domain (pure, stdlib-only) so ports and services
can speak in terms of an authenticated user without importing any auth machinery.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class Principal:
    """An authenticated caller: a stable identity plus their email.

    `user_id` is the token's subject -- the stable key a user's data is scoped by
    (Milestone 6 multi-tenancy). `email` is carried for display and because the
    subscription check keys on the identity.
    """

    user_id: str
    email: str


@dataclass(frozen=True, slots=True)
class Entitlement:
    """Whether an authenticated caller may use the service, and until when.

    Produced by `EntitlementPort` from the caller's NQD subscription (mocked while
    NQD's entitlement surface is being wired). `active` is the single gate the API
    enforces: an authenticated user with `active=False` is refused with 402. The
    `plan`/`expires_at` are carried for messaging -- e.g. telling the user their
    subscription lapsed rather than that they never had one.
    """

    active: bool
    plan: str | None = None
    expires_at: datetime | None = None
