"""The authentication port.

Turns a bearer token into an authenticated `Principal`. The application depends
only on this interface: whether a token is a development HS256 JWT verified with a
shared secret, or an NQD-issued RS256 token verified against NQD's JWKS, is an
adapter detail in `app.infrastructure.auth`. That is what lets the mock validator
(built first) be swapped for the real NQD validator without touching a route.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.auth import Entitlement, Principal


class TokenValidatorPort(ABC):
    """Validates a bearer token and resolves the caller's identity."""

    @abstractmethod
    async def validate(self, token: str) -> Principal | None:
        """Return the `Principal` a valid token identifies, or `None`.

        `None` is returned for any token that is invalid, expired, or missing the
        required identity claims -- a single "not authenticated" outcome. The port
        carries no HTTP knowledge; the API layer maps a `None` to 401.
        """


class EntitlementPort(ABC):
    """Resolves whether an authenticated caller has an active subscription.

    Kept separate from `TokenValidatorPort` because identity and entitlement answer
    different questions (who are you vs may you use this) and, for NQD, come from
    different places -- the token proves identity, while the subscription state may
    be a token claim, a `/me/entitlements` call, or a mirrored webhook. The API maps
    an inactive entitlement to 402; the mock adapter drives it from configuration.
    """

    @abstractmethod
    async def entitlement_for(self, principal: Principal) -> Entitlement:
        """Return the caller's subscription entitlement (active flag + metadata)."""
