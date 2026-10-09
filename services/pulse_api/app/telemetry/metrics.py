"""Latency, error and provider-health metrics.

In-process and deliberately small. The MVP needs to answer "is this slow?",
"is this failing?" and "which layer?" — not to be a metrics platform. A real
backend arrives with the telemetry stack; this keeps the call sites stable so
that swap does not touch every module.

**Metrics carry no user content.** Every label is a category chosen from a
fixed set — a component name, an outcome, a provider id. Labels are the classic
way private data leaks into observability, because they look like metadata
right up until someone labels a counter with a search query.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from types import TracebackType
from typing import Final

#: Latency buckets in milliseconds. Chosen around what a person notices:
#: 100ms feels instant, 500ms feels responsive, 2s feels slow, 10s feels broken.
LATENCY_BUCKETS_MS: Final[tuple[float, ...]] = (
    50,
    100,
    250,
    500,
    1_000,
    2_000,
    5_000,
    10_000,
    30_000,
)

#: Label values are bounded to keep cardinality finite. An unbounded label set
#: is how a metrics store becomes a log store by accident.
MAX_LABEL_LENGTH: Final = 64


@dataclass(slots=True)
class Histogram:
    """Bucketed durations plus a running total."""

    counts: dict[float, int] = field(default_factory=lambda: defaultdict(int))
    total_ms: float = 0.0
    observations: int = 0

    def observe(self, duration_ms: float) -> None:
        self.observations += 1
        self.total_ms += duration_ms
        for bucket in LATENCY_BUCKETS_MS:
            if duration_ms <= bucket:
                self.counts[bucket] += 1
                return
        self.counts[float("inf")] += 1

    @property
    def average_ms(self) -> float:
        return self.total_ms / self.observations if self.observations else 0.0


class MetricsRegistry:
    """Counters and histograms for one process.

    Not thread-safe by design: the service runs on one event loop, and a lock
    here would be cargo cult. A metrics backend that needs locking will bring
    its own.
    """

    __slots__ = ("_counters", "_gauges", "_histograms")

    def __init__(self) -> None:
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._histograms: dict[tuple[str, tuple[tuple[str, str], ...]], Histogram] = {}
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}

    # ------------------------------------------------------------------
    def increment(self, name: str, *, amount: int = 1, **labels: str) -> None:
        self._counters[(name, _labels(labels))] += amount

    def observe(self, name: str, duration_ms: float, **labels: str) -> None:
        key = (name, _labels(labels))
        histogram = self._histograms.get(key)
        if histogram is None:
            histogram = Histogram()
            self._histograms[key] = histogram
        histogram.observe(duration_ms)

    def set_gauge(self, name: str, value: float, **labels: str) -> None:
        """Record a current value, such as a provider's health state."""
        self._gauges[(name, _labels(labels))] = value

    def timer(self, name: str, **labels: str) -> _Timer:
        """Times a block and records it, including when it raises.

        Recording on failure matters: a request that times out is precisely the
        one whose latency you want, and a timer that only fires on success
        makes an outage look like an absence of traffic.
        """
        return _Timer(self, name, labels)

    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, object]:
        """A readable view. Safe to log -- labels are bounded categories."""
        return {
            "counters": {
                _render(name, labels): value
                for (name, labels), value in sorted(
                    self._counters.items(), key=lambda item: item[0][0]
                )
            },
            "latency": {
                _render(name, labels): {
                    "count": histogram.observations,
                    "average_ms": round(histogram.average_ms, 2),
                }
                for (name, labels), histogram in sorted(
                    self._histograms.items(), key=lambda item: item[0][0]
                )
            },
            "gauges": {
                _render(name, labels): value
                for (name, labels), value in sorted(
                    self._gauges.items(), key=lambda item: item[0][0]
                )
            },
        }

    def reset(self) -> None:
        self._counters.clear()
        self._histograms.clear()
        self._gauges.clear()


class _Timer:
    __slots__ = ("_labels", "_name", "_registry", "_started")

    def __init__(self, registry: MetricsRegistry, name: str, labels: dict[str, str]) -> None:
        self._registry = registry
        self._name = name
        self._labels = labels
        self._started = 0.0

    def __enter__(self) -> _Timer:
        self._started = time.monotonic()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        elapsed_ms = (time.monotonic() - self._started) * 1000
        self._registry.observe(
            self._name,
            elapsed_ms,
            **self._labels,
            outcome="error" if exc_type is not None else "ok",
        )


def _labels(labels: dict[str, str]) -> tuple[tuple[str, str], ...]:
    """Normalise labels into a hashable, bounded key."""
    return tuple(
        sorted(
            (name, str(value)[:MAX_LABEL_LENGTH])
            for name, value in labels.items()
            if value is not None
        )
    )


def _render(name: str, labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return name
    rendered = ",".join(f"{key}={value}" for key, value in labels)
    return f"{name}{{{rendered}}}"


#: Process-wide registry.
metrics: Final = MetricsRegistry()

# Metric names, declared so call sites cannot drift apart by typo.
REQUEST_LATENCY: Final = "http_request_ms"
REQUEST_COUNT: Final = "http_requests"
REQUEST_ERRORS: Final = "http_errors"

#: Time from accepting a turn to the first token reaching the client.
#:
#: The metric that matters most for perceived speed. Total turn duration is a
#: poor proxy: a long answer that starts instantly feels fast, and a short one
#: that stalls for three seconds feels broken. Master §10 asks for fast
#: perceived acknowledgement, which is this number and not the other one.
TIME_TO_FIRST_TOKEN: Final = "time_to_first_token_ms"  # noqa: S105  # a metric name, not a secret

#: Whole-turn duration, kept separately rather than instead.
TURN_DURATION: Final = "turn_duration_ms"

#: Model router selection cost. Named in the TASK 28 scope as routing overhead;
#: it is pure CPU, so if it ever shows up next to a provider call something is
#: wrong with the scoring rather than with the network.
ROUTING_OVERHEAD: Final = "model_routing_ms"
PROVIDER_HEALTH: Final = "provider_health"
TOOL_INVOCATIONS: Final = "tool_invocations"

#: Post-commit memory indexing, labelled by outcome (INDEXED / SKIPPED / FAILED).
MEMORY_INDEXING: Final = "memory_indexing"
MEMORY_INDEXING_LATENCY: Final = "memory_indexing_ms"


def record_provider_health(provider: str, *, healthy: bool, component: str) -> None:
    """Record a provider's health as a gauge.

    A number rather than a string so it can be alerted on: "is anything zero?"
    is a question a metrics backend can answer, and "is any label 'UNAVAILABLE'"
    is not.
    """
    metrics.set_gauge(
        PROVIDER_HEALTH, 1.0 if healthy else 0.0, provider=provider, component=component
    )


__all__ = [
    "LATENCY_BUCKETS_MS",
    "MEMORY_INDEXING",
    "MEMORY_INDEXING_LATENCY",
    "PROVIDER_HEALTH",
    "REQUEST_COUNT",
    "REQUEST_ERRORS",
    "REQUEST_LATENCY",
    "ROUTING_OVERHEAD",
    "TIME_TO_FIRST_TOKEN",
    "TOOL_INVOCATIONS",
    "TURN_DURATION",
    "Histogram",
    "MetricsRegistry",
    "metrics",
    "record_provider_health",
]
