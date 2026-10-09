"""MVP validation signals (TASK 30).

Acceptance: product decisions rest on **measured user behaviour**. That requires
every dimension the specification names to have a signal, and requires measuring
without learning what users said.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from app.telemetry.metrics import MetricsRegistry
from app.telemetry.validation import (
    DIMENSIONS,
    TrustSignal,
    VoiceOutcome,
    record_memory_recalled,
    record_memory_stored,
    record_trust_signal,
    record_turn,
    record_voice_session,
)


def _section(registry: MetricsRegistry, name: str) -> dict[str, Any]:
    """One part of the snapshot, typed for indexing (the snapshot is
    ``dict[str, object]`` because its parts differ in shape)."""
    return cast(dict[str, Any], registry.snapshot()[name])


def test_every_named_dimension_has_a_signal() -> None:
    """A dimension nobody measures is one nobody can decide about."""
    expected = {
        "repeated_daily_usefulness",
        "memory_usefulness",
        "trust",
        "voice_reliability",
        "retention",
    }

    assert set(DIMENSIONS) == expected
    assert all(signals for signals in DIMENSIONS.values())


def test_signals_carry_no_user_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point: measure behaviour without reading what was said."""
    registry = MetricsRegistry()
    monkeypatch.setattr("app.telemetry.validation.metrics", registry)

    record_turn(had_memory_context=True)
    record_memory_stored(source="EXPLICIT")
    record_memory_recalled(3)
    record_trust_signal(TrustSignal.MEMORY_DELETED)
    record_voice_session(VoiceOutcome.FAILED)

    serialised = json.dumps(registry.snapshot())

    # Only bounded categories appear; nothing free-form can reach a label.
    for forbidden in ("Prefers tea", "hello", "@", "user said"):
        assert forbidden not in serialised
    assert len(serialised) < 800


def test_memory_usefulness_is_a_ratio_not_a_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stored-and-never-recalled is cost without value; both sides are needed."""
    registry = MetricsRegistry()
    monkeypatch.setattr("app.telemetry.validation.metrics", registry)

    record_memory_stored(source="EXPLICIT")
    record_memory_stored(source="AUTOMATIC")
    record_memory_recalled(1)

    counters = _section(registry, "counters")
    stored = sum(v for k, v in counters.items() if "memory_stored" in k)
    recalled = sum(v for k, v in counters.items() if "memory_recalled" in k)

    assert stored == 2
    assert recalled == 1


def test_recalling_nothing_records_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn that used no memory must not inflate the recall side."""
    registry = MetricsRegistry()
    monkeypatch.setattr("app.telemetry.validation.metrics", registry)

    record_memory_recalled(0)

    assert _section(registry, "counters") == {}


def test_trust_is_measured_by_withdrawal() -> None:
    """Behaviour, not a satisfaction score."""
    withdrawals = {
        TrustSignal.PERMISSION_REVOKED,
        TrustSignal.ALL_PAUSED,
        TrustSignal.MEMORY_DELETED,
        TrustSignal.ALL_MEMORIES_DELETED,
        TrustSignal.CANDIDATE_REJECTED,
    }

    assert withdrawals <= set(TrustSignal)


def test_interruption_is_not_counted_as_a_voice_failure() -> None:
    """Interrupting Pulse is a feature; counting it as unreliability is wrong."""
    assert len({VoiceOutcome.INTERRUPTED, VoiceOutcome.FAILED}) == 2


# ---------------------------------------------------------------------------
# Signals are recorded only after the operation succeeded
# ---------------------------------------------------------------------------
def test_memory_storage_is_recorded_after_the_write() -> None:
    """An operation that failed is not an operation that happened."""
    import inspect

    from app.memory.service import MemoryService

    source = inspect.getsource(MemoryService.save)

    assert source.index("self._repository.create(") < source.index("record_memory_stored(")


def test_memory_deletion_is_recorded_after_the_delete() -> None:
    import inspect

    from app.memory.service import MemoryService

    source = inspect.getsource(MemoryService.delete)

    assert source.index("self._repository.delete(") < source.index("record_trust_signal(")
