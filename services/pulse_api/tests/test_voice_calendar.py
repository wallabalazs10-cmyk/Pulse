"""The second half of a spoken calendar question (voice, server side).

The first half is an ordinary spoken turn that ends with a ``read_calendar``
device action. The phone then answers on the voice socket with a
``device_result`` control frame, and these tests are responsible for what the
server does with it:

* the answer comes from the same single-use, nothing-stored path the typed
  transport uses (``ConversationService.answer_device_result``), and is spoken;
* a refusal the service reports is a spoken line, never an ``error`` frame --
  the client ends the whole voice session on one of those;
* the session walks ``PROCESSING`` -> ``SPEAKING`` -> ``LISTENING`` around it,
  and ends where the next utterance can arrive;
* a result the session cannot take (busy, malformed) is dropped quietly.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from app.api.routes.voice import _device_result, _Modes
from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    error,
    response_completed,
    response_started,
    text_delta,
)
from app.conversation.local_time import LocalClock
from app.conversation.service import DeviceResult
from app.language.messages import message
from app.voice.contracts import AudioChunk, VoiceState
from app.voice.session import VoiceSession, VoiceSessionConfig
from app.voice.stt import MockSTTProvider
from app.voice.turn import VoiceTurn

from tests.test_voice_turn import CONVERSATION, USER, FakeTTS

ANSWER = "Tomorrow you have a dentist visit at 10:00."
QUERY = "a" * 32
ENTRY = {
    "title": "Dentist",
    "start": "2026-11-23T10:00",
    "end": "2026-11-23T10:30",
    "all_day": False,
    "location": "",
}


class CalendarConversations:
    """The one conversation-service method the second half calls."""

    def __init__(self, *events: BrainEvent, raises: Exception | None = None) -> None:
        self.events = events
        self.raises = raises
        self.results: list[DeviceResult] = []
        self.users: list[UUID] = []

    async def answer_device_result(
        self, user_id: UUID, result: DeviceResult, *, request_id: UUID | None = None
    ) -> AsyncIterator[BrainEvent]:
        self.users.append(user_id)
        self.results.append(result)
        if self.raises is not None:
            raise self.raises
        for event in self.events:
            yield event


def answer_events(text: str = ANSWER) -> tuple[BrainEvent, ...]:
    trace = str(uuid4())
    return (
        response_started(trace, response_mode="TEXT"),
        text_delta(trace, text),
        response_completed(trace, state="COMPLETE"),
    )


def turn_for(
    conversations: CalendarConversations,
    tts: FakeTTS | None = None,
    *,
    conversation: bool = True,
    clock: LocalClock | None = None,
) -> VoiceTurn:
    return VoiceTurn(
        conversations,  # type: ignore[arg-type]
        tts or FakeTTS(),
        USER,
        conversation_id=CONVERSATION if conversation else None,
        local_clock=clock,
    )


async def collect(turn: VoiceTurn, **overrides: Any) -> list[Any]:
    arguments: dict[str, Any] = {
        "query_id": QUERY,
        "status": "ok",
        "entries": (ENTRY,),
        "language": "en",
    }
    arguments.update(overrides)
    return [item async for item in turn.respond_to_device_result(**arguments)]


def types(items: list[Any]) -> list[EventType]:
    return [item.type for item in items if isinstance(item, BrainEvent)]


# ---------------------------------------------------------------------------
# The turn
# ---------------------------------------------------------------------------
async def test_the_phones_findings_are_answered_through_the_conversation_service() -> None:
    seconds = [0.0]
    start = datetime.now(UTC).astimezone(timezone(timedelta(hours=1)))
    clock = LocalClock(start, monotonic=lambda: seconds[0])
    conversations = CalendarConversations(*answer_events())

    await collect(turn_for(conversations, clock=clock))

    (result,) = conversations.results
    assert result.conversation_id == CONVERSATION
    assert result.query_id == QUERY
    assert result.status == "ok"
    assert result.entries == (ENTRY,)
    assert result.language == "en"
    assert result.local_time == start
    assert conversations.users == [USER]


async def test_the_answer_is_streamed_and_then_spoken() -> None:
    tts = FakeTTS()
    items = await collect(turn_for(CalendarConversations(*answer_events()), tts))

    assert types(items)[:3] == [
        EventType.RESPONSE_STARTED,
        EventType.TEXT_DELTA,
        EventType.RESPONSE_COMPLETED,
    ]
    assert tts.texts == [ANSWER]
    assert [item for item in items if isinstance(item, AudioChunk)]
    # The text goes out before the audio does.
    first_audio = next(i for i, item in enumerate(items) if isinstance(item, AudioChunk))
    first_text = next(
        i
        for i, item in enumerate(items)
        if isinstance(item, BrainEvent) and item.type is EventType.TEXT_DELTA
    )
    assert first_text < first_audio


async def test_a_refusal_from_the_service_is_spoken_not_sent_as_an_error() -> None:
    expired = message("calendar_expired", "en")
    tts = FakeTTS()
    conversations = CalendarConversations(error(str(uuid4()), ErrorCode.VALIDATION_ERROR, expired))

    items = await collect(turn_for(conversations, tts))

    assert EventType.ERROR not in types(items)
    deltas = [
        item.payload["text"]
        for item in items
        if isinstance(item, BrainEvent) and item.type is EventType.TEXT_DELTA
    ]
    assert deltas == [expired]
    assert EventType.RESPONSE_COMPLETED in types(items)
    assert tts.texts == [expired]


async def test_a_result_with_no_conversation_says_the_question_has_expired() -> None:
    tts = FakeTTS()
    conversations = CalendarConversations(*answer_events())

    items = await collect(turn_for(conversations, tts, conversation=False), language="en")

    assert conversations.results == []
    assert tts.texts == [message("calendar_expired", "en")]
    assert EventType.ERROR not in types(items)


async def test_a_failure_in_the_service_ends_the_turn_not_the_session() -> None:
    tts = FakeTTS()
    conversations = CalendarConversations(raises=RuntimeError("boom"))

    items = await collect(turn_for(conversations, tts))

    errors = [
        item for item in items if isinstance(item, BrainEvent) and item.type is EventType.ERROR
    ]
    assert [item.payload["code"] for item in errors] == [ErrorCode.INTERNAL_ERROR.value]
    assert "boom" not in json.dumps([item.payload for item in errors])
    assert tts.texts == []
    assert [item for item in items if isinstance(item, AudioChunk)] == []


async def test_an_answer_without_words_is_not_synthesised() -> None:
    tts = FakeTTS()
    trace = str(uuid4())
    conversations = CalendarConversations(
        response_started(trace, response_mode="TEXT"),
        response_completed(trace, state="COMPLETE"),
    )

    await collect(turn_for(conversations, tts))

    assert tts.texts == []


# ---------------------------------------------------------------------------
# The socket handler
# ---------------------------------------------------------------------------
class FakeSocket:
    def __init__(self) -> None:
        self.frames: list[Any] = []

    async def send_text(self, text: str) -> None:
        self.frames.append(json.loads(text))

    async def send_bytes(self, data: bytes) -> None:
        self.frames.append(data)


def listening_session(turn: VoiceTurn) -> VoiceSession:
    voice = VoiceSession(MockSTTProvider(()), USER, VoiceSessionConfig(), turn=turn)
    voice.transition(VoiceState.LISTENING)
    return voice


def modes_for(turn: VoiceTurn) -> _Modes:
    return _Modes(
        assistant=turn,
        tts=FakeTTS(),  # type: ignore[arg-type]
        gateway=None,  # type: ignore[arg-type]
        user_id=USER,
        saver=None,  # type: ignore[arg-type]
    )


def control(**overrides: Any) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "device_result",
        "query_id": QUERY,
        "status": "ok",
        "entries": [ENTRY],
    }
    frame.update(overrides)
    return frame


def state_names(socket: FakeSocket) -> list[str]:
    return [
        frame["state"]
        for frame in socket.frames
        if isinstance(frame, dict) and frame.get("type") == "session_state"
    ]


async def test_the_session_walks_processing_speaking_listening_around_the_answer() -> None:
    conversations = CalendarConversations(*answer_events())
    turn = turn_for(conversations)
    voice = listening_session(turn)
    socket = FakeSocket()

    await _device_result(socket, voice, modes_for(turn), control())  # type: ignore[arg-type]

    assert state_names(socket) == ["PROCESSING", "SPEAKING", "LISTENING"]
    assert voice.state is VoiceState.LISTENING
    texts = [
        frame["text"]
        for frame in socket.frames
        if isinstance(frame, dict) and frame.get("type") == "text_delta"
    ]
    assert texts == [ANSWER]
    assert any(isinstance(frame, bytes) for frame in socket.frames)


async def test_a_session_that_is_busy_drops_the_result() -> None:
    conversations = CalendarConversations(*answer_events())
    turn = turn_for(conversations)
    voice = listening_session(turn)
    voice.transition(VoiceState.PROCESSING)
    socket = FakeSocket()

    await _device_result(socket, voice, modes_for(turn), control())  # type: ignore[arg-type]

    assert socket.frames == []
    assert conversations.results == []
    assert voice.state is VoiceState.PROCESSING


async def test_a_malformed_result_is_ignored() -> None:
    conversations = CalendarConversations(*answer_events())
    turn = turn_for(conversations)
    voice = listening_session(turn)
    socket = FakeSocket()
    modes = modes_for(turn)

    for bad in (
        control(query_id=None),
        control(query_id=""),
        control(query_id="x" * 65),
        control(status=None),
        control(status=7),
    ):
        await _device_result(socket, voice, modes, bad)  # type: ignore[arg-type]

    assert socket.frames == []
    assert conversations.results == []
    assert voice.state is VoiceState.LISTENING


async def test_the_entries_are_bounded_and_only_objects_pass() -> None:
    conversations = CalendarConversations(*answer_events())
    turn = turn_for(conversations)
    voice = listening_session(turn)
    socket = FakeSocket()

    crowd = [dict(ENTRY, title=f"Item {index}") for index in range(80)] + ["text", 3, None]
    frame = control(entries=crowd)
    await _device_result(socket, voice, modes_for(turn), frame)  # type: ignore[arg-type]

    (result,) = conversations.results
    assert len(result.entries) == 50
    assert all(isinstance(entry, dict) for entry in result.entries)


async def test_entries_that_are_not_a_list_become_none() -> None:
    conversations = CalendarConversations(*answer_events())
    turn = turn_for(conversations)
    voice = listening_session(turn)

    await _device_result(  # type: ignore[arg-type]
        FakeSocket(), voice, modes_for(turn), control(entries="not a list")
    )

    (result,) = conversations.results
    assert result.entries == ()


async def test_the_session_is_left_listening_when_the_answer_fails() -> None:
    conversations = CalendarConversations(raises=RuntimeError("boom"))
    turn = turn_for(conversations)
    voice = listening_session(turn)
    socket = FakeSocket()

    await _device_result(socket, voice, modes_for(turn), control())  # type: ignore[arg-type]

    assert voice.state is VoiceState.LISTENING
    assert state_names(socket)[-1] == "LISTENING"
