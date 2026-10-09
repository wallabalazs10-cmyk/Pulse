"""Failure and fallback tests (TASK 25).

Acceptance: **Pulse never claims success after a failed operation.**

Pure: no database, no provider, no network. Sleep is injected so backoff is
exercised without waiting for it.
"""

from __future__ import annotations

import random

import pytest
from app.common.reliability import (
    BreakerState,
    CircuitBreaker,
    RetryOutcome,
    RetryPolicy,
    RetryReport,
    retry,
)


def _state(breaker: CircuitBreaker) -> BreakerState:
    """Read the state afresh. A property mypy would otherwise keep narrowed
    from the previous assert, although the breaker moved on in between."""
    return breaker.state


class Transient(Exception):
    retryable = True


class Permanent(Exception):
    retryable = False


def retryable(error: BaseException) -> bool:
    return getattr(error, "retryable", False)


async def no_sleep(_: float) -> None:
    """Backoff without the wait."""
    return None


# ---------------------------------------------------------------------------
# Retry only helps where it can
# ---------------------------------------------------------------------------
async def test_a_transient_failure_is_retried_and_succeeds() -> None:
    attempts = 0

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise Transient("blip")
        return "ok"

    report = RetryReport()
    result = await retry(flaky, is_retryable=retryable, report=report, sleep=no_sleep)

    assert result == "ok"
    assert report.attempts == 3
    assert report.outcome is RetryOutcome.SUCCEEDED


async def test_a_permanent_failure_is_not_retried() -> None:
    """Retrying a missing credential delays the error that would fix it."""
    attempts = 0

    async def broken() -> str:
        nonlocal attempts
        attempts += 1
        raise Permanent("misconfigured")

    report = RetryReport()
    with pytest.raises(Permanent):
        await retry(broken, is_retryable=retryable, report=report, sleep=no_sleep)

    assert attempts == 1
    assert report.outcome is RetryOutcome.NOT_RETRYABLE


async def test_attempts_are_bounded() -> None:
    attempts = 0

    async def always_failing() -> str:
        nonlocal attempts
        attempts += 1
        raise Transient("down")

    report = RetryReport()
    with pytest.raises(Transient):
        await retry(
            always_failing,
            is_retryable=retryable,
            policy=RetryPolicy(max_attempts=4),
            report=report,
            sleep=no_sleep,
        )

    assert attempts == 4
    assert report.outcome is RetryOutcome.ATTEMPTS_EXHAUSTED


async def test_the_original_error_is_re_raised() -> None:
    """Retrying must be invisible to the caller's error handling."""

    async def failing() -> str:
        raise Transient("the original message")

    with pytest.raises(Transient, match="the original message"):
        await retry(failing, is_retryable=retryable, sleep=no_sleep)


# ---------------------------------------------------------------------------
# A retry must never duplicate a side effect
# ---------------------------------------------------------------------------
async def test_a_non_idempotent_operation_is_attempted_exactly_once() -> None:
    """A retried send is how a user gets two emails."""
    attempts = 0

    async def sends_something() -> str:
        nonlocal attempts
        attempts += 1
        raise Transient("timeout after sending")

    report = RetryReport()
    with pytest.raises(Transient):
        await retry(
            sends_something,
            is_retryable=retryable,
            idempotent=False,
            report=report,
            sleep=no_sleep,
        )

    assert attempts == 1
    assert report.outcome is RetryOutcome.NOT_IDEMPOTENT


def test_idempotence_is_an_explicit_parameter() -> None:
    """A caller wrapping a send has to say so; a silent default sends twice."""
    import inspect

    assert "idempotent" in inspect.signature(retry).parameters


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------
def test_the_first_attempt_does_not_wait() -> None:
    assert RetryPolicy().delay_for(1) == 0.0


def test_backoff_grows_exponentially() -> None:
    policy = RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.0)

    assert policy.delay_for(2) == 1.0
    assert policy.delay_for(3) == 2.0
    assert policy.delay_for(4) == 4.0


def test_backoff_is_capped() -> None:
    policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=3.0, jitter_ratio=0)

    assert policy.delay_for(10) == 3.0


def test_jitter_spreads_retries() -> None:
    """Without it, every client that failed retries in lockstep on recovery."""
    policy = RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.3)
    rng = random.Random(1)

    delays = {round(policy.delay_for(3, rng=rng), 6) for _ in range(20)}

    assert len(delays) > 1


def test_jitter_is_symmetric_around_the_nominal_delay() -> None:
    """Additive jitter would make the average backoff quietly longer."""
    policy = RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.5)
    rng = random.Random(7)

    samples = [policy.delay_for(2, rng=rng) for _ in range(500)]
    average = sum(samples) / len(samples)

    assert 0.9 < average < 1.1


async def test_the_deadline_stops_retrying_early() -> None:
    """Better to fail now than to sleep and fail later."""
    attempts = 0

    async def slow_failure() -> str:
        nonlocal attempts
        attempts += 1
        raise Transient("down")

    report = RetryReport()
    with pytest.raises(Transient):
        await retry(
            slow_failure,
            is_retryable=retryable,
            policy=RetryPolicy(max_attempts=10, base_delay_seconds=5.0, deadline_seconds=0.001),
            report=report,
            sleep=no_sleep,
        )

    assert attempts < 10
    assert report.outcome is RetryOutcome.DEADLINE_EXCEEDED


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
def test_the_breaker_opens_after_repeated_failures() -> None:
    breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=60)

    for _ in range(3):
        breaker.record_failure()

    assert _state(breaker) is BreakerState.OPEN
    assert breaker.allows_request() is False


def test_a_success_resets_the_failure_count() -> None:
    breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=60)
    breaker.record_failure()
    breaker.record_failure()

    breaker.record_success()
    breaker.record_failure()

    assert breaker.allows_request() is True


def test_the_breaker_probes_after_the_cooldown() -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10)
    breaker._clock = clock

    breaker.record_failure()
    breaker.record_failure()
    assert _state(breaker) is BreakerState.OPEN

    clock.advance(11)

    assert breaker.allows_request() is True
    assert _state(breaker) is BreakerState.HALF_OPEN


def test_probes_must_succeed_before_traffic_returns() -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, probe_successes_required=2)
    breaker._clock = clock
    breaker.record_failure()
    breaker.record_failure()
    clock.advance(11)
    breaker.allows_request()

    breaker.record_success()
    assert _state(breaker) is BreakerState.HALF_OPEN

    breaker.record_success()
    assert _state(breaker) is BreakerState.CLOSED


def test_a_failed_probe_reopens_the_breaker() -> None:
    """A provider still broken must not take the full load again."""
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10)
    breaker._clock = clock
    breaker.record_failure()
    breaker.record_failure()
    clock.advance(11)
    breaker.allows_request()

    breaker.record_failure()
    breaker.record_failure()

    assert _state(breaker) is BreakerState.OPEN


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


# ---------------------------------------------------------------------------
# ACCEPTANCE: success is never the default
# ---------------------------------------------------------------------------
def test_no_result_type_defaults_to_success() -> None:
    """Every outcome must be stated, never assumed.

    A result whose success field defaults to True reports success for an
    operation that never ran.
    """
    from app.model_gateway.contracts import ModelResponse
    from app.tools.contracts import ToolResult

    assert "success" not in ToolResult.__dataclass_fields__
    assert ToolResult.__dataclass_fields__["verified"].default is False
    assert "error" not in ModelResponse.__dataclass_fields__


def test_a_tool_result_requires_verification_for_success() -> None:
    from uuid import uuid4

    from app.tools.contracts import ToolOutcome, ToolResult

    unverified = ToolResult(
        operation_id=uuid4(), tool_id="x", outcome=ToolOutcome.SUCCESS, verified=False
    )

    assert unverified.succeeded is False


def test_retry_reports_why_it_gave_up() -> None:
    """A failure after retrying must be diagnosable, not just failed."""
    assert set(RetryOutcome) >= {
        RetryOutcome.NOT_RETRYABLE,
        RetryOutcome.ATTEMPTS_EXHAUSTED,
        RetryOutcome.DEADLINE_EXCEEDED,
        RetryOutcome.NOT_IDEMPOTENT,
    }
