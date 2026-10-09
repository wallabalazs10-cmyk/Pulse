"""Speech synthesis interface.

Declared in TASK 09 alongside the recognition interface so the abstraction is
complete and testable. **No synthesiser is wired here** -- provider integration
is TASK 10.

The canonical model is ``eleven_flash_v2_5``, chosen because Multilingual v2
does not support Hungarian. Which model a language uses is answered by
``app.voice.languages.tts_model_for``, not hard-coded at a call site.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from app.voice.contracts import TTSCapabilities, VoiceUnavailableReason
from app.voice.errors import VoiceUnavailableError


@runtime_checkable
class TTSProvider(Protocol):
    """Turns text into streamed audio."""

    @property
    def provider_id(self) -> str: ...

    def capabilities(self) -> TTSCapabilities: ...

    def synthesize(self, text: str, language: str) -> AsyncIterator[bytes]: ...

    async def health(self) -> bool: ...


class NullTTSProvider:
    """Stands in until TASK 10.

    Raises rather than yielding an empty audio stream. Empty audio is
    indistinguishable from a synthesiser that produced silence, and a client
    would render it as a completed, wordless reply.
    """

    provider_id = "none"

    def capabilities(self) -> TTSCapabilities:
        return TTSCapabilities(provider_id="none", model_id="none")

    async def synthesize(self, text: str, language: str) -> AsyncIterator[bytes]:
        raise VoiceUnavailableError.of(
            VoiceUnavailableReason.NOT_IMPLEMENTED,
            "Speech synthesis arrives in TASK 10.",
            retryable=False,
        )
        yield b""  # type: ignore[unreachable]  # pragma: no cover - makes this an async generator

    async def health(self) -> bool:
        return False


__all__ = ["NullTTSProvider", "TTSProvider"]
