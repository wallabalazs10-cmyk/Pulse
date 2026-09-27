"""Turn convergence and partial-response safety (TASK 26).

The invariant: **a turn becomes COMPLETE only if a genuine
`response_completed` arrived, no failure preceded it, and there is content to
store.**

Pure: no database, no provider. The tracker is the server-side authority, so it
is tested directly rather than through a transport.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    error,
    response_completed,
    response_started,
    text_delta,
)
from app.conversation.completion import (
    RejectionReason,
    TurnCompletion,
    TurnPhase,
)

TRACE = "11111111-1111-4111-8111-111111111111"


def feed(*events: BrainEvent, close: bool = True) -> TurnCompletion:
    completion = TurnCompletion()
    for event in events:
        completion.observe(event)
    if close:
        completion.close()
    return completion


def delta(text: str) -> BrainEvent:
    return text_delta(TRACE, text)


def done() -> BrainEvent:
    return response_completed(TRACE, state="COMPLETE")


def failure(code: ErrorCode = ErrorCode.PROVIDER_UNAVAILABLE) -> BrainEvent:
    return error(TRACE, code, "something went wrong")


# ---------------------------------------------------------------------------
# The only path to COMPLETE
# ---------------------------------------------------------------------------
def test_a_genuine_completion_with_content_may_persist() -> None:
    completion = feed(response_started(TRACE, response_mode="TEXT"), delta("hello"), done())

    assert completion.phase is TurnPhase.COMPLETED
    assert completion.may_persist is True
    assert completion.content == "hello"


def test_only_a_completion_event_finalizes() -> None:
    """No other event may end a turn as complete."""
    for event in (
        response_started(TRACE, response_mode="TEXT"),
        delta("text"),
        failure(),
    ):
        completion = feed(event)
        assert completion.phase is not TurnPhase.COMPLETED


# ---------------------------------------------------------------------------
# Every failure mode leaves nothing behind
# ---------------------------------------------------------------------------
def test_a_truncated_stream_never_completes() -> None:
    """A stream that simply stops is the case most easily mistaken for success."""
    completion = feed(delta("half a sen"))

    assert completion.phase is TurnPhase.FAILED
    assert completion.may_persist is False


def test_a_provider_error_never_completes() -> None:
    completion = feed(delta("partial"), failure())

    assert completion.phase is TurnPhase.FAILED
    assert completion.may_persist is False


def test_a_timeout_never_completes() -> None:
    completion = feed(delta("partial"), failure(ErrorCode.TIMEOUT))

    assert completion.may_persist is False


def test_cancellation_never_completes() -> None:
    completion = TurnCompletion()
    completion.observe(delta("partial"))
    completion.cancel()

    assert completion.phase is TurnPhase.CANCELLED
    assert completion.may_persist is False


def test_cancellation_never_fabricates_a_completion() -> None:
    """A cancelled turn must not look finished to anything downstream."""
    completion = TurnCompletion()
    completion.observe(delta("partial"))
    completion.cancel()
    completion.close()

    assert completion.phase is TurnPhase.CANCELLED
    assert completion.may_persist is False


def test_a_disconnect_before_any_content_leaves_nothing() -> None:
    completion = TurnCompletion()
    completion.cancel()

    assert completion.may_persist is False
    assert completion.content == ""


def test_an_empty_completion_creates_no_turn() -> None:
    """An empty turn in history is indistinguishable from one that was lost."""
    completion = feed(done())

    assert completion.phase is TurnPhase.COMPLETED
    assert completion.may_persist is False


def test_whitespace_only_content_creates_no_turn() -> None:
    completion = feed(delta("   \n  "), done())

    assert completion.may_persist is False


# ---------------------------------------------------------------------------
# Terminal means terminal
# ---------------------------------------------------------------------------
def test_content_after_completion_is_rejected() -> None:
    """Otherwise text arriving late silently changes what is stored."""
    completion = feed(delta("hello"), done(), delta(" and more"))

    assert completion.content == "hello"
    assert RejectionReason.AFTER_TERMINAL in completion.rejections


def test_content_after_a_failure_is_rejected() -> None:
    completion = feed(delta("hello"), failure(), delta(" and more"))

    assert completion.content == "hello"
    assert completion.may_persist is False


def test_a_completion_after_a_failure_is_refused() -> None:
    """The failure wins: it is what the user experienced."""
    completion = feed(delta("hello"), failure(), done())

    assert completion.phase is TurnPhase.FAILED
    assert completion.may_persist is False
    assert RejectionReason.COMPLETION_AFTER_FAILURE in completion.rejections


def test_a_completion_after_cancellation_is_refused() -> None:
    completion = TurnCompletion()
    completion.observe(delta("hello"))
    completion.cancel()
    completion.observe(done())

    assert completion.phase is TurnPhase.CANCELLED
    assert completion.may_persist is False


def test_a_duplicate_completion_is_recorded_not_doubled() -> None:
    completion = feed(delta("hello"), done(), done())

    assert completion.phase is TurnPhase.COMPLETED
    assert completion.may_persist is True
    assert RejectionReason.DUPLICATE_COMPLETION in completion.rejections


def test_an_error_after_completion_does_not_un_complete_the_turn() -> None:
    """The user already received the whole answer."""
    completion = feed(delta("hello"), done(), failure())

    assert completion.phase is TurnPhase.COMPLETED
    assert completion.may_persist is True


def test_cancellation_after_completion_is_ignored() -> None:
    """A socket closing a moment later does not retroactively cancel."""
    completion = feed(delta("hello"), done())
    completion.cancel()

    assert completion.phase is TurnPhase.COMPLETED
    assert completion.may_persist is True


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------
def test_the_assistant_turn_id_is_deterministic() -> None:
    """The id is the idempotency key, so a retry of the same user turn derives the same one."""
    user_turn_id = uuid4()
    first = TurnCompletion().assistant_turn_id(user_turn_id)
    second = TurnCompletion().assistant_turn_id(user_turn_id)

    assert first == second


def test_different_user_turns_get_different_assistant_turn_ids() -> None:
    completion = TurnCompletion()

    assert completion.assistant_turn_id(uuid4()) != completion.assistant_turn_id(uuid4())


# ---------------------------------------------------------------------------
# Retry compatibility (TASK 25)
# ---------------------------------------------------------------------------
def test_emitted_content_marks_a_turn_unsafe_to_retry() -> None:
    """TASK 25 must not replay an answer the user has partly seen."""
    completion = TurnCompletion()
    assert completion.emitted_content is False

    completion.observe(delta("partial"))

    assert completion.emitted_content is True


def test_a_failure_before_any_output_is_safe_to_retry() -> None:
    completion = feed(failure())

    assert completion.emitted_content is False


def test_the_streaming_path_is_not_retried() -> None:
    """Structural: TASK 25 wraps generate, never stream."""
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "app" / "model_gateway" / "gateway.py"
    text = source.read_text(encoding="utf-8")
    stream_body = text[text.index("async def stream(") : text.index("async def stream_events(")]

    assert "retry(" not in stream_body


# ---------------------------------------------------------------------------
# Server authority
# ---------------------------------------------------------------------------
def test_the_tracker_never_raises_on_a_malformed_stream() -> None:
    """A bug must be recorded and survived, not fail a request mid-flight."""
    completion = TurnCompletion()

    completion.observe(BrainEvent(EventType.TEXT_DELTA, TRACE, {}))
    completion.observe(BrainEvent(EventType.TEXT_DELTA, TRACE, {"text": 42}))
    completion.observe(BrainEvent(EventType.AUDIO_CHUNK, TRACE, {}))
    completion.close()

    assert completion.may_persist is False


def test_the_service_persists_only_through_may_persist() -> None:
    """Structural: one gate, not a scattered set of conditions."""
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "app" / "conversation" / "service.py"
    text = source.read_text(encoding="utf-8")

    assert "if not completion.may_persist:" in text
    # The assistant turn is written exactly once, behind that gate.
    assert text.count("role=ASSISTANT_ROLE") == 1


def test_both_paths_share_one_completion_rule() -> None:
    """Streaming and non-streaming must not drift apart."""
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "app" / "conversation" / "service.py"
    text = source.read_text(encoding="utf-8")

    assert text.count("TurnCompletion()") == 2
    assert "completed = completion.may_persist" in text
