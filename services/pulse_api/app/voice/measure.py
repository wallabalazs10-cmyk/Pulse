"""Measuring a spoken turn.

Pulse cannot say whether the voice path is fast, or what a spoken turn costs,
until it is measured. This module turns one answered utterance into a handful of
structured log events -- numbers only, never words -- that a report can read
back (``python -m app.telemetry.voice_report``).

**Why log lines and not just the in-process registry.** The registry
(:mod:`app.telemetry.metrics`) lives in memory and is gone at the next restart,
and nothing reads it out. Log lines survive in the platform's logs. Both are
written, so a metrics backend can be added later without touching call sites.

**What a turn is timed against.** The clock starts when the final transcript
reaches the Brain -- the moment the server has something to answer. It cannot
include the time the speech provider waits to decide the person has stopped
talking: the app keeps streaming silence until the final transcript arrives, so
the server never sees the end of speech on its own. A person's experienced delay
is that wait *plus* the numbers here, and the report says so.

**Events** (all fields are already on the log allow-list; none carries content):

``voice.first_text``  ``duration_ms`` from the transcript to the first word of
the reply. ``voice.reply_text``  to the end of the written reply, which is when
speech synthesis begins (text first, audio second). ``voice.first_audio``  to
the first sound. ``voice.turn``  to the end of the turn, with ``outcome``.
``voice.units``  what the turn consumed: ``duration_ms`` of audio the
transcriber was given and ``count`` characters sent to speech synthesis -- the
units providers bill in. Prices are not here; they change, and the report takes
them from a file.

Nothing in this module may raise: measuring a turn must never end one.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Final

from app.brain.events import BrainEvent, EventType
from app.telemetry.logging import log_event
from app.telemetry.metrics import metrics
from app.voice.contracts import AudioChunk, AudioEncoding, AudioFormat

logger = logging.getLogger("pulse-api")

FIRST_TEXT: Final = "voice.first_text"
REPLY_TEXT: Final = "voice.reply_text"
FIRST_AUDIO: Final = "voice.first_audio"
TURN: Final = "voice.turn"
UNITS: Final = "voice.units"

_BYTES_PER_SAMPLE: Final[dict[AudioEncoding, int]] = {
    AudioEncoding.PCM_S16LE: 2,
    AudioEncoding.MULAW: 1,
}


class Outcome(StrEnum):
    """How a turn ended. A fixed set: it becomes a log field and a label."""

    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    """The person cut the answer short. A normal ending, not a failure."""

    ERROR = "error"
    CANCELLED = "cancelled"
    """The connection went away mid-answer."""


def audio_ms(byte_count: int, audio_format: AudioFormat) -> float:
    """How long ``byte_count`` bytes of audio last in ``audio_format``."""
    width = _BYTES_PER_SAMPLE.get(audio_format.encoding, 2)
    samples = byte_count / (width * audio_format.channels)
    return round(samples / audio_format.sample_rate_hz * 1000, 1)


class TurnMeasure:
    """Times one answered utterance and reports it once, however it ends."""

    __slots__ = (
        "_clock",
        "_done",
        "_errored",
        "_first_audio",
        "_first_text",
        "_reply_text",
        "_spoken_chars",
        "_started",
        "_stt_audio_ms",
    )

    def __init__(
        self,
        stt_audio_ms: float = 0.0,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._started = clock()
        self._stt_audio_ms = stt_audio_ms
        self._first_text: float | None = None
        self._reply_text: float | None = None
        self._first_audio: float | None = None
        self._spoken_chars = 0
        self._errored = False
        self._done = False

    def note(self, item: object) -> None:
        """Look at one item of the answer as it passes."""
        try:
            elapsed = (self._clock() - self._started) * 1000
            if isinstance(item, AudioChunk):
                if self._first_audio is None:
                    self._first_audio = elapsed
            elif isinstance(item, BrainEvent):
                if item.type is EventType.TEXT_DELTA:
                    if self._first_text is None:
                        self._first_text = elapsed
                    self._spoken_chars += len(str(item.payload.get("text", "")))
                elif item.type is EventType.RESPONSE_COMPLETED:
                    if self._reply_text is None:
                        self._reply_text = elapsed
                elif item.type is EventType.ERROR:
                    self._errored = True
        except Exception:  # pragma: no cover - measuring must not end a turn
            logger.debug("Could not note a voice turn item.", exc_info=True)

    def finish(self, outcome: Outcome) -> None:
        """Report the turn. Only the first call does anything."""
        if self._done:
            return
        self._done = True
        try:
            total = (self._clock() - self._started) * 1000
            if outcome is Outcome.COMPLETED and self._errored:
                outcome = Outcome.ERROR

            self._emit(FIRST_TEXT, self._first_text, "voice_first_text_ms")
            self._emit(REPLY_TEXT, self._reply_text, "voice_reply_text_ms")
            self._emit(FIRST_AUDIO, self._first_audio, "voice_first_audio_ms")
            log_event(logger, TURN, duration_ms=round(total, 1), outcome=outcome.value)
            metrics.observe("voice_turn_ms", total, outcome=outcome.value)
            metrics.increment("voice_turns", outcome=outcome.value)
            log_event(
                logger,
                UNITS,
                duration_ms=round(self._stt_audio_ms, 1),
                count=self._spoken_chars,
            )
        except Exception:  # pragma: no cover - measuring must not end a turn
            logger.debug("Could not report a voice turn.", exc_info=True)

    @staticmethod
    def _emit(event: str, milliseconds: float | None, metric: str) -> None:
        if milliseconds is None:
            return
        log_event(logger, event, duration_ms=round(milliseconds, 1))
        metrics.observe(metric, milliseconds)


__all__ = [
    "FIRST_AUDIO",
    "FIRST_TEXT",
    "REPLY_TEXT",
    "TURN",
    "UNITS",
    "Outcome",
    "TurnMeasure",
    "audio_ms",
]
