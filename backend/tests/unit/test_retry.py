"""Tests for the async retry helper.

The behaviour that matters: only retryable failures are retried, the backoff
schedule is exponential and capped, attempts are bounded, and cancellation is
never swallowed. The clock is injected, so these assert the *schedule* without
spending real time asleep.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest

from app.common import retry as retry_module
from app.common.retry import RetryPolicy, retry_async
from app.core.exceptions import OperationTimeoutError, ValidationError

pytestmark = pytest.mark.unit


class _CapturingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class Recorder:
    """A fake `sleep` that records the delays it was asked to wait, instantly."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def make_operation(
    fail_times: int, *, error: Exception, result: str = "ok"
) -> tuple[Callable[[], Awaitable[str]], dict[str, int]]:
    """An operation that fails `fail_times` times, then returns `result`."""
    calls = {"n": 0}

    async def operation() -> str:
        calls["n"] += 1
        if calls["n"] <= fail_times:
            raise error
        return result

    return operation, calls


class TestRetrySuccess:
    async def test_it_returns_immediately_on_first_success(self) -> None:
        sleep = Recorder()
        operation, calls = make_operation(0, error=OperationTimeoutError())

        result = await retry_async(operation, policy=RetryPolicy(), sleep=sleep)

        assert result == "ok"
        assert calls["n"] == 1
        assert sleep.delays == []

    async def test_it_retries_a_retryable_error_then_succeeds(self) -> None:
        sleep = Recorder()
        operation, calls = make_operation(2, error=OperationTimeoutError())

        result = await retry_async(
            operation,
            policy=RetryPolicy(max_attempts=3),
            sleep=sleep,
            jitter_source=lambda: 0.0,
        )

        assert result == "ok"
        assert calls["n"] == 3
        assert len(sleep.delays) == 2  # slept before each of the two retries


class TestRetryGivesUp:
    async def test_a_non_retryable_error_is_raised_at_once(self) -> None:
        sleep = Recorder()
        # ValidationError is an AppError but not retryable.
        operation, calls = make_operation(1, error=ValidationError("bad"))

        with pytest.raises(ValidationError):
            await retry_async(operation, policy=RetryPolicy(max_attempts=5), sleep=sleep)

        assert calls["n"] == 1
        assert sleep.delays == []

    async def test_a_plain_exception_is_not_retried(self) -> None:
        # Anything that is not an AppError is treated as a bug, not a transient.
        sleep = Recorder()
        operation, calls = make_operation(1, error=RuntimeError("boom"))

        with pytest.raises(RuntimeError):
            await retry_async(operation, policy=RetryPolicy(max_attempts=5), sleep=sleep)

        assert calls["n"] == 1

    async def test_it_raises_the_last_error_when_attempts_run_out(self) -> None:
        sleep = Recorder()
        operation, calls = make_operation(10, error=OperationTimeoutError("still down"))

        with pytest.raises(OperationTimeoutError):
            await retry_async(operation, policy=RetryPolicy(max_attempts=3), sleep=sleep)

        assert calls["n"] == 3
        assert len(sleep.delays) == 2

    async def test_cancellation_is_never_retried(self) -> None:
        sleep = Recorder()

        async def operation() -> str:
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await retry_async(operation, policy=RetryPolicy(max_attempts=5), sleep=sleep)

        assert sleep.delays == []


class TestBackoffSchedule:
    async def test_delays_grow_geometrically_without_jitter(self) -> None:
        sleep = Recorder()
        operation, _ = make_operation(3, error=OperationTimeoutError())

        await retry_async(
            operation,
            policy=RetryPolicy(max_attempts=4, base_delay_seconds=1.0, multiplier=2.0, jitter=0.0),
            sleep=sleep,
            jitter_source=lambda: 0.0,
        )

        assert sleep.delays == [1.0, 2.0, 4.0]

    async def test_the_delay_is_capped(self) -> None:
        sleep = Recorder()
        operation, _ = make_operation(3, error=OperationTimeoutError())

        await retry_async(
            operation,
            policy=RetryPolicy(
                max_attempts=4,
                base_delay_seconds=10.0,
                multiplier=10.0,
                max_delay_seconds=25.0,
                jitter=0.0,
            ),
            sleep=sleep,
            jitter_source=lambda: 0.0,
        )

        assert sleep.delays == [10.0, 25.0, 25.0]

    async def test_jitter_extends_the_delay_within_bounds(self) -> None:
        # A full jitter fraction of 1.0 with jitter=0.2 stretches a 1s wait to 1.2s.
        sleep = Recorder()
        operation, _ = make_operation(1, error=OperationTimeoutError())

        await retry_async(
            operation,
            policy=RetryPolicy(max_attempts=2, base_delay_seconds=1.0, jitter=0.2),
            sleep=sleep,
            jitter_source=lambda: 1.0,
        )

        assert sleep.delays == [1.2]


class TestRetryObservability:
    async def test_each_retry_logs_reason_attempt_and_elapsed_time(self) -> None:
        handler = _CapturingHandler()
        retry_module.logger.addHandler(handler)
        original_level = retry_module.logger.level
        retry_module.logger.setLevel(logging.WARNING)
        try:
            sleep = Recorder()
            # A monotonic clock advancing 1s per read: started=0, then 1s, 2s.
            ticks = iter([0.0, 1.0, 2.0])
            operation, _ = make_operation(2, error=OperationTimeoutError("still down"))

            await retry_async(
                operation,
                policy=RetryPolicy(max_attempts=3),
                sleep=sleep,
                jitter_source=lambda: 0.0,
                clock=lambda: next(ticks),
            )
        finally:
            retry_module.logger.removeHandler(handler)
            retry_module.logger.setLevel(original_level)

        warnings = [record for record in handler.records if record.levelno == logging.WARNING]
        assert len(warnings) == 2

        first, second = warnings[0].__dict__, warnings[1].__dict__
        assert first["attempt"] == 1
        assert first["elapsed_ms"] == 1000.0
        assert "OperationTimeoutError" in first["reason"]

        assert second["attempt"] == 2
        assert second["elapsed_ms"] == 2000.0


class TestPolicyValidation:
    @pytest.mark.parametrize(
        "factory",
        [
            lambda: RetryPolicy(max_attempts=0),
            lambda: RetryPolicy(base_delay_seconds=-1.0),
            lambda: RetryPolicy(jitter=1.5),
            lambda: RetryPolicy(jitter=-0.1),
        ],
    )
    def test_an_invalid_policy_is_rejected(self, factory: Callable[[], RetryPolicy]) -> None:
        with pytest.raises(ValueError):
            factory()
