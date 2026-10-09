"""Voice session lifecycle tests (TASK 09).

No provider credential and no network. TASK 09's acceptance is that the
provider can be mocked and interruption is handled, so every behaviour the real
adapter must exhibit is scripted here.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from app.voice.contracts import (
    AudioChunk,
    AudioEncoding,
    AudioFormat,
    Transcript,
    TranscriptKind,
    VoiceEvent,
    VoiceEventType,
    VoiceState,
    VoiceUnavailableReason,
)
from app.voice.errors import InvalidVoiceStateError, VoiceUnavailableError
from app.voice.session import VoiceSession, VoiceSessionConfig
from app.voice.stt import MockSTTProvider, NullSTTProvider

USER = uuid4()


async def frames(count: int = 3, *, delay: float = 0.0) -> AsyncIterator[AudioChunk]:
    for index in range(count):
        if delay:
            await asyncio.sleep(delay)
        yield AudioChunk(data=b"\x00\x01" * 160, sequence=index)


def session(provider: object, **config: object) -> VoiceSession:
    return VoiceSession(
        provider,  # type: ignore[arg-type]
        USER,
        VoiceSessionConfig(**config),  # type: ignore[arg-type]
    )


async def collect(voice: VoiceSession, audio: AsyncIterator[AudioChunk]) -> list[Any]:
    return [event async for event in voice.listen(audio)]


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------
def test_a_session_starts_idle() -> None:
    assert session(MockSTTProvider()).state is VoiceState.IDLE


def test_illegal_transitions_are_rejected() -> None:
    """The microphone indicator is derived from this; a wrong state lies."""
    voice = session(MockSTTProvider())

    with pytest.raises(InvalidVoiceStateError):
        voice.transition(VoiceState.SPEAKING)

    assert voice.state is VoiceState.IDLE


def test_the_documented_lifecycle_is_walkable() -> None:
    """Blueprint §13.2."""
    voice = session(MockSTTProvider())

    for state in (
        VoiceState.LISTENING,
        VoiceState.PROCESSING,
        VoiceState.SPEAKING,
        VoiceState.INTERRUPTED,
        VoiceState.LISTENING,
        VoiceState.IDLE,
    ):
        voice.transition(state)

    assert voice.state is VoiceState.IDLE


def test_speaking_can_always_be_interrupted() -> None:
    voice = session(MockSTTProvider())
    voice.transition(VoiceState.LISTENING)
    voice.transition(VoiceState.PROCESSING)
    voice.transition(VoiceState.SPEAKING)

    voice.interrupt()

    assert voice.state is VoiceState.INTERRUPTED
    assert voice.interrupted is True


def test_interrupt_is_never_refused() -> None:
    """The one refusal a user cannot forgive."""
    for state in VoiceState:
        voice = session(MockSTTProvider())
        voice._state = state
        voice.interrupt()
        assert voice.interrupted is True


def test_resume_clears_the_interrupt() -> None:
    voice = session(MockSTTProvider())
    voice.transition(VoiceState.LISTENING)
    voice.transition(VoiceState.PROCESSING)
    voice.transition(VoiceState.SPEAKING)
    voice.interrupt()

    voice.resume()

    assert voice.interrupted is False
    assert voice.state is VoiceState.LISTENING


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------
async def test_a_session_yields_partials_then_a_final() -> None:
    voice = session(MockSTTProvider())

    events = await collect(voice, frames())
    types = [event.type for event in events]

    assert types[0] is VoiceEventType.SESSION_STARTED
    assert VoiceEventType.TRANSCRIPT_PARTIAL in types
    assert VoiceEventType.TRANSCRIPT_FINAL in types
    assert types.index(VoiceEventType.TRANSCRIPT_PARTIAL) < types.index(
        VoiceEventType.TRANSCRIPT_FINAL
    )


async def test_partial_and_final_are_explicitly_distinguished() -> None:
    """A client switching on one field must not act on a revisable guess."""
    voice = session(MockSTTProvider())

    events = await collect(voice, frames())
    transcripts = [
        event
        for event in events
        if event.type in (VoiceEventType.TRANSCRIPT_PARTIAL, VoiceEventType.TRANSCRIPT_FINAL)
    ]

    assert all("is_final" in event.payload for event in transcripts)
    assert [event.payload["is_final"] for event in transcripts] == [False, False, True]


def test_only_a_final_transcript_is_actionable() -> None:
    partial = Transcript(text="Szia", kind=TranscriptKind.PARTIAL)
    final = Transcript(text="Szia", kind=TranscriptKind.FINAL)
    empty_final = Transcript(text="   ", kind=TranscriptKind.FINAL)

    assert partial.is_actionable is False
    assert final.is_actionable is True
    assert empty_final.is_actionable is False


async def test_speech_start_and_stop_bracket_the_transcripts() -> None:
    voice = session(MockSTTProvider())

    types = [event.type for event in await collect(voice, frames())]

    assert types.index(VoiceEventType.SPEECH_STARTED) < types.index(VoiceEventType.TRANSCRIPT_FINAL)
    assert types[-1] is VoiceEventType.SPEECH_STOPPED


async def test_audio_is_forwarded_to_the_provider() -> None:
    provider = MockSTTProvider()
    voice = session(provider)

    await collect(voice, frames(count=5))

    assert provider.chunks_received == 5


# ---------------------------------------------------------------------------
# Interruption during transcription
# ---------------------------------------------------------------------------
async def test_interrupting_stops_emitting_transcripts() -> None:
    """Anything after an interrupt is about a question already abandoned."""
    provider = MockSTTProvider(delay=0.01)
    voice = session(provider)

    events: list[VoiceEvent] = []
    async for event in voice.listen(frames(count=10, delay=0.01)):
        if not isinstance(event, VoiceEvent):
            continue  # audio and Brain events carry no transcript state
        events.append(event)
        if event.type is VoiceEventType.TRANSCRIPT_PARTIAL:
            voice.interrupt()

    stopped = [e for e in events if e.type is VoiceEventType.SPEECH_STOPPED]
    assert stopped
    assert stopped[-1].payload["interrupted"] is True
    assert VoiceEventType.TRANSCRIPT_FINAL not in [e.type for e in events]


# ---------------------------------------------------------------------------
# Language
# ---------------------------------------------------------------------------
async def test_the_detected_language_is_reported() -> None:
    voice = session(MockSTTProvider())

    events = await collect(voice, frames())
    detected = [e for e in events if e.type is VoiceEventType.LANGUAGE_DETECTED]

    assert detected
    assert detected[0].payload["language"] == "hu"
    assert voice.detected_language == "hu"


async def test_a_language_switch_does_not_reset_the_session() -> None:
    """Voice Spec §5: context is preserved across a language change."""
    provider = MockSTTProvider(
        script=[
            Transcript("Szia", TranscriptKind.PARTIAL, language="hu", sequence=0),
            Transcript("Szia there", TranscriptKind.PARTIAL, language="en", sequence=1),
            Transcript("hello there", TranscriptKind.FINAL, language="en", sequence=2),
        ]
    )
    voice = session(provider)
    session_id = voice.session_id

    events = await collect(voice, frames())
    detected = [e for e in events if e.type is VoiceEventType.LANGUAGE_DETECTED]

    assert [e.payload["language"] for e in detected] == ["hu", "en"]
    assert detected[1].payload["previous"] == "hu"
    assert voice.session_id == session_id
    assert voice.reconnects == 0


async def test_a_locked_language_governs_output_while_detection_continues() -> None:
    """Hungarian-locked user speaking English is still answered in Hungarian."""
    provider = MockSTTProvider(
        script=[Transcript("hello", TranscriptKind.FINAL, language="en", sequence=0)]
    )
    voice = session(provider, preferred_language="hu")

    events = await collect(voice, frames())
    detected = next(e for e in events if e.type is VoiceEventType.LANGUAGE_DETECTED)

    assert detected.payload["language"] == "en"
    assert detected.payload["output_language"] == "hu"
    assert detected.payload["substituted"] is True
    assert voice.output_language() == ("hu", True)


async def test_an_unsupported_language_falls_back_and_says_so() -> None:
    provider = MockSTTProvider(
        script=[Transcript("konnichiwa", TranscriptKind.FINAL, language="ja")]
    )
    voice = session(provider)

    events = await collect(voice, frames())
    detected = next(e for e in events if e.type is VoiceEventType.LANGUAGE_DETECTED)

    assert detected.payload["supported"] is False
    assert detected.payload["output_language"] == "en"
    assert detected.payload["substituted"] is True


async def test_hungarian_text_survives_the_pipeline() -> None:
    provider = MockSTTProvider(
        script=[
            Transcript(
                "Hány percet játszott Szoboszlai?",
                TranscriptKind.FINAL,
                language="hu",
            )
        ]
    )
    voice = session(provider)

    events = await collect(voice, frames())
    final = next(e for e in events if e.type is VoiceEventType.TRANSCRIPT_FINAL)

    assert final.payload["text"] == "Hány percet játszott Szoboszlai?"


# ---------------------------------------------------------------------------
# Reconnect and failure
# ---------------------------------------------------------------------------
async def test_a_retryable_failure_reconnects_with_prior_text() -> None:
    """Text conditioning: a resumed session continues, not restarts."""
    provider = _ReconnectingProvider()
    voice = session(provider)

    events = await collect(voice, frames(count=6))
    finals = [e for e in events if e.type is VoiceEventType.TRANSCRIPT_FINAL]

    assert voice.reconnects == 1
    assert provider.sessions == 2
    assert provider.prior_texts[-1] == "first part"
    assert finals


async def test_a_non_retryable_failure_does_not_reconnect() -> None:
    """Retrying an unconfigured provider only delays the honest answer."""
    provider = MockSTTProvider(
        fail_with=VoiceUnavailableError.of(
            VoiceUnavailableReason.NOT_CONFIGURED, "no key", retryable=False
        )
    )
    voice = session(provider)

    events = await collect(voice, frames())
    errors = [e for e in events if e.type is VoiceEventType.VOICE_ERROR]

    assert voice.reconnects == 0
    assert errors[-1].payload["retrying"] is False
    assert voice.state is VoiceState.ERROR


async def test_reconnect_attempts_are_bounded() -> None:
    provider = MockSTTProvider(
        fail_with=VoiceUnavailableError.of(
            VoiceUnavailableReason.CONNECTION_LOST, "dropped", retryable=True
        )
    )
    voice = session(provider, max_reconnect_attempts=2)

    await collect(voice, frames())

    assert voice.reconnects == 2
    assert voice.state is VoiceState.ERROR


async def test_the_null_provider_raises_rather_than_returning_silence() -> None:
    """Silence means the user said nothing. An outage is not silence."""
    voice = session(NullSTTProvider())

    events = await collect(voice, frames())
    errors = [e for e in events if e.type is VoiceEventType.VOICE_ERROR]

    assert errors
    assert errors[-1].payload["reason"] == "NOT_CONFIGURED"
    assert VoiceEventType.TRANSCRIPT_FINAL not in [e.type for e in events]


# ---------------------------------------------------------------------------
# Audio handling
# ---------------------------------------------------------------------------
def test_an_oversized_frame_is_rejected() -> None:
    from app.voice.contracts import MAX_AUDIO_FRAME_BYTES

    with pytest.raises(ValueError):
        AudioChunk(data=b"\x00" * (MAX_AUDIO_FRAME_BYTES + 1))


def test_audio_chunk_repr_never_renders_the_audio() -> None:
    """A repr ends up in logs, and this is the user's voice."""
    chunk = AudioChunk(data=b"\xde\xad\xbe\xef" * 100)

    rendered = repr(chunk)

    assert "\\xde" not in rendered
    assert "bytes=400" in rendered


def test_stereo_audio_is_rejected() -> None:
    """Accepting it would mean silently discarding a channel."""
    with pytest.raises(ValueError):
        AudioFormat(channels=2)


def test_an_unsupported_sample_rate_is_rejected() -> None:
    with pytest.raises(ValueError):
        AudioFormat(sample_rate_hz=11_025)


def test_supported_formats_are_accepted() -> None:
    audio = AudioFormat(encoding=AudioEncoding.MULAW, sample_rate_hz=8_000)

    assert audio.channels == 1


async def test_closing_reports_the_reconnect_count() -> None:
    voice = session(MockSTTProvider())
    await collect(voice, frames())

    closing = voice.close()

    assert closing.type is VoiceEventType.SESSION_CLOSED
    assert closing.payload["reconnects"] == 0
    assert voice.state is VoiceState.IDLE


class _ReconnectingProvider:
    """Fails once mid-stream, then succeeds, recording prior text each time."""

    provider_id = "reconnecting"

    def __init__(self) -> None:
        self.sessions = 0
        self.prior_texts: list[str | None] = []

    def capabilities(self):
        return MockSTTProvider().capabilities()

    async def transcribe(self, audio, *, audio_format, language=None, prior_text=None):
        self.sessions += 1
        self.prior_texts.append(prior_text)
        if self.sessions == 1:
            async for _ in audio:
                yield Transcript("first part", TranscriptKind.FINAL, language="hu")
                raise VoiceUnavailableError.of(
                    VoiceUnavailableReason.CONNECTION_LOST, "dropped", retryable=True
                )
        else:
            async for _ in audio:
                pass
            yield Transcript("second part", TranscriptKind.FINAL, language="hu")

    async def health(self) -> bool:
        return True
