"""Performance regression tests (TASK 28).

Guards the two defects this task fixed, plus the CPU budgets that keep Pulse's
own work negligible next to a provider call.

Pure: no database, no provider.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from uuid import UUID

from app.context.budget import allocate
from app.context.contracts import ContextItem, ContextLayer
from app.security.rate_limit import SWEEP_INTERVAL, RateLimiter


# ---------------------------------------------------------------------------
# Defect 1: the history window fetched the wrong end of the conversation
# ---------------------------------------------------------------------------
def test_the_repository_offers_a_tail_fetch() -> None:
    """Fetching ascending with a limit returns the *oldest* rows.

    A caller slicing `[-20:]` off that gets the twenty oldest-of-the-first-N and
    never sees anything recent once a conversation passes the limit.
    """
    from app.conversation.repository import ConversationRepository

    assert hasattr(ConversationRepository, "list_recent_turns")


def test_the_tail_fetch_orders_descending_then_reverses() -> None:
    """Descending in SQL is the only way to get the tail; reversed for reading."""
    import inspect

    from app.conversation.repository import ConversationRepository

    source = inspect.getsource(ConversationRepository.list_recent_turns)

    assert "order by t.created_at desc" in source
    assert "reversed(rows)" in source


def test_neither_caller_slices_a_larger_fetch() -> None:
    """Regression: both call sites must request the window, not trim one."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app"
    service = (root / "conversation" / "service.py").read_text(encoding="utf-8")
    engine = (root / "context" / "engine.py").read_text(encoding="utf-8")

    assert "list_recent_turns" in service
    assert "list_recent_turns" in engine
    assert "history[-self._history_window :]" not in service
    assert "turns[-limit:]" not in engine
    assert "limit=200" not in engine


# ---------------------------------------------------------------------------
# Defect 2: rate limiter buckets were never evicted
# ---------------------------------------------------------------------------
def test_idle_buckets_are_evicted() -> None:
    """Otherwise the dict grows for the life of the process — a slow outage."""
    limiter = RateLimiter({"default": (120, 0.05)})
    for index in range(SWEEP_INTERVAL * 3):
        limiter.check(f"user-{index}")

    time.sleep(0.06)
    for _ in range(SWEEP_INTERVAL):
        limiter.check("active")

    assert limiter.tracked_identities < 100


def test_active_identities_survive_eviction() -> None:
    limiter = RateLimiter({"default": (120, 60.0)})
    for index in range(2_000):
        limiter.check(f"user-{index}")

    assert limiter.tracked_identities == 2_000


def test_eviction_does_not_reset_an_active_limit() -> None:
    """A swept limiter must not hand a blocked caller a fresh allowance."""
    limiter = RateLimiter({"default": (2, 60.0)})
    limiter.check("user-1")
    limiter.check("user-1")
    for index in range(SWEEP_INTERVAL):
        limiter.check(f"filler-{index}")

    assert limiter.check("user-1").allowed is False


# ---------------------------------------------------------------------------
# CPU budgets
# ---------------------------------------------------------------------------
def measure(operation: Callable[[], object], iterations: int) -> float:
    """Median microseconds per operation over five runs."""
    import statistics

    operation()  # warm
    samples = []
    for _ in range(5):
        started = time.perf_counter()
        for _ in range(iterations):
            operation()
        samples.append((time.perf_counter() - started) / iterations * 1e6)
    return statistics.median(samples)


def test_the_rate_limit_check_is_cheap_at_the_production_limit() -> None:
    """The prune is proportional to requests *in the window*, not to users.

    At the shipped limit of 120 that is at most 120 timestamps. A far larger
    limit would make each check measurably slower, which is worth knowing
    before anyone raises it.
    """
    limiter = RateLimiter({"default": (120, 60.0)})

    per_op = measure(lambda: limiter.check("user-1"), 20_000)

    assert per_op < 25.0, f"{per_op:.2f} us/op"


def test_context_allocation_is_cheap_for_a_realistic_bundle() -> None:
    items = [
        ContextItem(layer=ContextLayer.ACTIVE_CONVERSATION, text="what did I say?"),
        *[
            ContextItem(
                layer=ContextLayer.RECENT_HISTORY,
                text="turn " + "x" * 180,
                source_id=UUID(int=i),
            )
            for i in range(12)
        ],
        *[
            ContextItem(
                layer=ContextLayer.LONG_TERM_MEMORY,
                text="memory " + "y" * 120,
                source_id=UUID(int=50 + i),
            )
            for i in range(5)
        ],
    ]

    per_op = measure(lambda: allocate(list(items), budget_tokens=2000), 2_000)

    # Generous: it runs once per turn, against a network call of 300ms+.
    assert per_op < 1_000.0, f"{per_op:.2f} us/op"


def test_permission_evaluation_is_effectively_free() -> None:
    """It runs on every capability check, so it must not be a cost centre."""
    from app.permissions.capabilities import Capability, PermissionState, evaluate

    per_op = measure(lambda: evaluate(Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS), 20_000)

    assert per_op < 10.0, f"{per_op:.2f} us/op"


# ---------------------------------------------------------------------------
# Instrumentation exists for the stages TASK 28 names
# ---------------------------------------------------------------------------
def test_time_to_first_token_is_measured() -> None:
    """Total turn duration is a poor proxy for perceived speed."""
    from pathlib import Path

    from app.telemetry.metrics import TIME_TO_FIRST_TOKEN

    service = (
        Path(__file__).resolve().parents[1] / "app" / "conversation" / "service.py"
    ).read_text(encoding="utf-8")

    assert TIME_TO_FIRST_TOKEN
    assert "TIME_TO_FIRST_TOKEN" in service
    # Measured at the first visible token, not the first event.
    assert "EventType.TEXT_DELTA" in service


def test_routing_overhead_is_measured() -> None:
    from pathlib import Path

    gateway = (
        Path(__file__).resolve().parents[1] / "app" / "model_gateway" / "gateway.py"
    ).read_text(encoding="utf-8")

    assert "ROUTING_OVERHEAD" in gateway


def test_turn_duration_is_recorded_with_its_outcome() -> None:
    """A fast failure and a fast success are different facts."""
    from pathlib import Path

    service = (
        Path(__file__).resolve().parents[1] / "app" / "conversation" / "service.py"
    ).read_text(encoding="utf-8")

    assert "TURN_DURATION" in service
    assert "outcome=completion.phase.value" in service
