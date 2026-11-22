"""Speech recognition interface and the mock used until TASK 10.

The interface is shaped around what realtime transcription actually does, not
around a request/response call:

* audio arrives continuously and transcripts come back out of step with it;
* the same utterance produces several *partial* transcripts before one *final*;
* the provider, not the client, decides where an utterance ends;
* a dropped connection can be resumed with prior text as context.

``MockSTTProvider`` is not a throwaway. TASK 09's acceptance is that the
provider can be mocked, and every behaviour the real adapter must exhibit —
partial-then-final, language detection, mid-stream language change, reconnect,
failure — is scriptable here. That means the session lifecycle is fully tested
before a credential exists.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from app.voice.contracts import (
    AudioChunk,
    AudioEncoding,
    AudioFormat,
    STTCapabilities,
    Transcript,
    TranscriptKind,
    VoiceUnavailableReason,
)
from app.voice.errors import VoiceUnavailableError
from app.voice.languages import STT_MODEL, supported_codes


@runtime_checkable
class STTProvider(Protocol):
    """Streaming speech recognition."""

    @property
    def provider_id(self) -> str: ...

    def capabilities(self) -> STTCapabilities: ...

    def transcribe(
        self,
        audio: AsyncIterator[AudioChunk],
        *,
        audio_format: AudioFormat,
        language: str | None = None,
        prior_text: str | None = None,
        language_hints: Sequence[str] = (),
    ) -> AsyncIterator[Transcript]:
        """Consume audio and yield transcripts.

        ``language`` is a hint, not a constraint: the canonical provider
        detects language automatically and can follow a switch mid-conversation.
        Passing ``None`` means "detect it".

        ``language_hints`` names the languages expected in this conversation,
        the likeliest first: detection stays on, but it chooses among these
        rather than among every language. A short sentence is otherwise easily
        taken for an unrelated language. Empty means no expectation.

        ``prior_text`` carries context across a reconnect so a resumed session
        does not restart mid-sentence.
        """
        ...

    async def health(self) -> bool: ...


class MockSTTProvider:
    """Scriptable transcriber.

    Yields a fixed script of transcripts regardless of the audio it receives,
    while still consuming that audio — so tests exercise the real backpressure
    and cancellation paths rather than a shortcut around them.
    """

    provider_id = "mock"

    __slots__ = (
        "_delay",
        "_fail_after",
        "_fail_with",
        "chunks_received",
        "last_language_hint",
        "last_language_hints",
        "last_prior_text",
        "script",
        "sessions",
    )

    def __init__(
        self,
        script: Sequence[Transcript] | None = None,
        *,
        fail_with: VoiceUnavailableError | None = None,
        fail_after: int | None = None,
        delay: float = 0.0,
    ) -> None:
        self.script = tuple(script or _default_script())
        self._fail_with = fail_with
        self._fail_after = fail_after
        self._delay = delay
        self.chunks_received = 0
        self.sessions = 0
        self.last_language_hint: str | None = None
        self.last_language_hints: tuple[str, ...] = ()
        self.last_prior_text: str | None = None

    def capabilities(self) -> STTCapabilities:
        """Mirrors the canonical provider's documented abilities."""
        return STTCapabilities(
            provider_id=self.provider_id,
            model_id=STT_MODEL,
            languages=frozenset(supported_codes()),
            supports_auto_language_detection=True,
            supports_mid_stream_language_switch=True,
            supports_partial_transcripts=True,
            supports_text_conditioning=True,
            encodings=frozenset({AudioEncoding.PCM_S16LE, AudioEncoding.MULAW}),
            sample_rates=frozenset({8_000, 16_000, 24_000, 48_000}),
        )

    async def transcribe(
        self,
        audio: AsyncIterator[AudioChunk],
        *,
        audio_format: AudioFormat,
        language: str | None = None,
        prior_text: str | None = None,
        language_hints: Sequence[str] = (),
    ) -> AsyncIterator[Transcript]:
        self.sessions += 1
        self.last_language_hint = language
        self.last_language_hints = tuple(language_hints)
        self.last_prior_text = prior_text

        if self._fail_with is not None and self._fail_after is None:
            raise self._fail_with

        emitted = 0
        async for chunk in audio:
            self.chunks_received += 1
            del chunk  # consumed and discarded; never stored

            if self._fail_after is not None and self.chunks_received > self._fail_after:
                raise self._fail_with or VoiceUnavailableError.of(
                    VoiceUnavailableReason.CONNECTION_LOST,
                    "Mock connection dropped.",
                    retryable=True,
                )

            # One chunk carries one complete utterance: everything up to and
            # including the next FINAL.
            #
            # A real transcriber commits on voice-activity detection
            # (`COMMIT_STRATEGY = "vad"`), so it emits partials and then a final
            # *while the audio stream stays open*. Emitting exactly one
            # transcript per chunk modelled a different protocol, one where
            # finality arrives only when the stream ends -- and the route ends
            # the stream only on disconnect, interrupt or close. A caller that
            # sent a single utterance therefore received the partial and waited
            # for a final that could not arrive until it hung up.
            while emitted < len(self.script):
                if self._delay:
                    await asyncio.sleep(self._delay)
                transcript = self.script[emitted]
                emitted += 1
                yield transcript
                if transcript.kind is TranscriptKind.FINAL:
                    break

        # A script that never reaches a FINAL still drains when the audio ends,
        # so a partial-only script is not silently swallowed.
        while emitted < len(self.script):
            yield self.script[emitted]
            emitted += 1

    async def health(self) -> bool:
        return self._fail_with is None


class NullSTTProvider:
    """Stands in when no transcriber is configured.

    Raises on use. It never yields an empty transcript, because an empty
    transcript means "the user said nothing" — a claim this cannot make.
    """

    provider_id = "none"

    def capabilities(self) -> STTCapabilities:
        return STTCapabilities(provider_id="none", model_id="none")

    async def transcribe(
        self,
        audio: AsyncIterator[AudioChunk],
        *,
        audio_format: AudioFormat,
        language: str | None = None,
        prior_text: str | None = None,
        language_hints: Sequence[str] = (),
    ) -> AsyncIterator[Transcript]:
        raise VoiceUnavailableError.of(
            VoiceUnavailableReason.NOT_CONFIGURED,
            "No speech-to-text provider is configured.",
            retryable=False,
        )
        yield Transcript(text="", kind=TranscriptKind.FINAL)  # type: ignore[unreachable]  # pragma: no cover

    async def health(self) -> bool:
        return False


def _default_script() -> tuple[Transcript, ...]:
    """A partial-then-final utterance in Hungarian.

    Hungarian by default on purpose: it is a canonical MVP language, it is the
    one the TTS model choice turned on, and a default script in English would
    let a non-ASCII regression pass unnoticed.
    """
    return (
        Transcript(
            text="Szia",
            kind=TranscriptKind.PARTIAL,
            language="hu",
            confidence=0.6,
            sequence=0,
        ),
        Transcript(
            text="Szia, mit",
            kind=TranscriptKind.PARTIAL,
            language="hu",
            confidence=0.7,
            sequence=1,
        ),
        Transcript(
            text="Szia, mit akartam venni?",
            kind=TranscriptKind.FINAL,
            language="hu",
            confidence=0.95,
            sequence=2,
        ),
    )


__all__ = ["MockSTTProvider", "NullSTTProvider", "STTProvider"]
