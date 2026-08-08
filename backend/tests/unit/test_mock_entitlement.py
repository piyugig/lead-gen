"""Unit tests for the mock entitlement adapter (Milestone 6, P3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.auth import Principal
from app.infrastructure.auth import MockEntitlement

pytestmark = pytest.mark.unit

_PRINCIPAL = Principal(user_id="u1", email="u@x.test")
_NOW = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


def _mock(*, active: bool, expires_at: datetime | None) -> MockEntitlement:
    return MockEntitlement(active=active, expires_at=expires_at, clock=lambda: _NOW)


class TestMockEntitlement:
    async def test_active_with_no_expiry(self) -> None:
        ent = await _mock(active=True, expires_at=None).entitlement_for(_PRINCIPAL)
        assert ent.active is True

    async def test_inactive_when_configured_inactive(self) -> None:
        ent = await _mock(active=False, expires_at=None).entitlement_for(_PRINCIPAL)
        assert ent.active is False

    async def test_active_with_a_future_expiry(self) -> None:
        future = _NOW + timedelta(days=1)
        ent = await _mock(active=True, expires_at=future).entitlement_for(_PRINCIPAL)
        assert ent.active is True

    async def test_inactive_when_expired(self) -> None:
        past = _NOW - timedelta(days=1)
        ent = await _mock(active=True, expires_at=past).entitlement_for(_PRINCIPAL)
        assert ent.active is False
        assert ent.expires_at == past  # carried through for the "expired" message

    async def test_an_expiry_exactly_now_is_inactive(self) -> None:
        ent = await _mock(active=True, expires_at=_NOW).entitlement_for(_PRINCIPAL)
        assert ent.active is False
