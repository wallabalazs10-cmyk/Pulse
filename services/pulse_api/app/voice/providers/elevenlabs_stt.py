"""ElevenLabs Scribe v2 Realtime speech recognition.

**One of only two modules in Pulse that knows this provider exists.** Everything
above speaks ``app.voice.contracts``; the wire format stops here.

Protocol, from the official API reference
(``/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime``):

* endpoint ``wss://api.elevenlabs.io/v1/speech-to-text/realtime``
* authentication via the ``xi-api-key`` header. A single-use ``token`` query
  parameter also exists, but that is for browsers talking to ElevenLabs
  directly — which Pulse deliberately does not do, because it would put a
  provider credential on the client.
* the server opens with ``session_started`` carrying the negotiated config
* audio goes up as ``input_audio_chunk`` with base64 payload, optionally with
  ``commit: true`` to close a segment
* transcripts come back as ``partial_transcript``, ``final_transcript`` and
  ``committed_transcript``
* ``rate_limited`` carries an ``error`` string

Two protocol details that shape the code:

**``previousText`` is first-chunk only.** The SDK documentation is explicit that
sending it on a later chunk is an error. Reconnect context therefore rides on
the first frame and never again, which is why ``_first_frame`` exists rather
than the value simply being held in a field.

**Language is a hint, not a setting.** ``language_code: null`` means detect, and
the model follows a switch mid-conversation. Pulse passes ``None`` by default
because that is what makes a Hungarian speaker quoting an English phrase work.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Final

import websockets
from websockets.exceptions import (
    ConnectionClosed,
    ConnectionClosedOK,
    InvalidStatus,
)

from app.common.config import Settings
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

STT_ENDPOINT: Final = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"

#: Inbound message types, per the API reference.
MSG_SESSION_STARTED: Final = "session_started"
MSG_PARTIAL: Final = "partial_transcript"
MSG_FINAL: Final = "final_transcript"
MSG_COMMITTED: Final = "committed_transcript"
MSG_RATE_LIMITED: Final = "rate_limited"

#: Outbound message type.
MSG_INPUT_AUDIO: Final = "input_audio_chunk"

#: Provider error messages. Documented server-to-client frames that mean the
#: session cannot continue. Each is surfaced as a typed failure with its reason
#: logged (never the credential, never audio) -- an unlogged provider error is
#: indistinguishable from a working transcriber that simply heard nothing.
#: The documentation names these both bare ("auth_error") and prefixed
#: ("scribe_auth_error"). Both forms are matched.
MSG_AUTH_ERRORS: Final = (
    "auth_error",
    "scribe_auth_error",
    "unaccepted_terms",
    "scribe_unaccepted_terms_error",
)
MSG_INPUT_ERRORS: Final = (
    "input_error",
    "scribe_input_error",
    "chunk_size_exceeded",
    "scribe_chunk_size_exceeded_error",
)
MSG_QUOTA_ERRORS: Final = (
    "quota_exceeded",
    "scribe_quota_exceeded_error",
    "scribe_throttled_error",
    "resource_exhausted",
    "queue_overflow",
    "session_time_limit_exceeded",
)
MSG_REQUEST_ERRORS: Final = (
    "invalid_request",
    "scribe_invalid_request_error",
    "unrecognised_message",
    "unrecognized_message",
)
MSG_GENERIC_ERRORS: Final = ("error", "transcriber_error", "scribe_transcriber_error")
#: Informational frames: not transcripts, not failures. Logged and skipped.
MSG_INFORMATIONAL: Final = ("commit_throttled", "insufficient_audio_activity", "warning")

logger = logging.getLogger("pulse-api")

#: ``vad`` lets the provider decide where an utterance ends. Manual commits
#: would mean Pulse guessing at silence boundaries with less signal than the
#: model has.
COMMIT_STRATEGY: Final = "vad"


class ElevenLabsSTTProvider:
    """Scribe v2 Realtime behind the Pulse ``STTProvider`` interface."""

    provider_id = "elevenlabs"

    __slots__ = ("_api_key", "_connect", "_connect_timeout", "_idle_timeout", "_model_id")

    def __init__(
        self,
        settings: Settings,
        *,
        connect: Any | None = None,
    ) -> None:
        key = settings.voice_stt_api_key
        self._api_key = key.get_secret_value() if key is not None else ""
        self._model_id = settings.voice_stt_model.strip() or STT_MODEL
        self._connect_timeout = float(settings.voice_connect_timeout_seconds)
        self._idle_timeout = float(settings.voice_idle_timeout_seconds)
        # Injected in tests. Never a provider object in production code paths.
        self._connect = connect

    # ------------------------------------------------------------------
    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    def capabilities(self) -> STTCapabilities:
        return STTCapabilities(
            provider_id=self.provider_id,
            model_id=self._model_id,
            languages=frozenset(supported_codes()),
            supports_auto_language_detection=True,
            supports_mid_stream_language_switch=True,
            supports_partial_transcripts=True,
            supports_text_conditioning=True,
            encodings=frozenset({AudioEncoding.PCM_S16LE}),
            sample_rates=frozenset({8_000, 16_000, 22_050, 24_000, 44_100, 48_000}),
        )

    async def health(self) -> bool:
        """Whether a session can be opened at all.

        Opening and closing a socket rather than pinging an unauthenticated
        endpoint: what matters is whether *this credential* can start a
        session, not whether the host resolves.
        """
        if not self.is_configured:
            return False
        try:
            socket = await self._open(None)
        except VoiceUnavailableError:
            return False
        with contextlib.suppress(Exception):
            await socket.close()
        return True

    # ------------------------------------------------------------------
    async def transcribe(
        self,
        audio: AsyncIterator[AudioChunk],
        *,
        audio_format: AudioFormat,
        language: str | None = None,
        prior_text: str | None = None,
    ) -> AsyncIterator[Transcript]:
        """Stream audio up and transcripts down.

        Audio is pumped by a background task so reading transcripts never
        blocks on the microphone and vice versa. Without that split, a silent
        speaker would stall transcript delivery and a talkative one would stall
        the reader — either way the latency budget is gone.
        """
        self._require_configuration()
        _reject_unsupported_format(audio_format)

        socket = await self._open(audio_format, language=language)
        sequence = 0
        pump: asyncio.Task[None] | None = None

        try:
            pump = asyncio.ensure_future(
                self._pump_audio(socket, audio, prior_text=prior_text)
            )

            while True:
                try:
                    raw = await asyncio.wait_for(
                        socket.recv(), timeout=self._idle_timeout
                    )
                except TimeoutError as exc:
                    logger.warning(
                        "elevenlabs.stt: no message from transcriber for %.0fs "
                        "(transcripts received so far: %d)",
                        self._idle_timeout,
                        sequence,
                    )
                    raise VoiceUnavailableError.of(
                        VoiceUnavailableReason.TIMEOUT,
                        "Transcriber went silent.",
                        retryable=True,
                    ) from exc
                except ConnectionClosedOK:
                    # The provider closed normally. That is how a session
                    # finishes, and it is true regardless of whether the audio
                    # pump has been scheduled to completion yet -- deciding it
                    # from `pump.done()` made correctness depend on task
                    # scheduling, so a fast provider was reported as a dropped
                    # connection.
                    break
                except ConnectionClosed:
                    # Abnormal closure. `ConnectionClosedOK` is handled above,
                    # so reaching here means the socket really did drop.
                    raise VoiceUnavailableError.of(
                        VoiceUnavailableReason.CONNECTION_LOST,
                        "Transcriber disconnected.",
                        retryable=True,
                    ) from None

                transcript = self._decode(raw, sequence)
                if transcript is None:
                    continue
                sequence += 1
                yield transcript

            # Only a finished task has an exception to report. Previously the
            # loop could only exit once the pump had completed, so this was
            # safe; now that a clean close ends the loop immediately, asking a
            # pending task for its exception would raise InvalidStateError and
            # turn a normal finish into a crash.
            if pump.done() and pump.exception() is not None:
                raise pump.exception()  # noqa: RSE102 - re-raise the pump's failure

        finally:
            if pump is not None and not pump.done():
                pump.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump
            with contextlib.suppress(Exception):
                await socket.close()

    # ------------------------------------------------------------------
    # Wire format
    # ------------------------------------------------------------------
    async def _pump_audio(
        self,
        socket: Any,
        audio: AsyncIterator[AudioChunk],
        *,
        prior_text: str | None,
    ) -> None:
        """Forward audio frames until the source ends, then commit.

        ``previousText`` rides on the first frame only — the provider rejects
        it on any later chunk.
        """
        first_frame = True
        try:
            async for chunk in audio:
                message: dict[str, Any] = {
                    "message_type": MSG_INPUT_AUDIO,
                    "audio_base_64": base64.b64encode(chunk.data).decode("ascii"),
                }
                if first_frame and prior_text:
                    message["previous_text"] = prior_text
                first_frame = False
                await socket.send(json.dumps(message))

            # End of speech: ask the provider to finalise what it has.
            await socket.send(
                json.dumps(
                    {
                        "message_type": MSG_INPUT_AUDIO,
                        "audio_base_64": "",
                        "commit": True,
                    }
                )
            )
        except ConnectionClosedOK:
            # The provider finished with the audio before we did. Normal, and
            # the receive loop still drains whatever it already sent.
            return
        except ConnectionClosed as exc:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.CONNECTION_LOST,
                "Transcriber closed the connection while receiving audio.",
                retryable=True,
            ) from exc

    def _decode(self, raw: str | bytes, sequence: int) -> Transcript | None:
        """Translate one provider message into a Pulse transcript.

        Unknown message types are ignored rather than raising: a provider
        adding a message must not break a running deployment.
        """
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(message, dict):
            return None

        kind_name = message.get("message_type")

        if kind_name == MSG_RATE_LIMITED:
            logger.warning("elevenlabs.stt: provider message_type=rate_limited")
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.RATE_LIMITED,
                "Transcriber rate limit reached.",
                retryable=True,
            )

        failure = _provider_failure(kind_name, message)
        if failure is not None:
            raise failure

        if kind_name == MSG_SESSION_STARTED:
            logger.info("elevenlabs.stt: session_started")
            return None

        if kind_name in MSG_INFORMATIONAL:
            logger.info("elevenlabs.stt: provider note message_type=%s", kind_name)
            return None

        kind = {
            MSG_PARTIAL: TranscriptKind.PARTIAL,
            MSG_FINAL: TranscriptKind.FINAL,
            MSG_COMMITTED: TranscriptKind.FINAL,
        }.get(str(kind_name))
        if kind is None:
            # Ignored, but never silently: a message we do not understand is
            # exactly the thing to see when a session produces nothing.
            logger.info("elevenlabs.stt: ignoring message_type=%r", kind_name)
            return None

        text = message.get("text")
        if not isinstance(text, str):
            return None

        # Length only: a transcript is the user's speech, and does not belong
        # in a log line.
        logger.info("elevenlabs.stt: transcript kind=%s chars=%d", kind.value, len(text))
        return Transcript(
            text=text,
            kind=kind,
            language=_detected_language(message),
            confidence=_confidence(message),
            sequence=sequence,
        )

    # ------------------------------------------------------------------
    async def _open(
        self, audio_format: AudioFormat | None, *, language: str | None = None
    ) -> Any:
        """Open the provider socket.

        The credential travels in a header, never in the URL: query strings end
        up in proxy logs and error messages.
        """
        self._require_configuration()

        query = {
            "model_id": self._model_id,
            "commit_strategy": COMMIT_STRATEGY,
        }
        if audio_format is not None:
            query["sample_rate"] = str(audio_format.sample_rate_hz)
            query["audio_format"] = f"pcm_{audio_format.sample_rate_hz}"
        if language:
            # A hint only. Omitted entirely when None so the model detects.
            query["language_code"] = language

        url = STT_ENDPOINT + "?" + "&".join(f"{k}={v}" for k, v in query.items())
        headers = {"xi-api-key": self._api_key}

        connect = self._connect or websockets.connect
        try:
            socket = await asyncio.wait_for(
                connect(url, additional_headers=headers),
                timeout=self._connect_timeout,
            )
            logger.info(
                "elevenlabs.stt: connected model=%s audio_format=%s language=%s",
                self._model_id,
                query.get("audio_format", "?"),
                language or "auto",
            )
            return socket
        except TimeoutError as exc:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.TIMEOUT,
                "Transcriber did not accept a connection in time.",
                retryable=True,
            ) from exc
        except InvalidStatus as exc:
            raise _status_error(getattr(exc.response, "status_code", 0)) from exc
        except OSError as exc:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.CONNECTION_LOST,
                f"Could not reach the transcriber: {type(exc).__name__}",
                retryable=True,
            ) from exc

    def _require_configuration(self) -> None:
        if not self._api_key:
            raise VoiceUnavailableError.of(
                VoiceUnavailableReason.NOT_CONFIGURED,
                "VOICE_STT_API_KEY is not set.",
                retryable=False,
            )


def _provider_failure(
    kind_name: object, message: dict[str, Any]
) -> VoiceUnavailableError | None:
    """A typed failure for a documented provider error frame, else ``None``.

    The provider's own explanation is logged -- it names the rejected thing
    (credential, audio format, quota, message shape) and carries neither the
    key nor any audio -- so a dead session says why instead of going quiet.
    """
    if not isinstance(kind_name, str):
        return None
    if kind_name in MSG_AUTH_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.NOT_CONFIGURED, False, "Transcriber rejected the credential."
        )
    elif kind_name in MSG_INPUT_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.INVALID_AUDIO, False, "Transcriber rejected the audio input."
        )
    elif kind_name in MSG_QUOTA_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.RATE_LIMITED, False, "Transcriber quota or limit exceeded."
        )
    elif kind_name in MSG_REQUEST_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.PROVIDER_ERROR,
            False,
            "Transcriber did not understand a message.",
        )
    elif kind_name in MSG_GENERIC_ERRORS or kind_name.endswith("_error"):
        reason, retryable, detail = (
            VoiceUnavailableReason.PROVIDER_ERROR, False, "Transcriber reported an error."
        )
    else:
        return None

    explanation = message.get("error") or message.get("message") or ""
    logger.warning(
        "elevenlabs.stt: provider error message_type=%s detail=%s",
        kind_name,
        str(explanation)[:200],
    )
    return VoiceUnavailableError.of(reason, detail, retryable=retryable)


def _detected_language(message: dict[str, Any]) -> str | None:
    for key in ("language_code", "language", "detected_language"):
        value = message.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _confidence(message: dict[str, Any]) -> float | None:
    value = message.get("confidence") or message.get("language_probability")
    return float(value) if isinstance(value, int | float) else None


def _reject_unsupported_format(audio_format: AudioFormat) -> None:
    """Refuse a format the provider cannot take, before opening a socket.

    Reported rather than silently resampled: quietly changing a user's audio is
    the kind of degradation that shows up later as poor accuracy nobody can
    explain.
    """
    if audio_format.encoding is not AudioEncoding.PCM_S16LE:
        raise VoiceUnavailableError.of(
            VoiceUnavailableReason.INVALID_AUDIO,
            f"{audio_format.encoding.value} is not supported by this transcriber.",
            retryable=False,
        )
    if audio_format.channels != 1:
        raise VoiceUnavailableError.of(
            VoiceUnavailableReason.INVALID_AUDIO,
            "Only mono audio is supported.",
            retryable=False,
        )


def _status_error(status_code: int) -> VoiceUnavailableError:
    """Map a handshake status without echoing the provider's body."""
    if status_code in (401, 403):
        return VoiceUnavailableError.of(
            VoiceUnavailableReason.NOT_CONFIGURED,
            f"Transcriber rejected the credential (HTTP {status_code}).",
            retryable=False,
        )
    if status_code == 429:
        return VoiceUnavailableError.of(
            VoiceUnavailableReason.RATE_LIMITED,
            "Transcriber rate limit reached.",
            retryable=True,
        )
    return VoiceUnavailableError.of(
        VoiceUnavailableReason.PROVIDER_ERROR,
        f"Transcriber returned HTTP {status_code}.",
        retryable=status_code >= 500,
    )


__all__ = ["STT_ENDPOINT", "ElevenLabsSTTProvider"]
