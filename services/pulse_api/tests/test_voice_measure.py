"""Measuring a spoken turn (phase 1: voice measurement).

What these tests are responsible for:

* the numbers are right -- latencies come from the clock, units from the audio
  and the reply, and a turn that ends badly is still reported once;
* only allow-listed, content-free fields ever reach a log line, so a transcript
  or a reply can never leak through a measurement;
* measuring never changes what a session does.

No network, no provider, no model: the responder is a script and the clock is a
list.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from app.brain.events import ErrorCode, error, response_completed, text_delta
from app.telemetry.metrics import metrics
from app.telemetry.redaction import SAFE_FIELDS
from app.voice import measure
from app.voice.contracts import (
    AudioChunk,
    AudioEncoding,
    AudioFormat,
    Transcript,
    TranscriptKind,
    VoiceState,
)
from app.voice.measure import Outcome, TurnMeasure, audio_ms
from app.voice.session import VoiceSession, VoiceSessionConfig
from app.voice.stt import MockSTTProvider

USER = uuid4()
SPOKEN_TEXT = "the-transcript-and-the-reply-must-stay-out-of-the-log"


class _Records(logging.Handler):
    """Collects records straight off the service logger (see test_documents_scan)."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def events(self) -> list[logging.LogRecord]:
        return [r for r in self.records if str(getattr(r, "event", "")).startswith("voice.")]

    def named(self, event: str) -> list[logging.LogRecord]:
        return [r for r in self.events() if r.event == event]  # type: ignore[attr-defined]


@pytest.fixture
def records() -> Any:
    handler = _Records()
    target = logging.getLogger("pulse-api")
    previous = target.level
    target.addHandler(handler)
    target.setLevel(logging.DEBUG)
    metrics.reset()
    try:
        yield handler
    finally:
        target.removeHandler(handler)
        target.setLevel(previous)


class Clock:
    """A clock that moves only when told to."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, milliseconds: float) -> None:
        self.now += milliseconds / 1000


# ---------------------------------------------------------------------------
# audio_ms
# ---------------------------------------------------------------------------
def test_audio_duration_follows_the_encoding() -> None:
    """One second of 16 kHz 16-bit mono is 32,000 bytes; of 8 kHz mu-law, 8,000."""
    assert audio_ms(32_000, AudioFormat()) == 1000.0
    assert audio_ms(8_000, AudioFormat(AudioEncoding.MULAW, 8_000)) == 1000.0
    assert audio_ms(0, AudioFormat()) == 0.0


# ---------------------------------------------------------------------------
# TurnMeasure
# ---------------------------------------------------------------------------
def test_a_completed_turn_reports_each_latency_from_the_same_start(records: Any) -> None:
    clock = Clock()
    turn = TurnMeasure(2500.0, clock=clock)

    clock.advance(400)
    turn.note(text_delta("t", "Hello"))
    clock.advance(600)
    turn.note(text_delta("t", " there"))
    turn.note(response_completed("t", state="COMPLETE"))
    clock.advance(300)
    turn.note(AudioChunk(data=b"\x00\x00"))
    clock.advance(700)
    turn.finish(Outcome.COMPLETED)

    assert records.named(measure.FIRST_TEXT)[0].duration_ms == 400.0
    assert records.named(measure.REPLY_TEXT)[0].duration_ms == 1000.0
    assert records.named(measure.FIRST_AUDIO)[0].duration_ms == 1300.0
    total = records.named(measure.TURN)[0]
    assert total.duration_ms == 2000.0
    assert total.outcome == "completed"


def test_units_are_what_the_providers_bill_in(records: Any) -> None:
    """Seconds of speech listened to, characters spoken. Not words, not prices."""
    turn = TurnMeasure(2500.0, clock=Clock())
    turn.note(text_delta("t", "Hello"))
    turn.note(text_delta("t", " there"))

    turn.finish(Outcome.COMPLETED)

    units = records.named(measure.UNITS)[0]
    assert units.duration_ms == 2500.0
    assert units.count == len("Hello there")


def test_a_turn_with_no_audio_reports_no_audio_latency(records: Any) -> None:
    """A mute provider must not be reported as an instant one."""
    turn = TurnMeasure(clock=Clock())
    turn.note(text_delta("t", "Hi"))

    turn.finish(Outcome.COMPLETED)

    assert records.named(measure.FIRST_AUDIO) == []
    assert records.named(measure.FIRST_TEXT) != []


def test_only_the_first_of_each_moment_counts(records: Any) -> None:
    clock = Clock()
    turn = TurnMeasure(clock=clock)
    clock.advance(100)
    turn.note(AudioChunk(data=b"\x00\x00"))
    clock.advance(900)
    turn.note(AudioChunk(data=b"\x00\x00"))

    turn.finish(Outcome.COMPLETED)

    assert records.named(measure.FIRST_AUDIO)[0].duration_ms == 100.0


def test_an_error_event_turns_a_completed_turn_into_an_error(records: Any) -> None:
    turn = TurnMeasure(clock=Clock())
    turn.note(error("t", ErrorCode.INTERNAL_ERROR, "Something went wrong on my side."))

    turn.finish(Outcome.COMPLETED)

    assert records.named(measure.TURN)[0].outcome == "error"


def test_an_interruption_is_reported_as_one_not_as_a_failure(records: Any) -> None:
    turn = TurnMeasure(clock=Clock())

    turn.finish(Outcome.INTERRUPTED)

    assert records.named(measure.TURN)[0].outcome == "interrupted"


def test_a_turn_is_reported_once(records: Any) -> None:
    turn = TurnMeasure(clock=Clock())

    turn.finish(Outcome.COMPLETED)
    turn.finish(Outcome.ERROR)

    assert len(records.named(measure.TURN)) == 1
    assert records.named(measure.TURN)[0].outcome == "completed"


def test_the_in_process_registry_is_fed_too(records: Any) -> None:
    clock = Clock()
    turn = TurnMeasure(clock=clock)
    clock.advance(250)
    turn.note(text_delta("t", "Hi"))

    turn.finish(Outcome.COMPLETED)

    snapshot = str(metrics.snapshot())
    assert "voice_first_text_ms" in snapshot
    assert "voice_turns" in snapshot


def test_measuring_never_raises_on_an_item_it_does_not_know(records: Any) -> None:
    turn = TurnMeasure(clock=Clock())

    turn.note(object())
    turn.note(None)
    turn.finish(Outcome.COMPLETED)

    assert len(records.named(measure.TURN)) == 1


def test_every_field_a_measurement_logs_is_on_the_allow_list() -> None:
    """The log formatter drops anything else silently, which would turn a
    renamed field into a report with holes and no error to explain them."""
    used = {"duration_ms", "count", "outcome"}

    assert used <= SAFE_FIELDS


# ---------------------------------------------------------------------------
# Wired into the session
# ---------------------------------------------------------------------------
class ScriptedResponder:
    """Answers with a fixed stream; may call back into the session mid-way."""

    def __init__(
        self,
        *items: Any,
        voice: VoiceSession | None = None,
        interrupt_after: int | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self.items = items
        self.voice = voice
        self.interrupt_after = interrupt_after
        self.raises = raises

    async def respond(
        self, text: str, *, language: str | None = None, source_language: str | None = None
    ) -> AsyncGenerator[Any, None]:
        for index, item in enumerate(self.items):
            if self.raises is not None and index == 1:
                raise self.raises
            yield item
            if self.interrupt_after is not None and index + 1 == self.interrupt_after:
                assert self.voice is not None
                self.voice.interrupt()
                await asyncio.sleep(0)


def final(text: str = SPOKEN_TEXT) -> Transcript:
    return Transcript(text=text, kind=TranscriptKind.FINAL, language="en")


async def audio(count: int, size: int = 640) -> AsyncIterator[AudioChunk]:
    for index in range(count):
        yield AudioChunk(data=b"\x00" * size, sequence=index)


def reply() -> tuple[Any, ...]:
    return (
        text_delta("t", SPOKEN_TEXT),
        response_completed("t", state="COMPLETE"),
        AudioChunk(data=b"\x01\x02" * 8),
    )


def build(responder: ScriptedResponder, script: tuple[Transcript, ...] = ()) -> VoiceSession:
    voice = VoiceSession(
        MockSTTProvider(script or (final(),)), USER, VoiceSessionConfig(), turn=responder
    )
    responder.voice = voice
    return voice


async def run(voice: VoiceSession, chunks: int = 5) -> list[Any]:
    return [item async for item in voice.listen(audio(chunks))]


async def test_a_spoken_turn_is_measured_end_to_end(records: Any) -> None:
    voice = build(ScriptedResponder(*reply()))

    await run(voice, chunks=5)

    assert len(records.named(measure.TURN)) == 1
    assert records.named(measure.TURN)[0].outcome == "completed"
    assert len(records.named(measure.FIRST_TEXT)) == 1
    assert len(records.named(measure.FIRST_AUDIO)) == 1
    units = records.named(measure.UNITS)[0]
    # The scripted transcriber finalises on the first frame: 640 bytes is 20 ms
    # of 16 kHz 16-bit mono. Frames it has not yet pulled are not yet listened to.
    assert units.duration_ms == 20.0
    assert units.count == len(SPOKEN_TEXT)


async def test_nothing_that_was_said_reaches_a_log_line(records: Any) -> None:
    voice = build(ScriptedResponder(*reply()))

    await run(voice)

    assert records.events()
    for record in records.events():
        assert SPOKEN_TEXT not in record.getMessage()
        assert SPOKEN_TEXT not in repr(record.__dict__)


async def test_each_turn_counts_only_its_own_listening(records: Any) -> None:
    """Audio is billed per turn; the second utterance must not inherit the first's."""
    voice = build(ScriptedResponder(*reply()), script=(final("one"), final("two")))

    await run(voice, chunks=5)

    durations = [r.duration_ms for r in records.named(measure.UNITS)]
    # One frame per utterance. Were the counter not reset after each answer, the
    # second turn would report 40 ms.
    assert durations == [20.0, 20.0]


async def test_an_interrupted_answer_is_reported_as_interrupted(records: Any) -> None:
    responder = ScriptedResponder(*reply(), interrupt_after=1)
    voice = build(responder)

    await run(voice)

    assert records.named(measure.TURN)[0].outcome == "interrupted"


async def test_a_failing_responder_is_reported_and_still_raises(records: Any) -> None:
    voice = build(ScriptedResponder(*reply(), raises=RuntimeError("boom")))

    with pytest.raises(RuntimeError):
        await run(voice)

    assert records.named(measure.TURN)[0].outcome == "error"
    assert voice.state is not VoiceState.PROCESSING


async def test_a_cancelled_answer_is_reported_as_cancelled(records: Any) -> None:
    voice = build(ScriptedResponder(*reply(), raises=asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await run(voice)

    assert records.named(measure.TURN)[0].outcome == "cancelled"


async def test_measuring_does_not_change_what_the_session_says(records: Any) -> None:
    """The stream a client receives is the responder's, in order, plus states."""
    items = reply()
    voice = build(ScriptedResponder(*items))

    seen = await run(voice)

    for item in items:
        assert item in seen
