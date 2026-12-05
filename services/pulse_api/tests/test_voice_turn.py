"""The end-to-end voice turn (M5, backend half).

No microphone, no network, no database, no model. What *is* real: the
``VoiceSession`` state machine, the repository's own ``MockSTTProvider``, the
``VoiceTurn`` orchestration, ``TurnCompletion``, a real ``BrainOrchestrator``
with the ports production wires, and the ``TTSProvider`` contract. What is
faked: the database behind the conversation service, the model gateway, and the
synthesiser's HTTP -- none of which can run in this environment.

What these tests are responsible for:

* speech becomes an ordinary conversation turn, once, and only when final;
* the same Brain answers a spoken question as a typed one -- M2 extraction, M3a
  memory, M3b context, M4 knowledge, all of it;
* the reply reaches the synthesiser and the audio reaches the caller;
* every provider failure costs the turn something and the session nothing;
* nothing from a provider -- credential, exception text, status code -- can
  reach the socket.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    error,
    response_completed,
    response_started,
    text_delta,
)
from app.brain.intent import ExecutionContext, Intent, RequestType
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.conversation.errors import ConversationNotFoundError
from app.conversation.local_time import LocalClock
from app.conversation.service import TurnRequest
from app.permissions.capabilities import Capability, PermissionState, evaluate
from app.voice.contracts import (
    MAX_AUDIO_FRAME_BYTES,
    AudioChunk,
    AudioFormat,
    Transcript,
    TranscriptKind,
    VoiceEvent,
    VoiceEventType,
    VoiceState,
    VoiceUnavailableReason,
)
from app.voice.errors import VoiceUnavailableError
from app.voice.session import VoiceSession, VoiceSessionConfig
from app.voice.stt import MockSTTProvider
from app.voice.tts import NullTTSProvider
from app.voice.turn import SPEECH_UNAVAILABLE, VoiceTurn

USER = UUID("11111111-1111-4111-8111-111111111111")
CONVERSATION = UUID("22222222-2222-4222-8222-222222222222")

#: Must never appear on the wire, in any frame, for any reason.
PROVIDER_KEY = "tvly-live-must-never-appear"

SPOKEN = "did the bridge reopen?"
REPLY = "Yes, it reopened on Tuesday."


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------
class FakeConversations:
    """The conversation service's three voice-facing methods.

    Records what it was asked to do. ``stream_turn`` is where persistence and
    the Brain live in production; this double replays a scripted stream so the
    voice layer's own behaviour is what the assertions are about.
    """

    def __init__(
        self,
        *events: BrainEvent,
        known: set[UUID] | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.events = events
        self.known = known if known is not None else {CONVERSATION}
        self.raises = raises
        self.requests: list[TurnRequest] = []
        self.created = 0

    async def create_conversation(self, user_id: UUID, *, title: str | None = None) -> Any:
        self.created += 1
        return type("Conversation", (), {"id": CONVERSATION})()

    async def get_conversation(self, user_id: UUID, conversation_id: UUID) -> Any:
        if conversation_id not in self.known:
            raise ConversationNotFoundError(str(conversation_id))
        return type("Conversation", (), {"id": conversation_id})()

    async def stream_turn(
        self, user_id: UUID, request: TurnRequest, *, request_id: UUID | None = None
    ) -> AsyncIterator[BrainEvent]:
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        for event in self.events:
            yield event


class BrainBackedConversations(FakeConversations):
    """A conversation service whose ``stream_turn`` runs a real Brain.

    The orchestrator, its ports and its routing are the production ones, so a
    spoken question really does go through intent extraction, the permission
    gate and information gathering -- not past them.
    """

    def __init__(self, brain: BrainOrchestrator) -> None:
        super().__init__()
        self.brain = brain

    async def stream_turn(
        self, user_id: UUID, request: TurnRequest, *, request_id: UUID | None = None
    ) -> AsyncIterator[BrainEvent]:
        self.requests.append(request)
        context = ExecutionContext(
            request_id=request_id or uuid4(),
            user_id=user_id,
            conversation_id=request.conversation_id,
        )
        async for event in self.brain.stream(request.text, context):
            yield event


class FakeTTS:
    """A synthesiser with the real contract: text in, audio chunks out."""

    provider_id = "fake"

    def __init__(
        self,
        chunks: tuple[bytes, ...] = (b"AUDIO-1", b"AUDIO-2"),
        *,
        error: Exception | None = None,
    ) -> None:
        self.chunks = chunks
        self.error = error
        self.texts: list[str] = []
        self.languages: list[str] = []
        self.closed = 0
        self.completed = 0

    def capabilities(self) -> Any:
        return None

    async def health(self) -> bool:
        return True

    async def synthesize(self, text: str, language: str) -> AsyncIterator[bytes]:
        self.texts.append(text)
        self.languages.append(language)
        if self.error is not None:
            raise self.error
        try:
            for chunk in self.chunks:
                yield chunk
            self.completed += 1
        finally:
            # Stands in for the provider socket the real adapter tears down
            # here. Counting it is how "the stream was closed" becomes visible.
            self.closed += 1


class RecordingPort:
    """A Brain port that records whether it was asked for anything."""

    def __init__(self, items: tuple[str, ...]) -> None:
        self.items = items
        self.calls = 0

    async def retrieve(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        self.calls += 1
        return self.items

    async def query(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        self.calls += 1
        return self.items


class StubExtractor:
    def __init__(self, request_types: tuple[RequestType, ...]) -> None:
        self.request_types = request_types
        self.texts: list[str] = []

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        self.texts.append(text)
        return Intent(goal=text.strip()[:200], request_types=self.request_types)


class CapturingResponder:
    """Stands in for the model, recording what the Brain gathered for it."""

    def __init__(self, reply: str = REPLY) -> None:
        self.reply = reply
        self.information: Any = None

    async def generate(
        self, intent: Intent, context: ExecutionContext, information: Any
    ) -> AsyncIterator[BrainEvent]:
        self.information = information
        yield response_started(context.trace_id, response_mode="VOICE")
        yield text_delta(context.trace_id, self.reply)
        yield response_completed(context.trace_id, state="COMPLETE")


class FakePermissions:
    def __init__(self, granted: set[Capability] | None = None) -> None:
        self.granted = granted if granted is not None else set(Capability)

    async def check(self, capability: Capability, scope: Any = None) -> Any:
        state = PermissionState.ALWAYS if capability in self.granted else None
        return evaluate(capability, state)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def final(text: str = SPOKEN) -> Transcript:
    return Transcript(text=text, kind=TranscriptKind.FINAL, language="en")


def partial(text: str) -> Transcript:
    return Transcript(text=text, kind=TranscriptKind.PARTIAL, language="en")


def completed_stream(reply: str = REPLY) -> tuple[BrainEvent, ...]:
    trace = str(uuid4())
    return (
        response_started(trace, response_mode="VOICE"),
        text_delta(trace, reply),
        response_completed(trace, state="COMPLETE"),
    )


async def audio_stream(count: int = 3) -> AsyncIterator[AudioChunk]:
    for index in range(count):
        yield AudioChunk(data=b"\x00\x01" * 32, sequence=index)


def session_with(
    conversations: FakeConversations,
    tts: Any,
    *,
    script: tuple[Transcript, ...] = (),
    stt: MockSTTProvider | None = None,
) -> tuple[VoiceSession, MockSTTProvider]:
    provider = stt or MockSTTProvider(script or (final(),))
    turn = VoiceTurn(conversations, tts, USER, conversation_id=CONVERSATION)  # type: ignore[arg-type]
    return (
        VoiceSession(provider, USER, VoiceSessionConfig(), turn=turn),
        provider,
    )


async def run(session: VoiceSession, chunks: int = 3) -> list[Any]:
    return [item async for item in session.listen(audio_stream(chunks))]


def of_type(items: list[Any], event_type: Any) -> list[Any]:
    return [
        item
        for item in items
        if isinstance(item, BrainEvent | VoiceEvent) and item.type is event_type
    ]


def states(items: list[Any]) -> list[str]:
    return [
        str(item.payload["state"])
        for item in items
        if isinstance(item, VoiceEvent) and item.type is VoiceEventType.SESSION_STATE
    ]


# ---------------------------------------------------------------------------
# Audio reaches the existing transcriber
# ---------------------------------------------------------------------------
async def test_audio_reaches_the_stt_provider() -> None:
    conversations = FakeConversations(*completed_stream())
    session, provider = session_with(conversations, FakeTTS())

    await run(session, chunks=4)

    assert provider.sessions == 1
    assert provider.chunks_received == 4


async def test_a_frame_over_the_limit_cannot_be_constructed() -> None:
    """The transport's bound is the contract's bound, so an oversized frame is
    refused where it is built rather than buffered and forwarded."""
    try:
        AudioChunk(data=b"\x00" * (MAX_AUDIO_FRAME_BYTES + 1))
    except ValueError:
        return
    raise AssertionError("An oversized audio frame must be refused.")


# ---------------------------------------------------------------------------
# A final transcript becomes an ordinary conversation turn
# ---------------------------------------------------------------------------
async def test_a_final_transcript_enters_the_conversation_pipeline() -> None:
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(conversations, FakeTTS())

    await run(session)

    assert len(conversations.requests) == 1
    assert conversations.requests[0].text == SPOKEN
    assert conversations.requests[0].conversation_id == CONVERSATION


async def test_one_utterance_produces_exactly_one_turn() -> None:
    """One user transcript, one assistant reply. Persistence belongs to the
    pipeline this delegates to, and it is handed the turn once."""
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(
        conversations, FakeTTS(), script=(partial("did the"), partial("did the br"), final())
    )

    await run(session)

    assert len(conversations.requests) == 1


async def test_partial_transcripts_create_no_turns() -> None:
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(
        conversations, FakeTTS(), script=(partial("did the"), partial("did the bridge"))
    )

    items = await run(session)

    assert conversations.requests == []
    assert of_type(items, VoiceEventType.TRANSCRIPT_PARTIAL)


async def test_an_empty_final_transcript_creates_no_turn() -> None:
    """Silence is a real observation. It is not a question."""
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(conversations, FakeTTS(), script=(final("   "),))

    await run(session)

    assert conversations.requests == []


async def test_the_transcript_is_what_is_sent_never_the_audio() -> None:
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(conversations, FakeTTS())

    await run(session)

    sent = conversations.requests[0].text
    assert sent == SPOKEN
    assert isinstance(sent, str)


# ---------------------------------------------------------------------------
# The same Brain answers a spoken question
# ---------------------------------------------------------------------------
async def test_a_voice_turn_uses_the_existing_intent_extraction() -> None:
    extractor = StubExtractor((RequestType.CONVERSATION,))
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=extractor, response=CapturingResponder()),
    )
    conversations = BrainBackedConversations(brain)
    session, _ = session_with(conversations, FakeTTS())

    await run(session)

    assert extractor.texts == [SPOKEN]


async def test_a_voice_turn_retrieves_memory_like_a_typed_one() -> None:
    memory = RecordingPort(("Prefers espresso",))
    responder = CapturingResponder()
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor((RequestType.MEMORY_RETRIEVAL,)),
            memory=memory,
            response=responder,
        ),
    )
    session, _ = session_with(BrainBackedConversations(brain), FakeTTS())

    await run(session)

    assert memory.calls == 1
    assert responder.information.memories == ("Prefers espresso",)


async def test_a_voice_turn_looks_information_up_like_a_typed_one() -> None:
    knowledge = RecordingPort(("The bridge reopened",))
    responder = CapturingResponder()
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor((RequestType.INFORMATION,)),
            knowledge=knowledge,
            response=responder,
        ),
    )
    session, _ = session_with(BrainBackedConversations(brain), FakeTTS())

    await run(session)

    assert knowledge.calls == 1
    assert responder.information.knowledge == ("The bridge reopened",)


async def test_a_denied_permission_stops_a_spoken_memory_turn() -> None:
    memory = RecordingPort(("Prefers espresso",))
    brain = BrainOrchestrator(
        FakePermissions(granted=set()),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor((RequestType.MEMORY_RETRIEVAL,)),
            memory=memory,
            response=CapturingResponder(),
        ),
    )
    tts = FakeTTS()
    session, _ = session_with(BrainBackedConversations(brain), tts)

    await run(session)

    assert memory.calls == 0


async def test_the_spoken_question_is_not_repeated_into_the_turn() -> None:
    """The transcript is the turn's content, supplied once. History belongs to
    the pipeline, which M3b already keeps from duplicating it."""
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(conversations, FakeTTS())

    await run(session)

    assert [request.text for request in conversations.requests] == [SPOKEN]


# ---------------------------------------------------------------------------
# The reply is spoken
# ---------------------------------------------------------------------------
async def test_the_model_reply_reaches_the_synthesiser() -> None:
    tts = FakeTTS()
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    await run(session)

    assert tts.texts == [REPLY]


async def test_synthesised_audio_reaches_the_caller() -> None:
    tts = FakeTTS((b"ONE", b"TWO"))
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    items = await run(session)

    audio = [item for item in items if isinstance(item, AudioChunk)]
    assert [chunk.data for chunk in audio] == [b"ONE", b"TWO"]
    assert [chunk.sequence for chunk in audio] == [0, 1]


async def test_audio_is_announced_before_it_arrives() -> None:
    """A client cannot play bytes it cannot decode, so the format comes first."""
    session, _ = session_with(FakeConversations(*completed_stream()), FakeTTS())

    items = await run(session)

    announcements = of_type(items, EventType.AUDIO_STARTED)
    assert len(announcements) == 1
    assert announcements[0].payload["encoding"] == AudioFormat().encoding.value
    assert announcements[0].payload["sample_rate_hz"] == AudioFormat().sample_rate_hz

    first_audio = next(index for index, item in enumerate(items) if isinstance(item, AudioChunk))
    assert items.index(announcements[0]) < first_audio


async def test_a_long_chunk_is_split_to_the_transport_limit() -> None:
    oversized = b"\x01" * (MAX_AUDIO_FRAME_BYTES + 100)
    session, _ = session_with(FakeConversations(*completed_stream()), FakeTTS((oversized,)))

    items = await run(session)

    audio = [item for item in items if isinstance(item, AudioChunk)]
    assert len(audio) == 2
    assert all(len(chunk.data) <= MAX_AUDIO_FRAME_BYTES for chunk in audio)
    assert b"".join(chunk.data for chunk in audio) == oversized


async def test_the_reply_text_is_streamed_before_the_audio() -> None:
    """The provider's contract is text-in, audio-out per utterance, so the words
    arrive while they are generated and the audio after they are finished."""
    session, _ = session_with(FakeConversations(*completed_stream()), FakeTTS())

    items = await run(session)

    last_text = max(
        index
        for index, item in enumerate(items)
        if isinstance(item, BrainEvent) and item.type is EventType.TEXT_DELTA
    )
    first_audio = next(index for index, item in enumerate(items) if isinstance(item, AudioChunk))
    assert last_text < first_audio


# ---------------------------------------------------------------------------
# The declared lifecycle
# ---------------------------------------------------------------------------
async def test_a_turn_moves_through_the_declared_states() -> None:
    session, _ = session_with(FakeConversations(*completed_stream()), FakeTTS())

    items = await run(session)

    assert states(items) == [
        VoiceState.LISTENING.value,
        VoiceState.PROCESSING.value,
        VoiceState.SPEAKING.value,
        VoiceState.LISTENING.value,
    ]
    assert session.state is VoiceState.IDLE or session.state is VoiceState.LISTENING


async def test_the_session_is_ready_for_another_turn_afterwards() -> None:
    session, _ = session_with(FakeConversations(*completed_stream()), FakeTTS())

    await run(session)

    assert session.state is VoiceState.LISTENING


async def test_a_session_without_an_answering_half_only_transcribes() -> None:
    """Transcription alone stays available, and says nothing it did not do."""
    provider = MockSTTProvider((final(),))
    session = VoiceSession(provider, USER, VoiceSessionConfig())

    items = await run(session)

    assert not [item for item in items if isinstance(item, AudioChunk)]
    assert of_type(items, VoiceEventType.TRANSCRIPT_FINAL)


# ---------------------------------------------------------------------------
# Failure costs the turn, never the session
# ---------------------------------------------------------------------------
async def test_a_transcriber_outage_is_reported_and_not_raised() -> None:
    provider = MockSTTProvider(
        (final(),),
        fail_with=VoiceUnavailableError.of(
            VoiceUnavailableReason.PROVIDER_ERROR,
            f"connection refused using {PROVIDER_KEY}",
            retryable=False,
            user_message="I couldn't hear you just now.",
        ),
    )
    conversations = FakeConversations(*completed_stream())
    session, _ = session_with(conversations, FakeTTS(), stt=provider)

    items = await run(session)

    errors = of_type(items, VoiceEventType.VOICE_ERROR)
    assert errors
    assert conversations.requests == []
    assert PROVIDER_KEY not in "".join(str(item) for item in items)


async def test_a_model_failure_leaves_the_session_usable() -> None:
    trace = str(uuid4())
    conversations = FakeConversations(
        response_started(trace, response_mode="VOICE"),
        error(trace, ErrorCode.PROVIDER_UNAVAILABLE, "I can't answer right now."),
    )
    tts = FakeTTS()
    session, _ = session_with(conversations, tts)

    items = await run(session)

    assert of_type(items, EventType.ERROR)
    assert tts.texts == []  # nothing was said, so nothing is spoken
    assert states(items)[-1] == VoiceState.LISTENING.value


async def test_an_unexpected_pipeline_failure_is_reported_safely() -> None:
    conversations = FakeConversations(raises=RuntimeError(f"psql: {PROVIDER_KEY}"))
    session, _ = session_with(conversations, FakeTTS())

    items = await run(session)

    errors = of_type(items, EventType.ERROR)
    assert len(errors) == 1
    assert errors[0].payload["code"] == ErrorCode.INTERNAL_ERROR.value
    assert PROVIDER_KEY not in str(errors[0].payload)
    assert states(items)[-1] == VoiceState.LISTENING.value


async def test_an_unavailable_synthesiser_still_delivers_the_answer() -> None:
    """The real null provider, which raises rather than yielding silence."""
    session, _ = session_with(FakeConversations(*completed_stream()), NullTTSProvider())

    items = await run(session)

    assert [item for item in items if isinstance(item, AudioChunk)] == []
    assert of_type(items, EventType.TEXT_DELTA)
    errors = of_type(items, EventType.ERROR)
    assert errors and errors[0].payload["code"] == ErrorCode.PROVIDER_UNAVAILABLE.value
    assert states(items)[-1] == VoiceState.LISTENING.value


async def test_a_synthesiser_crash_never_leaks_its_detail() -> None:
    tts = FakeTTS(error=RuntimeError(f"401 from provider, key={PROVIDER_KEY}"))
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    items = await run(session)

    errors = of_type(items, EventType.ERROR)
    assert errors
    assert errors[0].payload["message"] == SPEECH_UNAVAILABLE
    assert PROVIDER_KEY not in "".join(str(item) for item in items)
    assert "401" not in "".join(str(item) for item in items)


async def test_a_classified_synthesis_failure_shows_its_safe_message() -> None:
    tts = FakeTTS(
        error=VoiceUnavailableError.of(
            VoiceUnavailableReason.LANGUAGE_UNSUPPORTED,
            f"no model covers this language (key {PROVIDER_KEY})",
            retryable=False,
            user_message="I can understand that language but I can't speak it yet.",
        )
    )
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    items = await run(session)

    errors = of_type(items, EventType.ERROR)
    assert errors[0].payload["message"].startswith("I can understand that language")
    assert PROVIDER_KEY not in "".join(str(item) for item in items)


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------
async def test_the_audio_stream_is_closed_when_the_turn_ends() -> None:
    tts = FakeTTS()
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    await run(session)

    assert tts.closed == 1


async def test_abandoning_the_session_closes_the_audio_stream() -> None:
    """A disconnect stops consumption mid-stream. The provider socket behind
    the generator must not be left open by it."""
    tts = FakeTTS((b"ONE", b"TWO", b"THREE", b"FOUR"))
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    stream = session.listen(audio_stream(2))
    seen = 0
    async for item in stream:
        if isinstance(item, AudioChunk):
            seen += 1
            if seen == 1:
                break
    await stream.aclose()

    assert tts.closed == 1
    assert tts.completed == 0


async def test_an_interrupt_stops_the_answer() -> None:
    tts = FakeTTS((b"ONE", b"TWO", b"THREE"))
    session, _ = session_with(FakeConversations(*completed_stream()), tts)

    stream = session.listen(audio_stream(2))
    items = []
    async for item in stream:
        items.append(item)
        if isinstance(item, BrainEvent) and item.type is EventType.TEXT_DELTA:
            session.interrupt()
    await stream.aclose()

    assert [item for item in items if isinstance(item, AudioChunk)] == []
    assert tts.closed <= 1


# ---------------------------------------------------------------------------
# The conversation a session speaks into
# ---------------------------------------------------------------------------
async def test_a_conversation_is_created_only_when_something_is_said() -> None:
    conversations = FakeConversations(*completed_stream())
    turn = VoiceTurn(conversations, FakeTTS(), USER)  # type: ignore[arg-type]

    assert turn.conversation_id is None
    assert conversations.created == 0

    async for _ in turn.respond(SPOKEN, language="en"):
        pass

    assert conversations.created == 1
    assert turn.conversation_id == CONVERSATION


async def test_a_second_utterance_reuses_the_same_conversation() -> None:
    conversations = FakeConversations(*completed_stream())
    turn = VoiceTurn(conversations, FakeTTS(), USER)  # type: ignore[arg-type]

    for _ in range(2):
        async for _ in turn.respond(SPOKEN, language="en"):
            pass

    assert conversations.created == 1
    assert len(conversations.requests) == 2


async def test_a_conversation_belonging_to_someone_else_is_refused() -> None:
    """A client-supplied id is a request, not an authorisation."""
    conversations = FakeConversations(*completed_stream(), known=set())
    turn = VoiceTurn(conversations, FakeTTS(), USER)  # type: ignore[arg-type]

    try:
        await turn.use_conversation(uuid4())
    except ConversationNotFoundError:
        assert turn.conversation_id is None
        return
    raise AssertionError("An unknown conversation must not be adopted.")


async def test_the_detected_language_is_what_pulse_speaks() -> None:
    tts = FakeTTS()
    provider = MockSTTProvider(
        (Transcript(text="mikor nyit ki a híd?", kind=TranscriptKind.FINAL, language="hu"),)
    )
    session, _ = session_with(FakeConversations(*completed_stream()), tts, stt=provider)

    await run(session)

    assert tts.languages == ["hu"]


# ---------------------------------------------------------------------------
# The person's own clock
# ---------------------------------------------------------------------------
async def test_a_spoken_turn_carries_the_persons_local_time() -> None:
    """What "tomorrow" means depends on where the person is, and a session runs a long while."""
    seconds = [10.0]
    start = datetime.now(UTC).astimezone(timezone(timedelta(hours=2)))
    clock = LocalClock(start, monotonic=lambda: seconds[0])
    conversations = FakeConversations(*completed_stream())
    turn = VoiceTurn(conversations, FakeTTS(), USER, local_clock=clock)  # type: ignore[arg-type]

    seconds[0] += 600  # ten minutes after the socket opened
    async for _ in turn.respond(SPOKEN, language="en"):
        pass

    assert conversations.requests[0].local_time == start + timedelta(seconds=600)


async def test_a_spoken_turn_without_a_clock_has_no_local_time() -> None:
    conversations = FakeConversations(*completed_stream())
    turn = VoiceTurn(conversations, FakeTTS(), USER)  # type: ignore[arg-type]

    async for _ in turn.respond(SPOKEN, language="en"):
        pass

    assert conversations.requests[0].local_time is None


# ---------------------------------------------------------------------------
# Car mode
# ---------------------------------------------------------------------------
async def test_a_spoken_turn_is_not_in_car_mode_unless_the_phone_asked() -> None:
    conversations = FakeConversations(*completed_stream())
    turn = VoiceTurn(conversations, FakeTTS(), USER)  # type: ignore[arg-type]

    async for _ in turn.respond(SPOKEN, language="en"):
        pass

    assert conversations.requests[0].car_mode is False


async def test_a_spoken_turn_carries_car_mode_when_the_phone_asked() -> None:
    conversations = FakeConversations(*completed_stream())
    turn = VoiceTurn(conversations, FakeTTS(), USER, car_mode=True)  # type: ignore[arg-type]

    async for _ in turn.respond(SPOKEN, language="en"):
        pass

    assert conversations.requests[0].car_mode is True
