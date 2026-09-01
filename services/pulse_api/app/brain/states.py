"""Orchestration state machine.

Brain v0.2 §18 defines the states. This module makes them enforceable: only the
orchestrator may transition, and an illegal transition raises rather than
quietly proceeding (MVP Technical Master Specification §8).

The single most important property here is that **failure cannot be reported as
success**. ``COMPLETE`` is reachable only from ``RESPONSE_GENERATION``, and
``FAILURE`` is terminal, so once a run has failed there is no path to a
completed state. Brain v0.1 §11 states the requirement; this is the mechanism.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class BrainState(StrEnum):
    """States a request passes through."""

    RECEIVED = "RECEIVED"
    UNDERSTANDING = "UNDERSTANDING"
    CONTEXT_RESOLUTION = "CONTEXT_RESOLUTION"
    PERMISSION_CHECK = "PERMISSION_CHECK"
    CAPABILITY_SELECTION = "CAPABILITY_SELECTION"
    INFORMATION_GATHERING = "INFORMATION_GATHERING"
    CONFIDENCE_EVALUATION = "CONFIDENCE_EVALUATION"
    ACTION_CONFIRMATION = "ACTION_CONFIRMATION"
    EXECUTION = "EXECUTION"
    VERIFICATION = "VERIFICATION"
    RESPONSE_GENERATION = "RESPONSE_GENERATION"
    COMPLETE = "COMPLETE"

    # Branches
    CLARIFICATION = "CLARIFICATION"
    """Returned to the user instead of guessing (Brain v0.2 §18)."""

    FAILURE = "FAILURE"
    CANCELLED = "CANCELLED"
    """User interrupted or superseded the plan (Brain v0.6 §54)."""

    TIMEOUT = "TIMEOUT"


#: States that end a run. Nothing follows them.
TERMINAL_STATES: Final[frozenset[BrainState]] = frozenset(
    {
        BrainState.COMPLETE,
        BrainState.FAILURE,
        BrainState.CANCELLED,
        BrainState.CLARIFICATION,
        BrainState.TIMEOUT,
    }
)

#: Terminal states that did **not** deliver what was asked.
UNSUCCESSFUL_STATES: Final[frozenset[BrainState]] = frozenset(
    {
        BrainState.FAILURE,
        BrainState.CANCELLED,
        BrainState.TIMEOUT,
    }
)

#: Reachable from any non-terminal state: a run can always fail, time out or be
#: interrupted. Listing them once keeps the table below readable.
_ALWAYS_AVAILABLE: Final[frozenset[BrainState]] = frozenset(
    {BrainState.FAILURE, BrainState.CANCELLED, BrainState.TIMEOUT}
)

_TRANSITIONS: Final[dict[BrainState, frozenset[BrainState]]] = {
    BrainState.RECEIVED: frozenset({BrainState.UNDERSTANDING}),
    BrainState.UNDERSTANDING: frozenset(
        {BrainState.CONTEXT_RESOLUTION, BrainState.CLARIFICATION}
    ),
    BrainState.CONTEXT_RESOLUTION: frozenset({BrainState.PERMISSION_CHECK}),
    # A missing permission is not a failure: Pulse explains what it needs
    # (Brain v0.1 §4), which is a response, not an error.
    BrainState.PERMISSION_CHECK: frozenset(
        {BrainState.CAPABILITY_SELECTION, BrainState.RESPONSE_GENERATION}
    ),
    BrainState.CAPABILITY_SELECTION: frozenset({BrainState.INFORMATION_GATHERING}),
    BrainState.INFORMATION_GATHERING: frozenset({BrainState.CONFIDENCE_EVALUATION}),
    BrainState.CONFIDENCE_EVALUATION: frozenset(
        {
            BrainState.ACTION_CONFIRMATION,
            BrainState.EXECUTION,
            BrainState.RESPONSE_GENERATION,
            BrainState.CLARIFICATION,
        }
    ),
    BrainState.ACTION_CONFIRMATION: frozenset(
        {BrainState.EXECUTION, BrainState.CLARIFICATION}
    ),
    BrainState.EXECUTION: frozenset({BrainState.VERIFICATION}),
    BrainState.VERIFICATION: frozenset({BrainState.RESPONSE_GENERATION}),
    BrainState.RESPONSE_GENERATION: frozenset({BrainState.COMPLETE}),
}


class InvalidTransitionError(RuntimeError):
    """An illegal state transition was attempted.

    Raised rather than tolerated. A state machine that silently accepts an
    unexpected move is not a state machine, and the orchestration boundary is
    exactly where a skipped step would be most damaging -- for instance
    reaching EXECUTION without passing PERMISSION_CHECK.
    """

    def __init__(self, current: BrainState, requested: BrainState) -> None:
        self.current = current
        self.requested = requested
        super().__init__(f"Cannot move from {current.value} to {requested.value}.")


def allowed_transitions(state: BrainState) -> frozenset[BrainState]:
    """Every state legally reachable from ``state``."""
    if state in TERMINAL_STATES:
        return frozenset()
    return _TRANSITIONS.get(state, frozenset()) | _ALWAYS_AVAILABLE


def can_transition(current: BrainState, requested: BrainState) -> bool:
    return requested in allowed_transitions(current)


class StateMachine:
    """Tracks one request's progress.

    Only the orchestrator holds one of these. Modules never transition state --
    they return results, and the orchestrator decides what that means.
    """

    __slots__ = ("_history", "_state")

    def __init__(self) -> None:
        self._state = BrainState.RECEIVED
        self._history: list[BrainState] = [BrainState.RECEIVED]

    @property
    def state(self) -> BrainState:
        return self._state

    @property
    def history(self) -> tuple[BrainState, ...]:
        return tuple(self._history)

    @property
    def is_terminal(self) -> bool:
        return self._state in TERMINAL_STATES

    @property
    def succeeded(self) -> bool:
        """True only for a run that reached ``COMPLETE``.

        Deliberately not "is terminal and not failed": clarification and
        cancellation are legitimate endings that did not deliver an answer, and
        conflating them with success is how a system starts claiming things it
        did not do.
        """
        return self._state is BrainState.COMPLETE

    def transition(self, requested: BrainState) -> BrainState:
        """Move to ``requested``, or raise :class:`InvalidTransitionError`."""
        if not can_transition(self._state, requested):
            raise InvalidTransitionError(self._state, requested)
        self._state = requested
        self._history.append(requested)
        return requested

    def visited(self, state: BrainState) -> bool:
        return state in self._history


__all__ = [
    "TERMINAL_STATES",
    "UNSUCCESSFUL_STATES",
    "BrainState",
    "InvalidTransitionError",
    "StateMachine",
    "allowed_transitions",
    "can_transition",
]
