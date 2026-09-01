"""Retry policy and circuit breaking.

Five subsystems already classify their failures as retryable or not. Until now
nothing acted on that classification — every gateway carried the flag and every
caller ignored it, so a transient blip and a permanent misconfiguration failed
identically.

**The rule that shapes this module: a retry must never turn one failure into
two side effects.** Retrying a read is free; retrying a send is how a user gets
two emails. So retry is opt-in per call and refuses non-idempotent work
outright, rather than being a decorator anyone can sprinkle on.

Three guards, each preventing a distinct way retries make things worse:

* **Only retryable failures are retried.** Retrying a missing credential wastes
  the user's time to reach the same answer, and delays the error that would let
  someone fix it.
* **A total deadline caps the whole attempt.** A user waiting forty seconds
  through three backoffs is worse served than one told quickly that it failed.
* **Backoff is jittered.** Without jitter, every client that failed during an
  outage retries in lockstep the moment it ends, and the recovering provider is
  knocked over by its own users.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, TypeVar

T = TypeVar("T")

#: Attempts including the first. Two retries is the point of diminishing
#: returns: a provider that failed three times in a few seconds is having an
#: outage, not a blip, and the circuit breaker is the right response.
DEFAULT_MAX_ATTEMPTS: Final = 3

#: First backoff, doubling thereafter.
DEFAULT_BASE_DELAY_SECONDS: Final = 0.25
DEFAULT_MAX_DELAY_SECONDS: Final = 4.0

#: Ceiling on the whole operation, retries included.
DEFAULT_DEADLINE_SECONDS: Final = 12.0

#: Proportion of each delay randomised.
JITTER_RATIO: Final = 0.3


class RetryOutcome(StrEnum):
    """Why retrying stopped. Reported so a failure is diagnosable."""

    SUCCEEDED = "SUCCEEDED"
    NOT_RETRYABLE = "NOT_RETRYABLE"
    ATTEMPTS_EXHAUSTED = "ATTEMPTS_EXHAUSTED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    NOT_IDEMPOTENT = "NOT_IDEMPOTENT"
    """The operation has side effects, so it was attempted exactly once."""


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How many times, how long apart, and for how long in total."""

    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    base_delay_seconds: float = DEFAULT_BASE_DELAY_SECONDS
    max_delay_seconds: float = DEFAULT_MAX_DELAY_SECONDS
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS
    jitter_ratio: float = JITTER_RATIO

    def delay_for(self, attempt: int, *, rng: random.Random | None = None) -> float:
        """Backoff before ``attempt`` (1-based), exponential with jitter.

        Jitter is symmetric around the nominal delay rather than added to it,
        so the average backoff is what the configuration says rather than
        quietly 15% longer.
        """
        if attempt <= 1:
            return 0.0
        nominal = min(
            self.max_delay_seconds,
            self.base_delay_seconds * (2 ** (attempt - 2)),
        )
        spread = nominal * self.jitter_ratio
        source = rng or random
        return max(0.0, nominal + source.uniform(-spread, spread))


@dataclass(slots=True)
class RetryReport:
    """What happened across attempts."""

    attempts: int = 0
    outcome: RetryOutcome = RetryOutcome.SUCCEEDED
    elapsed_seconds: float = 0.0


async def retry(
    operation: Callable[[], Awaitable[T]],
    *,
    is_retryable: Callable[[BaseException], bool],
    policy: RetryPolicy | None = None,
    idempotent: bool = True,
    report: RetryReport | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> T:
    """Run ``operation``, retrying transient failures.

    ``idempotent`` defaults to ``True`` because the overwhelming majority of
    retried calls are reads, but it is an explicit parameter rather than an
    assumption: a caller wrapping a send has to say so, and saying so disables
    retrying entirely. A silent default would eventually send something twice.

    Re-raises the last exception when it gives up, so the caller's own error
    handling and messages are unchanged — retrying is invisible on failure
    except in ``report``.
    """
    settings = policy or RetryPolicy()
    tracker = report if report is not None else RetryReport()
    pause = sleep or asyncio.sleep
    loop = asyncio.get_running_loop()
    started = loop.time()

    attempt = 0
    while True:
        attempt += 1
        tracker.attempts = attempt
        try:
            result = await operation()
        except BaseException as error:  # noqa: BLE001 - re-raised below
            tracker.elapsed_seconds = loop.time() - started

            if not idempotent:
                # Attempted exactly once. A retried side effect is worse than
                # a failed one, because the user cannot see the duplicate.
                tracker.outcome = RetryOutcome.NOT_IDEMPOTENT
                raise
            if not is_retryable(error):
                tracker.outcome = RetryOutcome.NOT_RETRYABLE
                raise
            if attempt >= settings.max_attempts:
                tracker.outcome = RetryOutcome.ATTEMPTS_EXHAUSTED
                raise

            delay = settings.delay_for(attempt + 1)
            if tracker.elapsed_seconds + delay >= settings.deadline_seconds:
                # Better to fail now than to sleep and fail later: the user is
                # waiting either way, and the extra wait buys nothing.
                tracker.outcome = RetryOutcome.DEADLINE_EXCEEDED
                raise

            await pause(delay)
            continue

        tracker.elapsed_seconds = loop.time() - started
        tracker.outcome = RetryOutcome.SUCCEEDED
        return result


# ---------------------------------------------------------------------------
# Circuit breaking
# ---------------------------------------------------------------------------


class BreakerState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


@dataclass(slots=True)
class CircuitBreaker:
    """Refuses fast once a dependency is repeatedly failing.

    Generic, so a third subsystem does not need a third copy. The Model and
    Embedding gateways keep their own for now: they are working and tested, and
    rewriting them would put churn in this task that TASK 25 does not need.
    Migrating them is worth doing, and is recorded rather than done here.

    Not thread-safe by design — one instance per gateway, one event loop.
    """

    failure_threshold: int = 5
    cooldown_seconds: float = 30.0
    probe_successes_required: int = 2

    _state: BreakerState = field(default=BreakerState.CLOSED, init=False)
    _failures: int = field(default=0, init=False)
    _probes: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)
    _clock: Callable[[], float] = field(default=None, init=False)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self._clock is None:
            import time

            self._clock = time.monotonic

    @property
    def state(self) -> BreakerState:
        """Current state, re-evaluated lazily for cooldown expiry.

        Lazy rather than timer-driven so the breaker needs no background task
        and behaves identically whether or not anything is calling it.
        """
        if self._state is BreakerState.OPEN and self._cooldown_elapsed():
            self._state = BreakerState.HALF_OPEN
            self._probes = 0
        return self._state

    def allows_request(self) -> bool:
        return self.state is not BreakerState.OPEN

    def record_success(self) -> None:
        self._failures = 0
        if self._state is BreakerState.HALF_OPEN:
            self._probes += 1
            if self._probes >= self.probe_successes_required:
                self._close()
            return
        self._state = BreakerState.CLOSED

    def record_failure(self) -> None:
        self._failures += 1
        self._probes = 0
        if self._failures >= self.failure_threshold:
            self._state = BreakerState.OPEN
            self._opened_at = self._clock()

    def reset(self) -> None:
        self._close()

    def _close(self) -> None:
        self._state = BreakerState.CLOSED
        self._failures = 0
        self._probes = 0
        self._opened_at = None

    def _cooldown_elapsed(self) -> bool:
        if self._opened_at is None:
            return True
        return (self._clock() - self._opened_at) >= self.cooldown_seconds


__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "JITTER_RATIO",
    "BreakerState",
    "CircuitBreaker",
    "RetryOutcome",
    "RetryPolicy",
    "RetryReport",
    "retry",
]
