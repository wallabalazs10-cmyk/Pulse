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

**Language detection is switched on** (``include_language_detection``). Without
it the recogniser never reports a language, so the interpreter could not tell
which of the two people spoke. It adds a ``committed_transcript_with_timestamps``
message before each plain commit; see :class:`_LanguageTracker`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import math
from collections.abc import AsyncIterator, Sequence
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
#: Sent *in addition to* the plain committed transcript, and only when language
#: detection is asked for. It arrives first and is the one message that names the
#: language of a finished sentence. Verified against the live service with
#: ``scripts/probe_stt_messages.py``: partials, then this, then the plain commit.
MSG_COMMITTED_STAMPED: Final = "committed_transcript_with_timestamps"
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


class _LanguageTracker:
    """Which language the sentence being recognised turned out to be in.

    The recogniser names the language in two places, neither of them on the
    message that finishes a sentence: on the partial transcripts (once it has
    decided) and on the "with timestamps" message that precedes the plain
    commit. This remembers both so the finished sentence can carry a language,
    and forgets it as soon as it has, so one sentence's language is never lent
    to the next.

    One per connection, never on the provider: the provider is shared by every
    call in progress.
    """

    __slots__ = ("_partial", "_stamped")

    def __init__(self) -> None:
        self._partial: str | None = None
        self._stamped: str | None = None

    def note_partial(self, language: str | None) -> None:
        # A partial means a sentence is under way: whatever stamp is left over
        # belongs to the one before it.
        self._stamped = None
        if language:
            self._partial = language

    def note_stamped(self, language: str | None) -> None:
        if language:
            self._stamped = language

    def take(self) -> str | None:
        """The language of the sentence that just finished; starts the next clean."""
        language = self._stamped or self._partial
        self._partial = None
        self._stamped = None
        return language


#: A frame quieter than this is treated as silence when averaging loudness, so a
#: long pause around a short sentence does not drag the average down.
ACTIVE_FLOOR_DBFS: Final = -50.0
_FULL_SCALE: Final = 32768.0


def _dbfs(level: float) -> float:
    """A 16-bit sample magnitude as decibels below full scale (0 is the loudest)."""
    return 20.0 * math.log10(max(level, 1.0) / _FULL_SCALE)


class _LevelMeter:
    """How loud the audio sent since the last final transcript was.

    Answers one question when a spoken sentence is recognised badly: was the
    microphone signal weak or clipped, or was it the recogniser? Numbers only --
    the audio itself is never kept, and nothing here can raise: measuring a
    sentence must never end one.
    """

    __slots__ = ("_active_samples", "_active_squares", "_peak", "_rate", "_samples")

    def __init__(self, sample_rate_hz: int) -> None:
        self._rate = max(1, sample_rate_hz)
        self.reset()

    def reset(self) -> None:
        self._samples = 0
        self._peak = 0
        self._active_samples = 0
        self._active_squares = 0

    def add(self, data: bytes) -> None:
        """Fold one frame of 16-bit little-endian mono PCM into the totals."""
        with contextlib.suppress(Exception):
            usable = len(data) - (len(data) % 2)
            if usable <= 0:
                return
            samples = memoryview(data)[:usable].cast("h")
            count = len(samples)
            squares = sum(value * value for value in samples)
            self._samples += count
            self._peak = max(self._peak, max(abs(value) for value in samples))
            if _dbfs(math.sqrt(squares / count)) > ACTIVE_FLOOR_DBFS:
                self._active_samples += count
                self._active_squares += squares

    def summary(self) -> tuple[float, float | None, float | None]:
        """``(sent_ms, peak_dbfs, active_rms_dbfs)``; the levels are None when empty."""
        sent_ms = self._samples / self._rate * 1000.0
        if self._samples == 0:
            return sent_ms, None, None
        peak = _dbfs(float(self._peak))
        if self._active_samples == 0:
            return sent_ms, peak, None
        return sent_ms, peak, _dbfs(math.sqrt(self._active_squares / self._active_samples))

    def log_and_reset(self) -> None:
        with contextlib.suppress(Exception):
            sent_ms, peak, active_rms = self.summary()
            logger.info(
                "elevenlabs.stt: utterance_audio sent_ms=%d peak_dbfs=%s active_rms_dbfs=%s",
                round(sent_ms),
                "none" if peak is None else f"{peak:.1f}",
                "none" if active_rms is None else f"{active_rms:.1f}",
            )
        self.reset()


class ElevenLabsSTTProvider:
    """Scribe v2 Realtime behind the Pulse ``STTProvider`` interface."""

    provider_id = "elevenlabs"

    __slots__ = (
        "_api_key",
        "_connect",
        "_connect_timeout",
        "_idle_timeout",
        "_model_id",
        "_use_language_hints",
    )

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
        self._use_language_hints = settings.voice_stt_language_hints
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
        language_hints: Sequence[str] = (),
    ) -> AsyncIterator[Transcript]:
        """Stream audio up and transcripts down.

        Audio is pumped by a background task so reading transcripts never
        blocks on the microphone and vice versa. Without that split, a silent
        speaker would stall transcript delivery and a talkative one would stall
        the reader — either way the latency budget is gone.
        """
        self._require_configuration()
        _reject_unsupported_format(audio_format)

        socket = await self._open(audio_format, language=language, language_hints=language_hints)
        sequence = 0
        pump: asyncio.Task[None] | None = None
        meter = _LevelMeter(audio_format.sample_rate_hz)
        tracker = _LanguageTracker()

        try:
            pump = asyncio.ensure_future(
                self._pump_audio(socket, audio, prior_text=prior_text, meter=meter)
            )

            while True:
                try:
                    raw = await asyncio.wait_for(socket.recv(), timeout=self._idle_timeout)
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

                transcript = self._decode(raw, sequence, tracker)
                if transcript is None:
                    continue
                sequence += 1
                if transcript.kind is TranscriptKind.FINAL:
                    meter.log_and_reset()
                yield transcript

            # Only a finished task has an exception to report. Previously the
            # loop could only exit once the pump had completed, so this was
            # safe; now that a clean close ends the loop immediately, asking a
            # pending task for its exception would raise InvalidStateError and
            # turn a normal finish into a crash.
            failure = pump.exception() if pump.done() else None
            if failure is not None:
                raise failure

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
        meter: _LevelMeter | None = None,
    ) -> None:
        """Forward audio frames until the source ends, then commit.

        ``previousText`` rides on the first frame only — the provider rejects
        it on any later chunk.
        """
        first_frame = True
        try:
            async for chunk in audio:
                if meter is not None:
                    meter.add(chunk.data)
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

    def _decode(
        self, raw: str | bytes, sequence: int, tracker: _LanguageTracker | None = None
    ) -> Transcript | None:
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

        if kind_name == MSG_COMMITTED_STAMPED:
            # Not a sentence of its own: the plain commit that follows carries
            # the text, and handling both would answer every sentence twice.
            # Only the language is taken from it.
            if tracker is not None:
                tracker.note_stamped(_detected_language(message))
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

        language = _detected_language(message)
        confidence = _confidence(message)
        if tracker is not None:
            if kind is TranscriptKind.PARTIAL:
                tracker.note_partial(language)
            else:
                language = language or tracker.take()
        # Length and the detected language only: a transcript is the user's
        # speech, and does not belong in a log line. The language code is what
        # tells a wrongly detected language from a poorly heard sentence.
        logger.info(
            "elevenlabs.stt: transcript kind=%s chars=%d language=%s confidence=%s",
            kind.value,
            len(text),
            language or "none",
            "none" if confidence is None else f"{confidence:.2f}",
        )
        return Transcript(
            text=text,
            kind=kind,
            language=language,
            confidence=confidence,
            sequence=sequence,
        )

    # ------------------------------------------------------------------
    async def _open(
        self,
        audio_format: AudioFormat | None,
        *,
        language: str | None = None,
        language_hints: Sequence[str] = (),
    ) -> Any:
        """Open the provider socket.

        ``language_hints`` (likeliest first) becomes the provider's primary and
        secondary languages. Detection stays on, so either may still be heard
        and reported; a locked ``language`` takes precedence over the hints.

        The credential travels in a header, never in the URL: query strings end
        up in proxy logs and error messages.
        """
        self._require_configuration()

        query = {
            "model_id": self._model_id,
            "commit_strategy": COMMIT_STRATEGY,
            # Without this the recogniser never says what language it heard, and
            # the interpreter cannot tell who is speaking.
            "include_language_detection": "true",
        }
        if audio_format is not None:
            query["sample_rate"] = str(audio_format.sample_rate_hz)
            query["audio_format"] = f"pcm_{audio_format.sample_rate_hz}"
        pairs: list[tuple[str, str]] = list(query.items())
        hints = (
            tuple(code for code in language_hints if code)
            if not language and self._use_language_hints
            else ()
        )
        if language:
            # A hint only. Omitted entirely when None so the model detects.
            pairs.append(("language_code", language))
        elif hints:
            pairs.append(("language_code", hints[0]))
            pairs.extend(("secondary_languages", code) for code in hints[1:])

        url = STT_ENDPOINT + "?" + "&".join(f"{k}={v}" for k, v in pairs)
        headers = {"xi-api-key": self._api_key}

        connect = self._connect or websockets.connect
        try:
            socket = await asyncio.wait_for(
                connect(url, additional_headers=headers),
                timeout=self._connect_timeout,
            )
            logger.info(
                "elevenlabs.stt: connected model=%s audio_format=%s language=%s hints=%s",
                self._model_id,
                query.get("audio_format", "?"),
                language or "auto",
                "+".join(hints) or "none",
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


def _provider_failure(kind_name: object, message: dict[str, Any]) -> VoiceUnavailableError | None:
    """A typed failure for a documented provider error frame, else ``None``.

    The provider's own explanation is logged -- it names the rejected thing
    (credential, audio format, quota, message shape) and carries neither the
    key nor any audio -- so a dead session says why instead of going quiet.
    """
    if not isinstance(kind_name, str):
        return None
    if kind_name in MSG_AUTH_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.NOT_CONFIGURED,
            False,
            "Transcriber rejected the credential.",
        )
    elif kind_name in MSG_INPUT_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.INVALID_AUDIO,
            False,
            "Transcriber rejected the audio input.",
        )
    elif kind_name in MSG_QUOTA_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.RATE_LIMITED,
            False,
            "Transcriber quota or limit exceeded.",
        )
    elif kind_name in MSG_REQUEST_ERRORS:
        reason, retryable, detail = (
            VoiceUnavailableReason.PROVIDER_ERROR,
            False,
            "Transcriber did not understand a message.",
        )
    elif kind_name in MSG_GENERIC_ERRORS or kind_name.endswith("_error"):
        reason, retryable, detail = (
            VoiceUnavailableReason.PROVIDER_ERROR,
            False,
            "Transcriber reported an error.",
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
