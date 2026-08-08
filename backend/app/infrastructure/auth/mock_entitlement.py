"""A configuration-driven entitlement adapter for development (Milestone 6, P3).

Stands in for the real NQD entitlement source while it is being wired. It answers
the subscription check from two config values -- a global active flag and an
optional expiry -- so the enforcement pipeline (an authenticated user with no
active subscription gets 402) can be built and tested before NQD is available:

* default (active, no expiry) -> every signed-in user is subscribed,
* ``mock_subscription_active=false`` -> simulate a user who never subscribed,
* ``mock_subscription_expires_at`` in the past -> simulate a lapsed subscription.

The production adapter will instead read each user's real subscription (a token
claim, a `/me/entitlements` call, or a mirrored webhook); both implement
`EntitlementPort`, so swapping them changes no route.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.domain.auth import Entitlement, Principal
from app.domain.ports.auth import EntitlementPort

_MOCK_PLAN = "mock"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class MockEntitlement(EntitlementPort):
    """Returns the same configured entitlement for every caller (development only)."""

    def __init__(
        self,
        *,
        active: bool,
        expires_at: datetime | None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._active = active
        self._expires_at = expires_at
        self._clock = clock

    async def entitlement_for(self, principal: Principal) -> Entitlement:
        expired = self._expires_at is not None and self._expires_at <= self._clock()
        return Entitlement(
            active=self._active and not expired,
            plan=_MOCK_PLAN,
            expires_at=self._expires_at,
        )
