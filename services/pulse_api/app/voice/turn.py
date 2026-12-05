"""The answering half of a voice turn.

Transcription produces a sentence; this turns that sentence into an answer and
speaks it. It owns no decisions of its own -- the work is done by the modules
that already do it for text:

    final transcript
      -> ConversationService.stream_turn   persistence, Brain, model, history
      -> TTSProvider.synthesize            the existing ElevenLabs adapter

**A voice turn is an ordinary conversation turn.** The transcript goes into the
same pipeline a typed message does, so intent extraction, memory recall,
context selection, knowledge lookup, permission gating, injection fencing and
persistence all apply without a single voice-specific branch. There is no
second Brain, no voice-only prompt and no voice-only history.

**Only a final transcript may arrive here.** ``Transcript.is_actionable``
already encodes the rule -- final, and not blank -- and the session checks it
before calling. A partial is a guess about to be revised, and answering one
means answering a question the user did not finish asking.

**Text first, audio second.** The reply is streamed as Brain events while it is
being generated, and only then synthesised. The provider's own contract is
text-in, audio-out over one socket per utterance; pretending tokens could be
spoken as they arrive would be inventing a capability the adapter does not
have. The practical consequence is honest latency: the user reads before they
hear.

**Failure costs the turn its voice, not the conversation.** Synthesis that
cannot run yields an error event after the text has already been delivered, so
the answer survives a mute provider.

**A calendar question has a second half.** When the Brain asks the phone to read
its calendar, the phone's findings come back as a ``device_result`` control
frame and :meth:`VoiceTurn.respond_to_device_result` answers them: the same
single-use, nothing-stored path the typed transport uses, spoken like any reply.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Any
from uuid import UUID, uuid4

from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    audio_started,
    error,
    response_completed,
    response_started,
    text_delta,
)
from app.brain.states import BrainState
from app.conversation.completion import TurnCompletion
from app.conversation.local_time import LocalClock
from app.conversation.service import ConversationService, DeviceResult, TurnRequest
from app.language.messages import message
from app.usage.limits import UsageKind, UserUsage
from app.voice.contracts import MAX_AUDIO_FRAME_BYTES, AudioChunk, AudioFormat
from app.voice.errors import VoiceUnavailableError
from app.voice.tts import TTSProvider

logger = logging.getLogger("pulse-api")

#: What a caller may receive: events to encode as text frames, audio to send as
#: binary frames. One stream, so ordering between "here is the answer" and
#: "here is the answer spoken" cannot drift.
VoiceTurnItem = BrainEvent | AudioChunk

#: Said when synthesis could not run at all. The reply itself has already been
#: sent as text, so this is the difference between a silent answer and a
#: missing one.
SPEECH_UNAVAILABLE = "I answered, but I can't speak right now."


class VoiceTurn:
    """Runs one spoken turn through the existing conversation pipeline."""

    __slots__ = (
        "_audio_format",
        "_car_mode",
        "_conversation_id",
        "_conversations",
        "_local_clock",
        "_tts",
        "_usage",
        "_user_id",
    )

    def __init__(
        self,
        conversations: ConversationService,
        tts: TTSProvider,
        user_id: UUID,
        *,
        conversation_id: UUID | None = None,
        audio_format: AudioFormat | None = None,
        local_clock: LocalClock | None = None,
        usage: UserUsage | None = None,
        car_mode: bool = False,
    ) -> None:
        self._car_mode = car_mode
        self._local_clock = local_clock
        self._usage = usage
        self._conversations = conversations
        self._tts = tts
        self._user_id = user_id
        self._conversation_id = conversation_id
        self._audio_format = audio_format or AudioFormat()

    @property
    def conversation_id(self) -> UUID | None:
        """The conversation this session speaks into, once there is one."""
        return self._conversation_id

    async def use_conversation(self, conversation_id: UUID) -> None:
        """Continue an existing conversation.

        The id comes from the client, so it is looked up under the caller's own
        row level security before it is adopted. A conversation belonging to
        someone else is simply not found -- which is also why the caller cannot
        use this to probe for other people's ids.
        """
        await self._conversations.get_conversation(self._user_id, conversation_id)
        self._conversation_id = conversation_id

    async def _ensure_conversation(self) -> UUID:
        """The conversation to answer in, created on first use.

        Created when the user actually says something rather than when the
        socket opens: an empty conversation for every connection that went
        quiet would be a row per false start.
        """
        if self._conversation_id is None:
            conversation = await self._conversations.create_conversation(self._user_id)
            self._conversation_id = conversation.id
        return self._conversation_id

    async def respond(
        self,
        text: str,
        *,
        language: str | None = None,
        source_language: str | None = None,
        request_id: UUID | None = None,
    ) -> AsyncGenerator[VoiceTurnItem, None]:
        """Answer one transcribed utterance, in text and then in audio.

        ``source_language`` is accepted for the session's responder contract
        and not used: an answer goes out in ``language``, which the session has
        already resolved from what was detected and what the user locked.

        Never raises. Every failure it can reach becomes an error event, so a
        provider outage ends a turn rather than a session.
        """
        trace_id = str(request_id or uuid4())
        completion = TurnCompletion()

        if self._usage is not None:
            decision = await self._usage.consume(UsageKind.TURN)
            if not decision.allowed:
                # Said, not sent as an ``error`` frame: the client ends the whole
                # voice session on one of those, and an used-up day is no reason
                # to drop the connection.
                line = message("daily_limit_reached", language)
                yield response_started(trace_id, response_mode="TEXT")
                yield text_delta(trace_id, line)
                yield response_completed(trace_id, state=BrainState.COMPLETE.value)
                async with contextlib.aclosing(self._speak(line, language, trace_id)) as audio:
                    async for item in audio:
                        yield item
                return

        try:
            conversation_id = await self._ensure_conversation()
            async for event in self._conversations.stream_turn(
                self._user_id,
                TurnRequest(
                    conversation_id=conversation_id,
                    text=text,
                    language=language,
                    local_time=self._local_clock.now() if self._local_clock else None,
                    car_mode=self._car_mode,
                ),
                request_id=request_id,
            ):
                # Observed as it passes, so the text that is spoken is exactly
                # the text that was streamed and stored -- not a second
                # accumulation that could disagree with either.
                completion.observe(event)
                trace_id = event.trace_id
                yield event
            completion.close()
        except Exception:
            # The pipeline handles its own expected failures and reports them
            # as error events; reaching here means something it did not
            # anticipate. The detail belongs in the log, not on the socket.
            logger.exception("Voice turn failed before an answer was produced.")
            yield error(
                trace_id,
                ErrorCode.INTERNAL_ERROR,
                "Something went wrong on my side.",
            )
            return

        spoken = completion.content
        if not spoken:
            # Nothing was said: the model failed, was interrupted, or finished
            # with nothing. The stream has already reported which, and
            # synthesising silence would add a wordless reply on top of it.
            return

        # Explicitly closed: an ``async for`` abandons its iterator without
        # closing it, and the generator below owns a provider socket.
        async with contextlib.aclosing(self._speak(spoken, language, trace_id)) as audio:
            async for item in audio:
                yield item

    async def respond_to_device_result(
        self,
        *,
        query_id: str,
        status: str,
        entries: tuple[Mapping[str, Any], ...] = (),
        language: str | None = None,
        request_id: UUID | None = None,
    ) -> AsyncGenerator[VoiceTurnItem, None]:
        """Answer a calendar question from what the phone read, in text and audio.

        The second half of a spoken calendar question. Nothing is stored here
        either: the entries, like the answer, exist for this one reply, and the
        service enforces the single-use, time-limited query.

        An error the service reports (an expired query, say) is **spoken as a
        plain line**, not sent as an ``error`` frame: the client ends the whole
        voice session on an ``error`` frame, and an old question is no reason
        to lose the session.

        Never raises, like :meth:`respond`.
        """
        trace_id = str(request_id or uuid4())
        spoken: list[str] = []

        try:
            conversation_id = self._conversation_id
            stream: AsyncIterator[BrainEvent]
            if conversation_id is None:
                stream = _expired(trace_id, language)
            else:
                stream = self._conversations.answer_device_result(
                    self._user_id,
                    DeviceResult(
                        conversation_id=conversation_id,
                        query_id=query_id,
                        status=status,
                        entries=entries,
                        language=language,
                        local_time=self._local_clock.now() if self._local_clock else None,
                    ),
                    request_id=request_id,
                )
            async for event in stream:
                trace_id = event.trace_id
                if event.type is EventType.ERROR:
                    line = str(event.payload.get("message") or "")
                    if line:
                        spoken.append(line)
                        yield text_delta(trace_id, line)
                    yield response_completed(trace_id, state=BrainState.COMPLETE.value)
                    continue
                if event.type is EventType.TEXT_DELTA:
                    spoken.append(str(event.payload.get("text") or ""))
                yield event
        except Exception:
            logger.exception("Voice calendar answer failed before a reply was produced.")
            yield error(
                trace_id,
                ErrorCode.INTERNAL_ERROR,
                "Something went wrong on my side.",
            )
            return

        text = "".join(spoken).strip()
        if not text:
            return
        async with contextlib.aclosing(self._speak(text, language, trace_id)) as audio:
            async for item in audio:
                yield item

    # ------------------------------------------------------------------
    async def _speak(
        self, text: str, language: str | None, trace_id: str
    ) -> AsyncGenerator[VoiceTurnItem, None]:
        """Synthesise a finished reply."""
        async with contextlib.aclosing(
            speak(self._tts, text, language, trace_id, audio_format=self._audio_format)
        ) as audio:
            async for item in audio:
                yield item


async def _expired(trace_id: str, language: str | None) -> AsyncGenerator[BrainEvent, None]:
    """A calendar answer with no conversation to belong to: the question is gone."""
    yield error(trace_id, ErrorCode.VALIDATION_ERROR, message("calendar_expired", language))


async def speak(
    tts: TTSProvider,
    text: str,
    language: str | None,
    trace_id: str,
    *,
    audio_format: AudioFormat,
) -> AsyncGenerator[VoiceTurnItem, None]:
    """Synthesise finished text as ``audio_started`` and framed audio.

    Shared by the answering turn and the interpreter (M13), so both speak
    through one path with one set of failure rules.

    The generator is closed explicitly on every path. The adapter tears its
    provider socket down in ``finally``, so an abandoned generator is an
    abandoned socket -- the one resource in this module that does not clean
    itself up.
    """
    audio = tts.synthesize(text, language or "en")
    started = False
    sequence = 0

    try:
        async for payload in audio:
            if not payload:
                continue
            if not started:
                started = True
                yield audio_started(
                    trace_id,
                    encoding=audio_format.encoding.value,
                    sample_rate_hz=audio_format.sample_rate_hz,
                    channels=audio_format.channels,
                )
            for frame in _framed(payload):
                yield AudioChunk(data=frame, sequence=sequence)
                sequence += 1
    except VoiceUnavailableError as exc:
        # A classified failure: unconfigured, a language Pulse cannot
        # speak, a provider outage. ``user_message`` is written to be shown.
        yield error(
            trace_id,
            ErrorCode.PROVIDER_UNAVAILABLE,
            exc.user_message,
            retryable=exc.retryable,
        )
    except Exception:
        logger.exception("Speech synthesis failed; the reply stays text.")
        yield error(trace_id, ErrorCode.PROVIDER_UNAVAILABLE, SPEECH_UNAVAILABLE)
    finally:
        await _aclose(audio)


def _framed(payload: bytes) -> tuple[bytes, ...]:
    """Split synthesised audio into frames the transport accepts.

    The provider decides its own chunk sizes and is under no obligation to
    respect ours. Splitting here keeps every frame inside the limit the inbound
    path already enforces, so one bound describes the socket in both
    directions.
    """
    if len(payload) <= MAX_AUDIO_FRAME_BYTES:
        return (payload,)
    return tuple(
        payload[start : start + MAX_AUDIO_FRAME_BYTES]
        for start in range(0, len(payload), MAX_AUDIO_FRAME_BYTES)
    )


async def _aclose(stream: object) -> None:
    """Close an async generator, tolerating one that has none of that."""
    closer = getattr(stream, "aclose", None)
    if closer is None:
        return
    try:
        await closer()
    except Exception:  # pragma: no cover - teardown must not raise
        logger.debug("Ignoring error while closing the audio stream.", exc_info=True)


__all__ = ["SPEECH_UNAVAILABLE", "VoiceTurn", "VoiceTurnItem", "speak"]
