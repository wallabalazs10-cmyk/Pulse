"""ElevenLabs Flash v2.5 speech synthesis.

The second and last module that knows this provider exists.

Protocol, from the official reference
(``/docs/api-reference/text-to-speech/v-1-text-to-speech-voice-id-stream-input``):

* endpoint ``wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input``
* the first message carries ``voice_settings`` and the credential
* text goes up as ``{"text": "chunk "}``; a lone space keeps the socket alive
* an **empty** ``{"text": ""}`` closes the stream and flushes remaining audio
* audio comes back as ``{"audio": "<base64>", "isFinal": bool}``

``eleven_flash_v2_5`` is canonical because Multilingual v2 covers 29 languages
and **does not include Hungarian**. Which model serves a language is answered by
``app.voice.languages.tts_model_for`` rather than assumed here — and a language
the registry says cannot be spoken is refused before a socket is opened, so the
failure is an explanation rather than silence.

**Interruption.** Voice Specification §3: if the user speaks, Pulse stops
speaking immediately. :meth:`synthesize` is a plain async generator, so the
caller closing it cancels mid-stream and the socket is torn down in ``finally``.
Nothing needs to drain first — audio already sent is audio already played, and
the point of an interruption is that the rest never arrives.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Final

import websockets
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, InvalidStatus

from app.common.config import Settings
from app.voice.contracts import TTSCapabilities, VoiceUnavailableReason
from app.voice.errors import VoiceUnavailableError
from app.voice.languages import TTS_MODEL, can_speak, supported_codes, tts_model_for

logger = logging.getLogger("pulse-api")

TTS_ENDPOINT_TEMPLATE: Final = "wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input"

#: PCM at 16 kHz: the same shape the recogniser consumes, so a client needs one
#: audio path rather than two.
DEFAULT_OUTPUT_FORMAT: Final = "pcm_16000"

#: What 16 kHz, 16-bit, mono audio weighs: converts bytes to a duration for the log.
BYTES_PER_SECOND: Final = 16_000 * 2

#: A lone space keeps the socket open. An empty string closes it -- that
#: asymmetry is easy to trip over, so both are named.
KEEPALIVE_TEXT: Final = " "
CLOSE_TEXT: Final = ""


@dataclass(slots=True)
class _SynthesisStats:
    """What one synthesis delivered and how it ended. Numbers only, never audio or text.

    Exists so "the voice cut off" can be told apart: the provider sending short
    audio, or the provider's audio being complete and lost later on.
    """

    chunks: int = 0
    audio_bytes: int = 0
    ended: str = "abandoned"
    """``final`` (the provider said it was done), ``closed_ok`` / ``closed`` (it
    closed the socket without saying so, normally or not), ``timeout``,
    ``error_frame``, ``bad_audio`` or ``abandoned`` (the caller stopped reading)."""
    close_code: int | None = None


class ElevenLabsTTSProvider:
    """Flash v2.5 behind the Pulse ``TTSProvider`` interface."""

    provider_id = "elevenlabs"

    __slots__ = (
        "_api_key",
        "_connect",
        "_connect_timeout",
        "_idle_timeout",
        "_model_id",
        "_voice_id",
    )

    def __init__(self, settings: Settings, *, connect: Any | None = None) -> None:
        key = settings.voice_tts_api_key
        self._api_key = key.get_secret_value() if key is not None else ""
        self._model_id = settings.voice_tts_model.strip() or TTS_MODEL
        self._voice_id = settings.voice_tts_voice_id.strip()
        self._connect_timeout = float(settings.voice_connect_timeout_seconds)
        self._idle_timeout = float(settings.voice_idle_timeout_seconds)
        self._connect = connect

    # ------------------------------------------------------------------
    @property
    def is_configured(self) -> bool:
        return bool(self._api_key and self._voice_id)

    def capabilities(self) -> TTSCapabilities:
        return TTSCapabilities(
            provider_id=self.provider_id,
            model_id=self._model_id,
            languages=frozenset(supported_codes()),
            supports_streaming=True,
        )

    async def health(self) -> bool:
        if not self.is_configured:
            return False
        try:
            socket = await self._open()
        except VoiceUnavailableError:
            return False
        with contextlib.suppress(Exception):
            await socket.close()
        return True

    # ------------------------------------------------------------------
    async def synthesize(self, text: str, language: str) -> AsyncIterator[bytes]:
        """Stream synthesised audio for ``text``.

        The language is checked against the registry *before* a socket is
        opened. A language Pulse cannot speak produces an explicit
        ``LANGUAGE_UNSUPPORTED`` failure, which the caller turns into a text
        reply — never silence at the end of a working turn.
        """
        self._require_configuration()

        if not can_speak(language):
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.LANGUAGE_UNSUPPORTED,
                f"No synthesis model covers language {language!r}.",
                retryable=False,
                user_message="I can understand that language but I can't speak it yet.",
            )

        spoken = text.strip()
        if not spoken:
            # Nothing to say is not an error, and not a reason to open a socket.
            return

        socket = await self._open(model_id=tts_model_for(language) or self._model_id)
        stats = _SynthesisStats()
        try:
            await socket.send(
                json.dumps(
                    {
                        "text": KEEPALIVE_TEXT,
                        "voice_settings": {"stability": 0.5, "similarity_boost": 0.8},
                        "xi_api_key": self._api_key,
                    }
                )
            )
            await socket.send(json.dumps({"text": spoken + " "}))
            # Empty text flushes and closes the generation.
            await socket.send(json.dumps({"text": CLOSE_TEXT}))

            async for audio in self._receive(socket, stats):
                yield audio
        finally:
            _log_synthesis(language, len(spoken), stats)
            # Reached on interruption too: closing the generator runs this, and
            # the socket goes with it rather than continuing to bill for audio
            # nobody will hear.
            with contextlib.suppress(Exception):
                await socket.close()

    async def _receive(
        self, socket: Any, stats: _SynthesisStats | None = None
    ) -> AsyncIterator[bytes]:
        stats = stats or _SynthesisStats()
        while True:
            try:
                raw = await asyncio.wait_for(socket.recv(), timeout=self._idle_timeout)
            except TimeoutError as exc:
                stats.ended = "timeout"
                raise VoiceUnavailableError.of(
                    VoiceUnavailableReason.TIMEOUT,
                    "Synthesiser went silent.",
                    retryable=True,
                ) from exc
            except ConnectionClosed as exc:
                # The provider closes once the final chunk is delivered. It is
                # also what an abnormal drop looks like from here, so how it
                # closed is recorded: a close without ``isFinal`` is the one
                # way a reply can end short without anything being reported.
                stats.ended = "closed_ok" if isinstance(exc, ConnectionClosedOK) else "closed"
                stats.close_code = getattr(getattr(exc, "rcvd", None), "code", None)
                return

            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(message, dict):
                continue

            if message.get("error"):
                stats.ended = "error_frame"
                raise VoiceUnavailableError.of(
                    VoiceUnavailableReason.PROVIDER_ERROR,
                    "Synthesiser signalled an error mid-stream.",
                    retryable=True,
                )

            audio = message.get("audio")
            if isinstance(audio, str) and audio:
                try:
                    decoded = base64.b64decode(audio)
                except (ValueError, TypeError):
                    stats.ended = "bad_audio"
                    raise VoiceUnavailableError.of(
                        VoiceUnavailableReason.PROVIDER_ERROR,
                        "Synthesiser returned undecodable audio.",
                        retryable=True,
                    ) from None
                stats.chunks += 1
                stats.audio_bytes += len(decoded)
                yield decoded

            if message.get("isFinal") or message.get("is_final"):
                stats.ended = "final"
                return

    # ------------------------------------------------------------------
    async def _open(self, *, model_id: str | None = None) -> Any:
        self._require_configuration()

        query = {
            "model_id": model_id or self._model_id,
            "output_format": DEFAULT_OUTPUT_FORMAT,
        }
        url = (
            TTS_ENDPOINT_TEMPLATE.format(voice_id=self._voice_id)
            + "?"
            + "&".join(f"{k}={v}" for k, v in query.items())
        )
        headers = {"xi-api-key": self._api_key}

        connect = self._connect or websockets.connect
        try:
            return await asyncio.wait_for(
                connect(url, additional_headers=headers),
                timeout=self._connect_timeout,
            )
        except TimeoutError as exc:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.TIMEOUT,
                "Synthesiser did not accept a connection in time.",
                retryable=True,
            ) from exc
        except InvalidStatus as exc:
            raise _status_error(getattr(exc.response, "status_code", 0)) from exc
        except OSError as exc:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.CONNECTION_LOST,
                f"Could not reach the synthesiser: {type(exc).__name__}",
                retryable=True,
            ) from exc

    def _require_configuration(self) -> None:
        if not self._api_key:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.NOT_CONFIGURED,
                "VOICE_TTS_API_KEY is not set.",
                retryable=False,
            )
        if not self._voice_id:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.NOT_CONFIGURED,
                "VOICE_TTS_VOICE_ID is not set.",
                retryable=False,
            )


def _log_synthesis(language: str, chars: int, stats: _SynthesisStats) -> None:
    """One line per synthesis: how much audio came back for how much text."""
    level = logging.INFO if stats.ended in ("final", "abandoned") else logging.WARNING
    logger.log(
        level,
        "elevenlabs.tts: done language=%s chars=%d audio_ms=%d chunks=%d ended=%s close_code=%s",
        language,
        chars,
        stats.audio_bytes * 1000 // BYTES_PER_SECOND,
        stats.chunks,
        stats.ended,
        stats.close_code,
    )


def _status_error(status_code: int) -> VoiceUnavailableError:
    if status_code in (401, 403):
        return VoiceUnavailableError.of(
            VoiceUnavailableReason.NOT_CONFIGURED,
            f"Synthesiser rejected the credential (HTTP {status_code}).",
            retryable=False,
        )
    if status_code == 429:
        return VoiceUnavailableError.of(
            VoiceUnavailableReason.RATE_LIMITED,
            "Synthesiser rate limit reached.",
            retryable=True,
        )
    return VoiceUnavailableError.of(
        VoiceUnavailableReason.PROVIDER_ERROR,
        f"Synthesiser returned HTTP {status_code}.",
        retryable=status_code >= 500,
    )


__all__ = ["DEFAULT_OUTPUT_FORMAT", "TTS_ENDPOINT_TEMPLATE", "ElevenLabsTTSProvider"]
