"""Unit tests for the development HS256 token validator (Milestone 6, P2)."""

from __future__ import annotations

import datetime as dt

import jwt
import pytest

from app.domain.auth import Principal
from app.infrastructure.auth import MockJwtValidator

pytestmark = pytest.mark.unit

# >= 32 bytes so PyJWT does not warn about a short HMAC key.
_SECRET = "unit-test-mock-secret-at-least-32-bytes"


def _token(
    secret: str = _SECRET,
    *,
    sub: str | None = "user-1",
    email: str | None = "a@b.test",
    ttl_hours: float = 1.0,
) -> str:
    """Mint an HS256 token; pass sub=None or email=None to omit that claim."""
    now = dt.datetime.now(tz=dt.UTC)
    claims = {
        "sub": sub,
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + dt.timedelta(hours=ttl_hours)).timestamp()),
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, secret, algorithm="HS256")


class TestMockJwtValidator:
    async def test_a_valid_token_yields_the_principal(self):
        validator = MockJwtValidator(secret=_SECRET)
        principal = await validator.validate(_token())
        assert principal == Principal(user_id="user-1", email="a@b.test")

    async def test_a_token_signed_with_the_wrong_secret_is_rejected(self):
        validator = MockJwtValidator(secret=_SECRET)
        assert await validator.validate(_token(secret="a-different-secret-32-bytes-long!!")) is None

    async def test_an_expired_token_is_rejected(self):
        validator = MockJwtValidator(secret=_SECRET)
        assert await validator.validate(_token(ttl_hours=-1.0)) is None

    async def test_a_token_missing_the_email_claim_is_rejected(self):
        validator = MockJwtValidator(secret=_SECRET)
        assert await validator.validate(_token(email=None)) is None

    async def test_a_token_with_a_blank_email_is_rejected(self):
        validator = MockJwtValidator(secret=_SECRET)
        assert await validator.validate(_token(email="")) is None

    async def test_a_token_missing_the_subject_is_rejected(self):
        validator = MockJwtValidator(secret=_SECRET)
        assert await validator.validate(_token(sub=None)) is None

    async def test_a_malformed_token_is_rejected(self):
        validator = MockJwtValidator(secret=_SECRET)
        assert await validator.validate("not.a.jwt") is None
