"""Voice session lifecycle.

Owns the states from Blueprint §13.2 and the rules that make them mean
something.

**The state machine is not bookkeeping.** Blueprint §13.3 requires the client
to surface microphone state clearly, and it can only do that if the server's
notion of the state is honest. So transitions are validated, and a session that
is not ``LISTENING`` refuses audio rather than quietly accepting it — an
indicator showing "not listening" while frames are being transcribed would be
the worst possible bug in this module.

**Interruption is a first-class ending, not an error.** Brain v0.6 §54 and
Voice Spec §3: if the user speaks while Pulse is speaking, Pulse stops
immediately. ``INTERRUPTED`` is therefore reachable from ``SPEAKING`` and
carries no error.

**Language switching preserves context.** A detected language change updates
what Pulse answers in; it never resets the session or the conversation. Voice
Spec §5 asks for exactly this, and the conversation id is untouched by it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Final, Protocol
from uuid import UUID, uuid4

from app.brain.events import BrainEvent
from app.voice import languages
from app.voice.contracts import (
    SESSION_IDLE_TIMEOUT_SECONDS,
    AudioChunk,
    AudioFormat,
    Transcript,
    VoiceEvent,
    VoiceEventType,
    VoiceState,
    VoiceUnavailableReason,
)
from app.voice.errors import InvalidVoiceStateError, VoiceUnavailableError
from app.voice.measure import Outcome, TurnMeasure, audio_ms
from app.voice.stt import STTProvider

logger = logging.getLogger("pulse-api")

#: What a voice stream carries. Voice events describe the user speaking; Brain
#: events describe Pulse answering, in the same shapes the text transport
#: sends; audio chunks are the spoken reply, which a transport writes as binary
#: rather than as JSON. ``app.brain.events`` stays the one definition of the
#: answering half -- this module adds no second event set.
VoiceStreamItem = VoiceEvent | BrainEvent | AudioChunk


class VoiceResponder(Protocol):
    """The answering half of a session: what happens to a finished utterance.

    ``VoiceTurn`` answers it through the conversation pipeline; the interpreter
    (M13) translates it. The session owns neither decision -- it only moves
    through its states around whichever responder it holds.
    """

    def respond(
        self,
        text: str,
        *,
        language: str | None = None,
        source_language: str | None = None,
    ) -> AsyncGenerator[VoiceStreamItem, None]:
        """``language`` is what Pulse would answer in; ``source_language`` is
        what the person actually spoke, unresolved."""
        ...


#: Legal transitions. Anything absent is rejected.
_TRANSITIONS: Final[dict[VoiceState, frozenset[VoiceState]]] = {
    VoiceState.IDLE: frozenset({VoiceState.LISTENING, VoiceState.ERROR}),
    VoiceState.LISTENING: frozenset({VoiceState.PROCESSING, VoiceState.IDLE, VoiceState.ERROR}),
    VoiceState.PROCESSING: frozenset(
        {VoiceState.SPEAKING, VoiceState.LISTENING, VoiceState.IDLE, VoiceState.ERROR}
    ),
    # Speaking may be cut short at any moment. That is the product working as
    # intended, not a failure.
    VoiceState.SPEAKING: frozenset(
        {VoiceState.INTERRUPTED, VoiceState.LISTENING, VoiceState.IDLE, VoiceState.ERROR}
    ),
    VoiceState.INTERRUPTED: frozenset({VoiceState.LISTENING, VoiceState.IDLE}),
    VoiceState.ERROR: frozenset({VoiceState.IDLE}),
}

#: How many reconnects are attempted before giving up.
MAX_RECONNECT_ATTEMPTS: Final = 2

#: States in which a few frames of microphone audio can still arrive, and it is
#: not a protocol error. The client closes its microphone when it sees the final
#: transcript, but frames already on the wire land after the server has moved on
#: to answering. They are the tail of a sentence that was already transcribed.
LATE_AUDIO_STATES: Final = frozenset(
    {VoiceState.PROCESSING, VoiceState.SPEAKING, VoiceState.INTERRUPTED}
)


#: How many microphone frames may wait for a transcriber attempt to take them.
#: Only matters in the moment between one connection ending and the next
#: starting; when it is full the oldest frame is dropped, so the buffer cannot
#: grow while nothing is reading.
MAX_BUFFERED_FRAMES: Final = 100


class _AudioRelay:
    """Reads the incoming audio on behalf of the whole session.

    A transcriber attempt reads the microphone through ``frames()``. When an
    attempt is cancelled -- the provider gave up after silence and is about to
    reconnect -- only that attempt's read of the queue is cancelled. Before
    this existed the attempts read the transport's own generator directly, and
    cancelling the read cancelled *it*: the generator died, the next attempt
    found an audio stream that had already ended, and the session finished
    without a word.
    """

    __slots__ = ("_capacity", "_failure", "_queue", "_source", "_task", "dropped")

    def __init__(self, source: AsyncIterator[AudioChunk], *, capacity: int = MAX_BUFFERED_FRAMES):
        self._source = source
        self._capacity = capacity
        # ``None`` marks the end of the audio.
        self._queue: asyncio.Queue[AudioChunk | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._failure: Exception | None = None
        self.dropped = 0

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._pump())

    async def _pump(self) -> None:
        try:
            async for chunk in self._source:
                if self._queue.qsize() >= self._capacity:
                    self._queue.get_nowait()
                    self.dropped += 1
                self._queue.put_nowait(chunk)
        except Exception as exc:  # handed to whoever reads next, as a direct read would
            self._failure = exc
        finally:
            self._queue.put_nowait(None)

    async def frames(self) -> AsyncIterator[AudioChunk]:
        """One attempt's view of the audio. Safe to abandon or cancel."""
        while True:
            item = await self._queue.get()
            if item is None:
                # Leave the marker for the next attempt: an ended stream stays ended.
                self._queue.put_nowait(None)
                if self._failure is not None:
                    raise self._failure
                return
            yield item

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if self.dropped:
            # A count only: the audio itself is never kept.
            logger.info(
                "voice.session: dropped %d buffered audio frame(s) nobody was reading",
                self.dropped,
            )


@dataclass(slots=True)
class VoiceSessionConfig:
    """Per-session settings."""

    audio_format: AudioFormat = field(default_factory=AudioFormat)
    preferred_language: str | None = None
    """A locked output language. Detection keeps running regardless."""

    idle_timeout_seconds: float = SESSION_IDLE_TIMEOUT_SECONDS
    max_reconnect_attempts: int = MAX_RECONNECT_ATTEMPTS


class VoiceSession:
    """One user's realtime speech session.

    Holds no audio. Frames are forwarded to the transcriber and dropped; see
    ``docs/voice.md`` §6.
    """

    __slots__ = (
        "_audio_bytes",
        "_cancelled",
        "_config",
        "_hints",
        "_last_final_text",
        "_late_frames",
        "_provider",
        "_state",
        "_turn",
        "detected_language",
        "reconnects",
        "session_id",
        "user_id",
    )

    def __init__(
        self,
        provider: STTProvider,
        user_id: UUID,
        config: VoiceSessionConfig | None = None,
        *,
        session_id: UUID | None = None,
        turn: VoiceResponder | None = None,
    ) -> None:
        self._provider = provider
        self._config = config or VoiceSessionConfig()
        self._state = VoiceState.IDLE
        self._cancelled = asyncio.Event()
        self._last_final_text: str | None = None
        self._audio_bytes = 0
        self._late_frames = 0
        self._hints: Callable[[], tuple[str, ...]] = _no_hints
        self._turn = turn
        self.user_id = user_id
        self.session_id = session_id or uuid4()
        self.detected_language: str | None = None
        self.reconnects = 0

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    @property
    def state(self) -> VoiceState:
        return self._state

    def use_turn(self, turn: VoiceResponder | None) -> None:
        """Swap the answering half.

        Takes effect from the next finished utterance: ``_answer`` reads the
        responder when an utterance arrives, so one already being answered
        finishes with the responder it started with.
        """
        self._turn = turn

    def use_language_hints(self, source: Callable[[], tuple[str, ...]]) -> None:
        """Say where the expected languages are read from.

        Asked at the start of every transcriber attempt, so a change of
        languages -- or the partner being named -- reaches the recogniser the
        next time it connects. The recogniser only takes them when it opens a
        connection; a connection already open keeps the ones it was given.
        """
        self._hints = source

    @property
    def is_listening(self) -> bool:
        return self._state is VoiceState.LISTENING

    def transition(self, requested: VoiceState) -> VoiceState:
        """Move to ``requested`` or raise.

        Validated because the client's microphone indicator is derived from
        this. A wrong state is not a cosmetic bug; it is Pulse telling the user
        it is not listening while it is.
        """
        if requested not in _TRANSITIONS.get(self._state, frozenset()):
            raise InvalidVoiceStateError(self._state.value, requested.value)
        self._state = requested
        return requested

    def state_event(self) -> VoiceEvent:
        return VoiceEvent(
            VoiceEventType.SESSION_STATE,
            str(self.session_id),
            {"state": self._state.value},
        )

    # ------------------------------------------------------------------
    # Interruption
    # ------------------------------------------------------------------
    def interrupt(self) -> None:
        """Stop immediately. Safe to call from any state.

        Voice Spec §3: if the user interrupts, Pulse stops speaking and
        listens. Never rejected — refusing an interrupt because of the current
        state would be the one refusal a user cannot forgive.
        """
        self._cancelled.set()
        if self._state is VoiceState.SPEAKING:
            self._state = VoiceState.INTERRUPTED

    @property
    def interrupted(self) -> bool:
        return self._cancelled.is_set()

    def resume(self) -> None:
        """Clear the interrupt flag for the next utterance."""
        self._cancelled = asyncio.Event()
        if self._state is VoiceState.INTERRUPTED:
            self._state = VoiceState.LISTENING

    # ------------------------------------------------------------------
    # Transcription
    # ------------------------------------------------------------------
    async def listen(
        self, audio: AsyncIterator[AudioChunk]
    ) -> AsyncGenerator[VoiceStreamItem, None]:
        """Transcribe an audio stream, yielding voice events.

        Reconnects on a retryable provider failure, passing the last final
        transcript as ``prior_text`` so a resumed session continues rather than
        restarting mid-sentence. Only retryable failures are retried: retrying
        an unconfigured provider would just burn the budget and delay the
        honest answer. The budget counts failures in a row: a recognised
        sentence refills it, a partial transcript does not.

        The audio is read once, here, and handed to each attempt in turn, so a
        cancelled attempt cannot take the microphone stream down with it.
        """
        self.transition(VoiceState.LISTENING)
        yield self._event(VoiceEventType.SESSION_STARTED, format=self._format_summary())
        yield self.state_event()

        relay = _AudioRelay(audio)
        relay.start()
        try:
            attempt = 0
            while True:
                heard_a_sentence = False
                try:
                    # ``aclosing`` at every level: an ``async for`` does not close
                    # the iterator it abandons, so a client that disconnects
                    # mid-answer would leave the nested generators -- and the
                    # provider sockets inside them -- to the garbage collector.
                    attempt_audio = relay.frames()
                    async with contextlib.aclosing(self._run_once(attempt_audio)) as attempt_stream:
                        async for event in attempt_stream:
                            if (
                                isinstance(event, VoiceEvent)
                                and event.type is VoiceEventType.TRANSCRIPT_FINAL
                            ):
                                heard_a_sentence = True
                            yield event
                    return
                except VoiceUnavailableError as exc:
                    if heard_a_sentence:
                        # The connection worked long enough to recognise a sentence,
                        # so this is a new trouble, not the same one again. Without
                        # this the budget never refilled: a long conversation with
                        # a few quiet minutes in it ran out and ended for good.
                        attempt = 0
                    if not exc.retryable or attempt >= self._config.max_reconnect_attempts:
                        logger.warning(
                            "voice.session: transcriber failed (%s, retryable=%s) -- "
                            "giving up after %d reconnect(s): %s",
                            exc.unavailability.reason.value,
                            exc.retryable,
                            attempt,
                            exc.unavailability.detail[:200],
                        )
                        self._state = VoiceState.ERROR
                        yield self._error_event(exc)
                        return
                    attempt += 1
                    self.reconnects += 1
                    logger.warning(
                        "voice.session: transcriber failed (%s) -- "
                        "reconnecting, attempt %d/%d: %s",
                        exc.unavailability.reason.value,
                        attempt,
                        self._config.max_reconnect_attempts,
                        exc.unavailability.detail[:200],
                    )
                    yield self._event(
                        VoiceEventType.VOICE_ERROR,
                        reason=exc.unavailability.reason.value,
                        retrying=True,
                        attempt=attempt,
                    )
        finally:
            await relay.stop()

    async def _run_once(
        self, audio: AsyncIterator[AudioChunk]
    ) -> AsyncGenerator[VoiceStreamItem, None]:
        """One transcription attempt."""
        speech_started = False

        # Passed only when there is something to pass, so a transcriber that
        # knows nothing of hints is used exactly as before.
        hints = self._hints()
        extra: dict[str, tuple[str, ...]] = {"language_hints": hints} if hints else {}
        stream = self._provider.transcribe(
            self._guarded(audio),
            audio_format=self._config.audio_format,
            language=self._config.preferred_language,
            prior_text=self._last_final_text,
            **extra,
        )

        async for transcript in stream:
            if self.interrupted:
                # Stop emitting at once. Anything after an interrupt is about a
                # question the user has already moved on from.
                yield self._event(VoiceEventType.SPEECH_STOPPED, interrupted=True)
                return

            if not speech_started:
                speech_started = True
                yield self._event(VoiceEventType.SPEECH_STARTED)

            language_event = self._note_language(transcript)
            if language_event is not None:
                yield language_event

            yield self._transcript_event(transcript)

            if transcript.is_final:
                self._last_final_text = transcript.text

            if transcript.is_actionable:
                # The one place speech becomes a question. ``is_actionable``
                # is final-and-not-blank, so a partial or an empty utterance
                # never reaches the Brain.
                if speech_started:
                    yield self._event(VoiceEventType.SPEECH_STOPPED, interrupted=False)
                    speech_started = False
                async with contextlib.aclosing(self._answer(transcript)) as answer:
                    async for item in answer:
                        yield item

        if speech_started:
            yield self._event(VoiceEventType.SPEECH_STOPPED, interrupted=False)

    async def _answer(self, transcript: Transcript) -> AsyncGenerator[VoiceStreamItem, None]:
        """Answer a finished utterance, moving through the declared states.

        The states are the ones Blueprint §13.2 already defines and this class
        already validates: ``PROCESSING`` while the Brain works, ``SPEAKING``
        while audio is sent, and back to ``LISTENING``, which is what tells the
        client the next turn may begin.

        While Pulse is answering, the session is not ``LISTENING``, and
        ``_guarded`` refuses audio that arrives anyway. That is the protocol,
        not an accident: a client stops capturing when it sees the final
        transcript and resumes on the return to ``LISTENING``. Interrupting
        mid-answer is what the ``interrupt`` control message is for.
        """
        if self._turn is None:
            # Transcription only: this session was built without an answering
            # half. The transcript events still went out, so a caller using the
            # session purely to transcribe gets exactly what it asked for.
            return

        self.transition(VoiceState.PROCESSING)
        yield self.state_event()

        language, _ = self.output_language()
        source = languages.normalise(transcript.language) or self.detected_language

        # Audio the transcriber was given since the last answer is what this
        # turn's listening cost; taken now so the next turn starts from zero.
        measure = TurnMeasure(audio_ms(self._audio_bytes, self._config.audio_format))
        self._audio_bytes = 0
        outcome = Outcome.COMPLETED

        try:
            async with contextlib.aclosing(
                self._turn.respond(transcript.text, language=language, source_language=source)
            ) as answer:
                async for item in answer:
                    if self.interrupted:
                        # Voice Spec §3. Stop where we are; the rest of an
                        # answer the user has moved on from is not worth
                        # delivering.
                        outcome = Outcome.INTERRUPTED
                        break
                    measure.note(item)
                    if isinstance(item, AudioChunk) and self._state is not VoiceState.SPEAKING:
                        self.transition(VoiceState.SPEAKING)
                        yield self.state_event()
                    yield item
        except BaseException as exc:
            # Includes ``GeneratorExit``: the consumer disconnected mid-answer.
            # The state is restored without emitting, because yielding while a
            # generator is closing raises "async generator ignored
            # GeneratorExit" -- which would abort the unwinding before it
            # reached the provider sockets further down.
            cut_off = isinstance(exc, asyncio.CancelledError | GeneratorExit)
            measure.finish(Outcome.CANCELLED if cut_off else Outcome.ERROR)
            self._settle()
            raise

        measure.finish(outcome)
        self._settle()
        yield self.state_event()

    def _settle(self) -> None:
        """Return to a state another utterance can arrive in.

        Whatever happened -- finished, interrupted, failed -- a session left in
        ``PROCESSING`` or ``SPEAKING`` would refuse the next thing the user
        says while showing them an indicator that says otherwise.
        """
        if self._late_frames:
            # A count only: the audio itself is never kept.
            logger.info(
                "voice.session: dropped %d late audio frame(s) that arrived while answering",
                self._late_frames,
            )
            self._late_frames = 0
        if self._state in (VoiceState.PROCESSING, VoiceState.SPEAKING):
            self.transition(VoiceState.LISTENING)
        elif self._state is VoiceState.INTERRUPTED:
            self.resume()

    async def _guarded(self, audio: AsyncIterator[AudioChunk]) -> AsyncIterator[AudioChunk]:
        """Forward audio while the session is entitled to receive it.

        Two guards:

        * audio arriving in a state where none is expected (not listening and
          not answering) means the client and server disagree about the
          microphone state, and is refused;
        * an idle stream is closed rather than held open, because a session
          receiving nothing is not a listening session and should not look
          like one.

        Audio that arrives while Pulse is *answering* is the tail of the
        sentence just transcribed, still on the wire when the client closed its
        microphone. It is dropped and counted, not refused: refusing it ended
        the session's audio for good, and the failure only surfaced much later,
        when the transcriber timed out, as "I could not hear you".
        """
        while True:
            if self.interrupted:
                return
            try:
                chunk = await asyncio.wait_for(
                    _anext_or_none(audio), timeout=self._config.idle_timeout_seconds
                )
            except TimeoutError as exc:
                raise VoiceUnavailableError.of(
                    VoiceUnavailableReason.TIMEOUT,
                    "No audio received before the idle timeout.",
                    retryable=False,
                    user_message="I stopped listening because it went quiet.",
                ) from exc

            if chunk is None:
                return
            if not self.is_listening and self._state in LATE_AUDIO_STATES:
                self._late_frames += 1
                continue
            if not self.is_listening:
                raise VoiceUnavailableError.of(
                    VoiceUnavailableReason.INVALID_AUDIO,
                    f"Audio received while session state is {self._state.value}.",
                    retryable=False,
                )
            self._audio_bytes += len(chunk.data)
            yield chunk

    # ------------------------------------------------------------------
    # Language
    # ------------------------------------------------------------------
    def _note_language(self, transcript: Transcript) -> VoiceEvent | None:
        """Record a detected language, emitting an event when it changes.

        A change does **not** reset the session. Voice Spec §5: context is
        preserved across a language switch, so the conversation continues and
        only the answer's language moves.
        """
        detected = languages.normalise(transcript.language)
        if detected is None or detected == self.detected_language:
            return None

        previous = self.detected_language
        self.detected_language = detected

        output_language, substituted = languages.resolve_output_language(
            detected, self._config.preferred_language
        )
        return self._event(
            VoiceEventType.LANGUAGE_DETECTED,
            language=detected,
            previous=previous,
            output_language=output_language,
            substituted=substituted,
            supported=languages.is_supported(detected),
        )

    def output_language(self) -> tuple[str, bool]:
        """The language Pulse should answer in, and whether it was substituted."""
        return languages.resolve_output_language(
            self.detected_language, self._config.preferred_language
        )

    # ------------------------------------------------------------------
    def _transcript_event(self, transcript: Transcript) -> VoiceEvent:
        event_type = (
            VoiceEventType.TRANSCRIPT_FINAL
            if transcript.is_final
            else VoiceEventType.TRANSCRIPT_PARTIAL
        )
        return VoiceEvent(
            event_type,
            str(self.session_id),
            {
                "text": transcript.text,
                "language": transcript.language,
                "confidence": transcript.confidence,
                "sequence": transcript.sequence,
                # Explicit rather than implied by the event name, so a client
                # that switches on one field cannot act on a revisable guess.
                "is_final": transcript.is_final,
            },
        )

    def _error_event(self, exc: VoiceUnavailableError) -> VoiceEvent:
        return self._event(
            VoiceEventType.VOICE_ERROR,
            reason=exc.unavailability.reason.value,
            retrying=False,
            message=exc.user_message,
        )

    def _event(self, event_type: VoiceEventType, **payload: object) -> VoiceEvent:
        return VoiceEvent(event_type, str(self.session_id), payload)

    def _format_summary(self) -> str:
        audio = self._config.audio_format
        return f"{audio.encoding.value}@{audio.sample_rate_hz}"

    def close(self) -> VoiceEvent:
        """End the session."""
        self._cancelled.set()
        if self._state is not VoiceState.IDLE:
            self._state = VoiceState.IDLE
        return self._event(VoiceEventType.SESSION_CLOSED, reconnects=self.reconnects)


def _no_hints() -> tuple[str, ...]:
    return ()


async def _anext_or_none(iterator: AsyncIterator[AudioChunk]) -> AudioChunk | None:
    with contextlib.suppress(StopAsyncIteration):
        return await anext(iterator)
    return None


__all__ = [
    "MAX_BUFFERED_FRAMES",
    "MAX_RECONNECT_ATTEMPTS",
    "VoiceResponder",
    "VoiceSession",
    "VoiceSessionConfig",
    "VoiceStreamItem",
]
