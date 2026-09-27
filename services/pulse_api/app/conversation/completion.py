"""Turn convergence.

One question, asked in one place: **may this assistant turn be persisted as a
completed answer?**

TASK 08 answered it with two local variables in the middle of the streaming
loop. That was correct for the cases it considered and wrong for three it did
not, so the decision now lives in a small state machine that observes the event
stream and refuses to be talked out of a terminal verdict.

**The server is authoritative.** The client has its own convergence rule
(TASK 20: a stream ending without ``response_completed`` is an error), but that
is a second opinion, not the guarantee. A client can be old, modified, or
replaced by a script; only the server decides what is stored.

The rule this exists to enforce, stated once:

> A turn becomes COMPLETE only if a genuine ``response_completed`` arrived, no
> failure preceded it, and there is actual content to store.

Everything else — partial streams, provider errors, timeouts, cancellations,
disconnects, empty replies — leaves no completed assistant turn behind. Not a
truncated one, not an empty one, and not a silently-successful one.

This deliberately does **not** re-implement the Brain's state machine. That one
governs orchestration across the whole request; this one governs the narrower
question of whether a reply may be finalised, and it observes the same events
rather than duplicating the transition table.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final
from uuid import NAMESPACE_URL, UUID, uuid5

from app.brain.events import BrainEvent, EventType

#: Namespace for deriving a deterministic assistant turn id.
#:
#: Deterministic on purpose: the id is the idempotency key, so two runs of the
#: same user turn produce the same id and the primary key refuses the second.
#: A random id per run would let a retried or duplicated request write two
#: assistant turns for one question. Since M8.1 the id is anchored to the
#: **user turn's id** rather than the per-request id: a retry is a new HTTP
#: request but the same turn, and the reply must be found again under it.
ASSISTANT_TURN_NAMESPACE: Final = uuid5(NAMESPACE_URL, "pulse.assistant-turn")


class TurnPhase(StrEnum):
    """Where a turn's response has got to."""

    PENDING = "PENDING"
    """No content yet."""

    STREAMING = "STREAMING"
    """Content has arrived. Some of it may already be on the user's screen."""

    COMPLETED = "COMPLETED"
    """A genuine completion arrived. Terminal."""

    FAILED = "FAILED"
    """A provider error, timeout, or a stream that stopped. Terminal."""

    CANCELLED = "CANCELLED"
    """The user interrupted. Terminal, and not a failure."""


#: Phases after which nothing further may be accepted.
TERMINAL_PHASES: Final[frozenset[TurnPhase]] = frozenset(
    {TurnPhase.COMPLETED, TurnPhase.FAILED, TurnPhase.CANCELLED}
)


class RejectionReason(StrEnum):
    """Why an event was refused. Recorded so a bug is visible, not silent."""

    AFTER_TERMINAL = "AFTER_TERMINAL"
    """Content or completion arrived after the turn had already ended."""

    COMPLETION_AFTER_FAILURE = "COMPLETION_AFTER_FAILURE"
    """A completion arrived after an error. The error wins."""

    DUPLICATE_COMPLETION = "DUPLICATE_COMPLETION"


@dataclass(slots=True)
class TurnCompletion:
    """Observes one response stream and decides whether it may be stored."""

    phase: TurnPhase = TurnPhase.PENDING
    rejections: list[RejectionReason] = field(default_factory=list)
    _chunks: list[str] = field(default_factory=list, init=False)
    _completions: int = field(default=0, init=False)

    # ------------------------------------------------------------------
    @property
    def content(self) -> str:
        """Everything accepted, joined and trimmed."""
        return "".join(self._chunks).strip()

    @property
    def is_terminal(self) -> bool:
        return self.phase in TERMINAL_PHASES

    @property
    def emitted_content(self) -> bool:
        """Whether any text has already reached the client.

        TASK 25 must not retry once this is true: the user has seen part of an
        answer, and a retry would replay it or contradict it.
        """
        return bool(self._chunks)

    @property
    def may_persist(self) -> bool:
        """The single question this module exists to answer.

        All three conditions, not any: completed, never failed, and carrying
        something worth storing. An empty completion is a real event — the
        model finished with nothing to say — but it must not become a turn,
        because an empty turn in history is indistinguishable from one that was
        lost.
        """
        return self.phase is TurnPhase.COMPLETED and bool(self.content)

    # ------------------------------------------------------------------
    def observe(self, event: BrainEvent) -> None:
        """Record one event.

        Never raises. A malformed or out-of-order stream is a bug to be
        recorded and survived, not a reason to fail a request that may already
        have shown the user something.
        """
        if event.type is EventType.TEXT_DELTA:
            self._observe_content(event)
        elif event.type is EventType.RESPONSE_COMPLETED:
            self._observe_completion()
        elif event.type is EventType.ERROR:
            self._observe_error()

    def _observe_content(self, event: BrainEvent) -> None:
        if self.is_terminal:
            # Content after the end. Whatever produced it, absorbing it would
            # let text arriving after an error or a completion change what is
            # stored.
            self.rejections.append(RejectionReason.AFTER_TERMINAL)
            return

        text = event.payload.get("text")
        if isinstance(text, str) and text:
            self._chunks.append(text)
            self.phase = TurnPhase.STREAMING

    def _observe_completion(self) -> None:
        if self.phase in (TurnPhase.FAILED, TurnPhase.CANCELLED):
            # The failure wins. A provider that errors and then reports
            # completion is describing two different things, and the first is
            # the one the user experienced.
            self.rejections.append(RejectionReason.COMPLETION_AFTER_FAILURE)
            return
        if self.phase is TurnPhase.COMPLETED:
            self.rejections.append(RejectionReason.DUPLICATE_COMPLETION)
            return

        self._completions += 1
        self.phase = TurnPhase.COMPLETED

    def _observe_error(self) -> None:
        if self.phase is TurnPhase.COMPLETED:
            # An error after completion does not un-complete a turn the user
            # already received in full.
            self.rejections.append(RejectionReason.AFTER_TERMINAL)
            return
        self.phase = TurnPhase.FAILED

    # ------------------------------------------------------------------
    def cancel(self) -> None:
        """The user interrupted, or the connection dropped.

        Never produces a completion, and never overrides one: a turn that had
        already finished is not retroactively cancelled because the socket
        closed a moment later.
        """
        if self.phase is TurnPhase.COMPLETED:
            return
        self.phase = TurnPhase.CANCELLED

    def close(self) -> None:
        """The stream ended. Decide what an ending without completion means.

        A stream that simply stops is a failure, not a success — this is the
        truncation case, and it is the one most likely to be mistaken for a
        finished answer because nothing errored.
        """
        if not self.is_terminal:
            self.phase = TurnPhase.FAILED

    def assistant_turn_id(self, user_turn_id: UUID) -> UUID:
        """The deterministic id for the reply to ``user_turn_id``.

        Derived from the user turn's id, so a duplicated or retried request
        for the same turn writes the same id twice and the primary key refuses
        the second -- and a replay can find the stored reply without a parent
        column. Idempotency lives in the database rather than in a process,
        exactly as it does for user turns.
        """
        return assistant_turn_id_for(user_turn_id)


def assistant_turn_id_for(user_turn_id: UUID) -> UUID:
    """:meth:`TurnCompletion.assistant_turn_id` as a plain function, for lookups."""
    return uuid5(ASSISTANT_TURN_NAMESPACE, str(user_turn_id))


__all__ = [
    "ASSISTANT_TURN_NAMESPACE",
    "TERMINAL_PHASES",
    "RejectionReason",
    "TurnCompletion",
    "TurnPhase",
    "assistant_turn_id_for",
]
