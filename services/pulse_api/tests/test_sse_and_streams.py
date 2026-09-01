"""SSE encoding and stream registry tests (TASK 08)."""

from __future__ import annotations

import json
from uuid import uuid4

from app.api.sse import SSE_HEADERS, SSE_MEDIA_TYPE, encode
from app.brain.events import ErrorCode, EventType, error, response_completed, text_delta
from app.conversation.streams import StreamRegistry

TRACE = "11111111-1111-4111-8111-111111111111"


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------
def test_a_frame_carries_a_named_event_and_a_json_body() -> None:
    """The named event lets EventSource dispatch without parsing the body."""
    frame = encode(text_delta(TRACE, "hello"))

    assert frame.startswith("event: text_delta\ndata: ")
    assert frame.endswith("\n\n")


def test_the_body_is_valid_json_including_the_trace_id() -> None:
    frame = encode(text_delta(TRACE, "hello"))
    body = json.loads(frame.split("data: ", 1)[1].strip())

    assert body == {"trace_id": TRACE, "text": "hello"}


def test_newlines_in_content_do_not_break_the_frame() -> None:
    """A raw newline in the payload would terminate the frame early."""
    frame = encode(text_delta(TRACE, "line one\nline two"))

    body_line = frame.split("\n")[1]
    assert body_line.startswith("data: ")
    assert json.loads(body_line[6:])["text"] == "line one\nline two"
    assert frame.count("\n\n") == 1


def test_unicode_is_preserved_not_escaped() -> None:
    """Hungarian is a canonical MVP language; escaping it bloats every frame."""
    frame = encode(text_delta(TRACE, "Szia! Hogy vagy? őúüó"))

    assert "őúüó" in frame
    assert json.loads(frame.split("data: ", 1)[1].strip())["text"].endswith("őúüó")


def test_error_frames_carry_code_and_message() -> None:
    frame = encode(error(TRACE, ErrorCode.TIMEOUT, "took too long"))
    body = json.loads(frame.split("data: ", 1)[1].strip())

    assert frame.startswith("event: error\n")
    assert body["code"] == "TIMEOUT"
    assert body["message"] == "took too long"


def test_completion_frames_name_the_final_state() -> None:
    frame = encode(response_completed(TRACE, state="COMPLETE"))

    assert frame.startswith("event: response_completed\n")
    assert json.loads(frame.split("data: ", 1)[1].strip())["final_state"] == "COMPLETE"


def test_every_event_type_encodes() -> None:
    from app.brain.events import BrainEvent

    for event_type in EventType:
        frame = encode(BrainEvent(event_type, TRACE, {"x": 1}))
        assert frame.startswith(f"event: {event_type.value}\n")


def test_streaming_headers_disable_buffering() -> None:
    """A buffering proxy turns a live stream into one delayed lump."""
    assert SSE_MEDIA_TYPE == "text/event-stream"
    assert SSE_HEADERS["Cache-Control"].startswith("no-cache")
    assert SSE_HEADERS["X-Accel-Buffering"] == "no"


# ---------------------------------------------------------------------------
# Stream registry
# ---------------------------------------------------------------------------
def test_a_registered_stream_can_be_cancelled() -> None:
    registry = StreamRegistry()
    user, request = uuid4(), uuid4()
    event = registry.register(user, request)

    assert registry.cancel(user, request) is True
    assert event.is_set() is True


def test_cancelling_an_unknown_stream_reports_a_miss() -> None:
    """A miss must not be reported as a success."""
    assert StreamRegistry().cancel(uuid4(), uuid4()) is False


def test_a_user_cannot_cancel_another_users_stream() -> None:
    """Keying by request id alone would let a guess stop a stranger's stream."""
    registry = StreamRegistry()
    owner, attacker, request = uuid4(), uuid4(), uuid4()
    event = registry.register(owner, request)

    assert registry.cancel(attacker, request) is False
    assert event.is_set() is False
    assert registry.cancel(owner, request) is True


def test_releasing_removes_the_stream() -> None:
    registry = StreamRegistry()
    user, request = uuid4(), uuid4()
    registry.register(user, request)

    registry.release(user, request)

    assert registry.active_count == 0
    assert registry.cancel(user, request) is False


def test_releasing_twice_is_harmless() -> None:
    """Cleanup runs in a finally block and may see an already-released id."""
    registry = StreamRegistry()
    user, request = uuid4(), uuid4()
    registry.register(user, request)

    registry.release(user, request)
    registry.release(user, request)

    assert registry.active_count == 0


def test_active_count_tracks_registrations() -> None:
    registry = StreamRegistry()
    user = uuid4()
    registry.register(user, uuid4())
    registry.register(user, uuid4())

    assert registry.active_count == 2
