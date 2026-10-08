"""MVP validation signals.

TASK 30's acceptance is that **product decisions are based on measured user
behaviour before advanced scope is added.** That requires the five dimensions
the specification names to be measurable, and it requires measuring them without
learning anything about what users actually said.

Both halves matter. A validation system that reads message content to judge
whether memory is useful would violate the privacy model Pulse is built on, and
the finding would not be worth the cost. So every signal here is a **count or a
category** — never text, never an identifier of content.

The signals are deliberately behavioural rather than declared. "Did the user say
Pulse is trustworthy" is a survey answer; "did the user revoke a permission
after granting it" is behaviour, and behaviour is what the acceptance criterion
asks for.

Aggregation into cohorts and retention curves belongs to the analytics backend,
not to a per-process counter. What this module guarantees is that the events
reaching that backend are privacy-safe at the point of emission, which is the
only place the guarantee can be enforced.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from app.telemetry.metrics import metrics

# ---------------------------------------------------------------------------
# Metric names, one family per dimension the specification names.
# ---------------------------------------------------------------------------

#: Repeated daily usefulness. Counted per turn so a backend can derive
#: active days per user; the ratio, not the raw count, is the signal.
TURNS_COMPLETED: Final = "validation_turns_completed"

#: Memory usefulness. A memory that is stored and never recalled is a memory
#: that cost the user a decision and returned nothing.
MEMORY_RECALLED: Final = "validation_memory_recalled"
MEMORY_STORED: Final = "validation_memory_stored"

#: Trust. Measured by what people withdraw, not by what they say.
TRUST_SIGNAL: Final = "validation_trust_signal"

#: Voice reliability. Sessions that ended cleanly versus sessions that did not.
VOICE_SESSION: Final = "validation_voice_session"


class TrustSignal(StrEnum):
    """Withdrawal behaviours, which are the honest measure of trust.

    A user who grants a permission and revokes it a day later is telling you
    something a satisfaction score will not. Each of these is a user taking
    something back.
    """

    PERMISSION_GRANTED = "PERMISSION_GRANTED"
    PERMISSION_REVOKED = "PERMISSION_REVOKED"
    ALL_PAUSED = "ALL_PAUSED"
    """The emergency control. Using it at all is a strong signal."""

    MEMORY_DELETED = "MEMORY_DELETED"
    ALL_MEMORIES_DELETED = "ALL_MEMORIES_DELETED"
    """Distinct from a single deletion: this is a user clearing the slate."""

    CANDIDATE_REJECTED = "CANDIDATE_REJECTED"
    """Pulse proposed remembering something and the user said no."""


class VoiceOutcome(StrEnum):
    COMPLETED = "COMPLETED"
    INTERRUPTED = "INTERRUPTED"
    """Not a failure -- interruption is a feature, and its rate is a usefulness
    signal rather than a reliability one."""

    FAILED = "FAILED"


def record_turn(*, had_memory_context: bool) -> None:
    """One completed conversational turn.

    ``had_memory_context`` is a boolean, not a count of which memories: the
    question is whether memory contributed at all, and the answer does not
    require knowing what it contributed.
    """
    metrics.increment(TURNS_COMPLETED, used_memory=str(had_memory_context).lower())


def record_memory_recalled(count: int) -> None:
    """Memories surfaced into a turn's context.

    Against :data:`MEMORY_STORED` this gives the ratio that matters: memory is
    useful when what gets stored gets used, and a system storing far more than
    it recalls is generating work rather than value.
    """
    if count > 0:
        metrics.increment(MEMORY_RECALLED, amount=count)


def record_memory_stored(*, source: str) -> None:
    """A memory written. ``source`` is EXPLICIT or AUTOMATIC, never content."""
    metrics.increment(MEMORY_STORED, source=source)


def record_trust_signal(signal: TrustSignal) -> None:
    metrics.increment(TRUST_SIGNAL, signal=signal.value)


def record_voice_session(outcome: VoiceOutcome) -> None:
    metrics.increment(VOICE_SESSION, outcome=outcome.value)


#: The dimensions TASK 30 names, mapped to the signals that measure each.
#:
#: Exists so the mapping is checkable rather than asserted: a dimension with no
#: signal is a dimension nobody can make a decision about, and that is the
#: failure this task exists to prevent.
DIMENSIONS: Final[dict[str, tuple[str, ...]]] = {
    "repeated_daily_usefulness": (TURNS_COMPLETED,),
    "memory_usefulness": (MEMORY_RECALLED, MEMORY_STORED),
    "trust": (TRUST_SIGNAL,),
    "voice_reliability": (VOICE_SESSION,),
    "retention": (TURNS_COMPLETED,),
}


__all__ = [
    "DIMENSIONS",
    "MEMORY_RECALLED",
    "MEMORY_STORED",
    "TRUST_SIGNAL",
    "TURNS_COMPLETED",
    "VOICE_SESSION",
    "TrustSignal",
    "VoiceOutcome",
    "record_memory_recalled",
    "record_memory_stored",
    "record_trust_signal",
    "record_turn",
    "record_voice_session",
]
