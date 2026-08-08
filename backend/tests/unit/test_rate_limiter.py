"""Unit tests for the token-bucket rate limiter (Milestone 6, P4.2)."""

from __future__ import annotations

import pytest

from app.common.rate_limiter import RateLimiter

pytestmark = pytest.mark.unit


def test_allows_up_to_capacity_then_blocks() -> None:
    limiter = RateLimiter(capacity=2, refill_per_second=0.0, clock=lambda: 0.0)
    assert limiter.allow("u") is True
    assert limiter.allow("u") is True
    assert limiter.allow("u") is False


def test_refills_over_time() -> None:
    now = [0.0]
    limiter = RateLimiter(capacity=1, refill_per_second=1.0, clock=lambda: now[0])
    assert limiter.allow("u") is True
    assert limiter.allow("u") is False
    now[0] = 1.0  # one second -> one token back
    assert limiter.allow("u") is True


def test_keys_are_independent() -> None:
    limiter = RateLimiter(capacity=1, refill_per_second=0.0, clock=lambda: 0.0)
    assert limiter.allow("a") is True
    assert limiter.allow("b") is True  # b has its own bucket
    assert limiter.allow("a") is False
