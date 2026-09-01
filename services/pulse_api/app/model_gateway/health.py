"""Provider health and the circuit breaker.

Brain v0.4 §34-§35. A provider that is failing should receive less traffic
until it recovers, and one that is failing repeatedly should receive none for a
while — retrying into a dead provider turns one outage into a queue of timed-out
user requests.

The breaker is deliberately simple and observable:

``CLOSED``     normal. Consecutive failures are counted.
``OPEN``       threshold reached. Calls are refused immediately with
               ``CIRCUIT_OPEN`` — refused *fast*, which is the point: a user
               waiting 30 seconds for a timeout is worse served than one told
               straight away that something is wrong.
``HALF_OPEN``  cooldown elapsed. A limited number of probe calls are allowed
               through. Traffic returns only after they succeed, so a provider
               that is still broken re-opens the breaker instead of taking the
               full load again.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Final

from app.model_gateway.contracts import HealthState

#: Consecutive failures before the breaker opens.
DEFAULT_FAILURE_THRESHOLD: Final = 5

#: How long the breaker stays open before probing.
DEFAULT_COOLDOWN_SECONDS: Final = 30.0

#: Successful probes required in HALF_OPEN before returning to CLOSED.
DEFAULT_PROBE_SUCCESSES: Final = 2

#: Failures within the sample window that make a provider DEGRADED rather than
#: healthy. Degraded still receives traffic — it is a signal, not a gate.
DEGRADED_FAILURE_RATIO: Final = 0.3

_SAMPLE_SIZE: Final = 20


@dataclass(slots=True)
class HealthSnapshot:
    """What the router and telemetry see."""

    state: HealthState
    consecutive_failures: int
    failure_ratio: float
    opened_at: float | None
    total_calls: int


@dataclass(slots=True)
class CircuitBreaker:
    """Tracks one provider's health.

    Not thread-safe by design: one instance per gateway, and the gateway is
    used from a single event loop. Adding a lock here would be cargo cult.
    """

    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS
    probe_successes_required: int = DEFAULT_PROBE_SUCCESSES

    _state: HealthState = field(default=HealthState.HEALTHY, init=False)
    _consecutive_failures: int = field(default=0, init=False)
    _probe_successes: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)
    _recent: list[bool] = field(default_factory=list, init=False)
    _total_calls: int = field(default=0, init=False)

    # ------------------------------------------------------------------
    @property
    def state(self) -> HealthState:
        """Current state, re-evaluated for cooldown expiry."""
        if self._state is HealthState.UNAVAILABLE and self._cooldown_elapsed():
            # Move to probing lazily rather than needing a background timer.
            self._state = HealthState.DEGRADED
            self._probe_successes = 0
        return self._state

    def allows_request(self) -> bool:
        """Whether a call may proceed."""
        return self.state is not HealthState.UNAVAILABLE

    def record_success(self) -> None:
        self._total_calls += 1
        self._remember(True)
        self._consecutive_failures = 0

        if self._state is HealthState.DEGRADED:
            self._probe_successes += 1
            if self._probe_successes >= self.probe_successes_required:
                self._close()
            return

        if self._failure_ratio() < DEGRADED_FAILURE_RATIO:
            self._state = HealthState.HEALTHY

    def record_failure(self) -> None:
        self._total_calls += 1
        self._remember(False)
        self._consecutive_failures += 1
        self._probe_successes = 0

        if self._consecutive_failures >= self.failure_threshold:
            self._open()
        elif self._failure_ratio() >= DEGRADED_FAILURE_RATIO:
            self._state = HealthState.DEGRADED

    def snapshot(self) -> HealthSnapshot:
        return HealthSnapshot(
            state=self.state,
            consecutive_failures=self._consecutive_failures,
            failure_ratio=round(self._failure_ratio(), 3),
            opened_at=self._opened_at,
            total_calls=self._total_calls,
        )

    def reset(self) -> None:
        self._close()
        self._recent.clear()

    # ------------------------------------------------------------------
    def _open(self) -> None:
        self._state = HealthState.UNAVAILABLE
        self._opened_at = time.monotonic()

    def _close(self) -> None:
        self._state = HealthState.HEALTHY
        self._consecutive_failures = 0
        self._probe_successes = 0
        self._opened_at = None

    def _cooldown_elapsed(self) -> bool:
        if self._opened_at is None:
            return True
        return (time.monotonic() - self._opened_at) >= self.cooldown_seconds

    def _remember(self, ok: bool) -> None:
        self._recent.append(ok)
        if len(self._recent) > _SAMPLE_SIZE:
            del self._recent[0]

    def _failure_ratio(self) -> float:
        if not self._recent:
            return 0.0
        return self._recent.count(False) / len(self._recent)


__all__ = [
    "DEFAULT_COOLDOWN_SECONDS",
    "DEFAULT_FAILURE_THRESHOLD",
    "DEGRADED_FAILURE_RATIO",
    "CircuitBreaker",
    "HealthSnapshot",
]
