"""State machine tests (TASK 06).

The transition table is a security control, not bookkeeping: it is what makes
"EXECUTION cannot be reached without PERMISSION_CHECK" true. So the legal and
illegal transitions are enumerated exhaustively rather than sampled.
"""

from __future__ import annotations

import pytest

from app.brain.states import (
    TERMINAL_STATES,
    UNSUCCESSFUL_STATES,
    BrainState,
    InvalidTransitionError,
    StateMachine,
    allowed_transitions,
    can_transition,
)


def test_a_run_starts_at_received() -> None:
    assert StateMachine().state is BrainState.RECEIVED


@pytest.mark.parametrize("state", sorted(TERMINAL_STATES))
def test_terminal_states_have_no_successors(state: BrainState) -> None:
    assert allowed_transitions(state) == frozenset()


@pytest.mark.parametrize("current", list(BrainState))
@pytest.mark.parametrize("requested", list(BrainState))
def test_every_transition_pair_is_decided(
    current: BrainState, requested: BrainState
) -> None:
    """All 17 x 17 pairs resolve to a definite answer, never an exception."""
    assert isinstance(can_transition(current, requested), bool)


def test_illegal_transition_raises() -> None:
    machine = StateMachine()

    with pytest.raises(InvalidTransitionError):
        machine.transition(BrainState.EXECUTION)


def test_state_is_unchanged_after_an_illegal_transition() -> None:
    """A rejected move must not leave the machine somewhere unexpected."""
    machine = StateMachine()

    with pytest.raises(InvalidTransitionError):
        machine.transition(BrainState.COMPLETE)

    assert machine.state is BrainState.RECEIVED
    assert machine.history == (BrainState.RECEIVED,)


# ---------------------------------------------------------------------------
# The guarantees that matter
# ---------------------------------------------------------------------------
def test_execution_is_unreachable_without_the_permission_check() -> None:
    """The permission gate cannot be skipped, by construction.

    Walks every path from RECEIVED and asserts that no route reaches EXECUTION
    without passing through PERMISSION_CHECK.
    """
    reached_without_gate: list[tuple[BrainState, ...]] = []

    def walk(state: BrainState, path: tuple[BrainState, ...]) -> None:
        if state is BrainState.EXECUTION and BrainState.PERMISSION_CHECK not in path:
            reached_without_gate.append(path)
            return
        if state in TERMINAL_STATES or len(path) > 16:
            return
        for nxt in allowed_transitions(state):
            if nxt not in path:
                walk(nxt, (*path, nxt))

    walk(BrainState.RECEIVED, (BrainState.RECEIVED,))

    assert reached_without_gate == []


def test_complete_is_only_reachable_from_response_generation() -> None:
    """Failure can never be reported as success."""
    predecessors = [
        state
        for state in BrainState
        if BrainState.COMPLETE in allowed_transitions(state)
    ]

    assert predecessors == [BrainState.RESPONSE_GENERATION]


@pytest.mark.parametrize("state", sorted(UNSUCCESSFUL_STATES))
def test_an_unsuccessful_run_cannot_continue_to_complete(state: BrainState) -> None:
    assert BrainState.COMPLETE not in allowed_transitions(state)


def test_only_complete_counts_as_success() -> None:
    """Clarification and cancellation are endings, not successes."""
    for state in TERMINAL_STATES:
        machine = StateMachine()
        machine._state = state  # noqa: SLF001 - asserting the accessor's rule
        assert machine.succeeded is (state is BrainState.COMPLETE)


def test_any_active_state_can_fail_or_be_cancelled() -> None:
    """A user can interrupt at any point (Brain v0.6 §54)."""
    for state in BrainState:
        if state in TERMINAL_STATES:
            continue
        assert can_transition(state, BrainState.FAILURE)
        assert can_transition(state, BrainState.CANCELLED)
        assert can_transition(state, BrainState.TIMEOUT)


# ---------------------------------------------------------------------------
# The canonical happy path
# ---------------------------------------------------------------------------
def test_the_documented_loop_is_walkable() -> None:
    """Brain v0.1 §13 end to end."""
    machine = StateMachine()
    for state in (
        BrainState.UNDERSTANDING,
        BrainState.CONTEXT_RESOLUTION,
        BrainState.PERMISSION_CHECK,
        BrainState.CAPABILITY_SELECTION,
        BrainState.INFORMATION_GATHERING,
        BrainState.CONFIDENCE_EVALUATION,
        BrainState.ACTION_CONFIRMATION,
        BrainState.EXECUTION,
        BrainState.VERIFICATION,
        BrainState.RESPONSE_GENERATION,
        BrainState.COMPLETE,
    ):
        machine.transition(state)

    assert machine.succeeded
    assert machine.visited(BrainState.PERMISSION_CHECK)
    assert len(machine.history) == 12


def test_a_read_only_path_skips_execution() -> None:
    """The smallest useful route: no side effects, no confirmation."""
    machine = StateMachine()
    for state in (
        BrainState.UNDERSTANDING,
        BrainState.CONTEXT_RESOLUTION,
        BrainState.PERMISSION_CHECK,
        BrainState.CAPABILITY_SELECTION,
        BrainState.INFORMATION_GATHERING,
        BrainState.CONFIDENCE_EVALUATION,
        BrainState.RESPONSE_GENERATION,
        BrainState.COMPLETE,
    ):
        machine.transition(state)

    assert machine.succeeded
    assert not machine.visited(BrainState.EXECUTION)


def test_a_missing_permission_leads_to_an_explanation_not_a_failure() -> None:
    """Brain v0.1 §4: explain the required permission rather than erroring."""
    machine = StateMachine()
    machine.transition(BrainState.UNDERSTANDING)
    machine.transition(BrainState.CONTEXT_RESOLUTION)
    machine.transition(BrainState.PERMISSION_CHECK)
    machine.transition(BrainState.RESPONSE_GENERATION)
    machine.transition(BrainState.COMPLETE)

    assert machine.succeeded
    assert not machine.visited(BrainState.FAILURE)


def test_clarification_returns_to_the_user_instead_of_guessing() -> None:
    machine = StateMachine()
    machine.transition(BrainState.UNDERSTANDING)
    machine.transition(BrainState.CLARIFICATION)

    assert machine.is_terminal
    assert not machine.succeeded
