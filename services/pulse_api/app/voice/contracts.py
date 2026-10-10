"""Provider-neutral voice contracts.

Every type the rest of Pulse sees. No provider appears in these signatures, so
a provider switch is a change of adapter, not a change of domain model.

**Why transcript events are defined here and not in the Brain contract.** The
seven Brain events (Master §21) describe Pulse *answering*. Transcripts belong
to the user *speaking* — a different direction, and one that only exists on the
voice channel. Adding them to the Brain set would force the text transport to
carry event types it can never emit. The voice WebSocket therefore carries both
sets, and the Brain contract stays exactly as specified.

**The unavailability rule, inherited from TASK 07.** An unreachable transcriber
must never be representable as a successful empty transcript. Silence is a real
observation: it means the user said nothing. An outage means we do not know
what they said. Conflating them would make Pulse answer a question it never
heard.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final


class VoiceState(StrEnum):
    """Blueprint §13.2. The states a voice session moves through."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    PROCESSING = "PROCESSING"
    SPEAKING = "SPEAKING"
    INTERRUPTED = "INTERRUPTED"
    ERROR = "ERROR"


class AudioEncoding(StrEnum):
    """Encodings the transport accepts.

    PCM is the baseline because it needs no decoding step before reaching a
    provider. μ-law is included for telephony-grade capture.
    """

    PCM_S16LE = "PCM_S16LE"
    MULAW = "MULAW"


@dataclass(frozen=True, slots=True)
class AudioFormat:
    """How inbound audio is encoded."""

    encoding: AudioEncoding = AudioEncoding.PCM_S16LE
    sample_rate_hz: int = 16_000
    channels: int = 1

    def __post_init__(self) -> None:
        if self.sample_rate_hz not in SUPPORTED_SAMPLE_RATES:
            raise ValueError(f"Unsupported sample rate: {self.sample_rate_hz}")
        if self.channels != 1:
            # Speech recognition is mono. Accepting stereo would mean silently
            # discarding a channel, which is the kind of quiet data loss that
            # surfaces later as unexplained accuracy problems.
            raise ValueError("Only mono audio is supported.")


SUPPORTED_SAMPLE_RATES: Final[frozenset[int]] = frozenset(
    {8_000, 16_000, 22_050, 24_000, 44_100, 48_000}
)

#: Upper bound on a single inbound frame. A client sending megabyte frames is
#: either misconfigured or hostile; either way the session should refuse rather
#: than buffer.
MAX_AUDIO_FRAME_BYTES: Final = 64 * 1024

#: How long a session may receive no audio before it is closed. Protects
#: against connections held open indefinitely, and matches the product's
#: "no continuous recording" stance: a silent session is not a listening one.
SESSION_IDLE_TIMEOUT_SECONDS: Final = 120.0


@dataclass(frozen=True, slots=True)
class AudioChunk:
    """One frame of inbound audio.

    Held only long enough to forward to the transcriber. Nothing in Pulse
    writes it anywhere — see ``docs/voice.md`` §6.
    """

    data: bytes
    sequence: int = 0

    def __post_init__(self) -> None:
        if len(self.data) > MAX_AUDIO_FRAME_BYTES:
            raise ValueError("Audio frame exceeds the maximum size.")

    def __repr__(self) -> str:
        # Never render audio bytes: they are the user's voice, and a repr ends
        # up in logs and tracebacks.
        return f"AudioChunk(bytes={len(self.data)}, sequence={self.sequence})"


class TranscriptKind(StrEnum):
    """Partial transcripts are revisable; final ones are not.

    The distinction is load-bearing. A partial may be shown to the user as
    live feedback, but must never be sent to the Brain — acting on a guess that
    is about to be revised is how an assistant answers the wrong question.
    """

    PARTIAL = "PARTIAL"
    FINAL = "FINAL"


@dataclass(frozen=True, slots=True)
class Transcript:
    """Recognised speech."""

    text: str
    kind: TranscriptKind
    language: str | None = None
    confidence: float | None = None
    sequence: int = 0

    @property
    def is_final(self) -> bool:
        return self.kind is TranscriptKind.FINAL

    @property
    def is_actionable(self) -> bool:
        """Whether this may be handed to the Brain."""
        return self.is_final and bool(self.text.strip())


class VoiceUnavailableReason(StrEnum):
    """Why speech handling could not proceed."""

    NOT_CONFIGURED = "NOT_CONFIGURED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    """Pulse-level MICROPHONE permission is missing."""

    LANGUAGE_UNSUPPORTED = "LANGUAGE_UNSUPPORTED"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    CONNECTION_LOST = "CONNECTION_LOST"
    INVALID_AUDIO = "INVALID_AUDIO"


@dataclass(frozen=True, slots=True)
class VoiceUnavailability:
    """Structured explanation. ``user_message`` is always safe to show."""

    reason: VoiceUnavailableReason
    detail: str
    retryable: bool
    user_message: str = "I couldn't hear you just now."

    def __repr__(self) -> str:
        return f"VoiceUnavailability(reason={self.reason.value}, retryable={self.retryable})"


class VoiceEventType(StrEnum):
    """Events the voice channel emits upward.

    Separate from the Brain's seven response events: these describe input, and
    ``session_state`` is what lets the client show an honest listening
    indicator (Blueprint §13.3).
    """

    SESSION_STARTED = "session_started"
    SESSION_STATE = "session_state"
    SPEECH_STARTED = "speech_started"
    SPEECH_STOPPED = "speech_stopped"
    TRANSCRIPT_PARTIAL = "transcript_partial"
    TRANSCRIPT_FINAL = "transcript_final"
    LANGUAGE_DETECTED = "language_detected"
    SESSION_CLOSED = "session_closed"
    VOICE_ERROR = "voice_error"
    MODE_CHANGED = "mode_changed"
    """The session switched between answering and interpreting (M13)."""

    INTERPRETATION = "interpretation"
    """One utterance and its translation, with the direction it went in."""

    INTERPRETATION_SAVED = "interpretation_saved"
    """The person asked for the conversation to be kept, and it was (M13.2)."""


@dataclass(frozen=True, slots=True)
class VoiceEvent:
    """One voice-channel event."""

    type: VoiceEventType
    session_id: str
    payload: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class STTCapabilities:
    """What a transcriber supports, for constraint checking."""

    provider_id: str
    model_id: str
    languages: frozenset[str] = frozenset()
    supports_auto_language_detection: bool = False
    supports_mid_stream_language_switch: bool = False
    supports_partial_transcripts: bool = False
    supports_text_conditioning: bool = False
    """Whether transcription can resume with prior context after a reconnect."""

    encodings: frozenset[AudioEncoding] = frozenset({AudioEncoding.PCM_S16LE})
    sample_rates: frozenset[int] = frozenset({16_000})


@dataclass(frozen=True, slots=True)
class TTSCapabilities:
    """What a synthesiser supports.

    Declared in TASK 09 alongside the interface; no synthesiser is wired until
    TASK 10.
    """

    provider_id: str
    model_id: str
    languages: frozenset[str] = frozenset()
    supports_streaming: bool = False


__all__ = [
    "MAX_AUDIO_FRAME_BYTES",
    "SESSION_IDLE_TIMEOUT_SECONDS",
    "SUPPORTED_SAMPLE_RATES",
    "AudioChunk",
    "AudioEncoding",
    "AudioFormat",
    "STTCapabilities",
    "TTSCapabilities",
    "Transcript",
    "TranscriptKind",
    "VoiceEvent",
    "VoiceEventType",
    "VoiceState",
    "VoiceUnavailability",
    "VoiceUnavailableReason",
]
