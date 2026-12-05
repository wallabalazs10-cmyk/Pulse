"""Voice WebSocket route.

The server/client boundary for realtime audio. The client streams raw frames to
Pulse; Pulse holds the provider connection. **No provider credential ever
reaches the client**, which is the whole reason the audio takes this detour
rather than going straight from the device to a transcriber.

Blueprint §18 names ``POST /v1/voice/session``. That REST shape cannot carry
duplex audio, so the canonical transport decision applies: SSE for text,
WebSocket for bidirectional voice. The path is kept.

Wire protocol:

    client → server   binary frames  = audio
                      text frames    = {"type": "interrupt" | "close" | "config" |
                                        "save" | "device_result"}
    server → client   text frames    = voice events and Brain events, JSON
                      binary frames  = synthesised reply audio

The answering half of a turn speaks the **Brain's** event vocabulary, not a
voice-only one: ``response_started``, ``text_delta``, ``response_completed``,
``error`` are the same events the SSE transport sends for a typed turn, encoded
here as JSON text frames instead. ``audio_started`` describes the audio that
follows it, and the bytes themselves arrive as binary frames rather than base64
in JSON.

**A turn is half-duplex.** While Pulse is answering, the session is not
``LISTENING`` and audio sent anyway is refused -- the client stops capturing
when it sees ``transcript_final`` and resumes when the state returns to
``LISTENING``. Barging in is done with ``{"type": "interrupt"}``, which is
exactly why control messages share this socket.

**Interpreter mode (M13)** is switched on the same socket with a ``config``
frame: ``{"type": "config", "mode": "interpreter", "self_language": "hu",
"partner_language": "de" | null, "speak": true}``. Later ``config`` frames may
change any of those fields; ``{"mode": "assistant"}`` switches back. Each
accepted change is acknowledged with ``mode_changed``; a refused one with a
``voice_error`` whose reason is ``INVALID_CONFIG``. While interpreting, each
finished utterance produces the Brain's text events for the translation, an
``interpretation`` event, and -- with ``speak`` on -- the translation's audio.

Nothing said while interpreting is written anywhere. ``{"type": "save"}`` asks
for the conversation so far to be kept: it is answered with
``interpretation_saved`` (``conversation_id``, ``saved``, ``omitted``), or with
a ``voice_error`` whose reason is ``NOT_INTERPRETING``, ``NOTHING_TO_SAVE`` or
``SAVE_FAILED``. Asking again later adds what was said since to the same
conversation.

**A calendar question takes two requests**, here as on the typed transport. The
first is the ordinary spoken turn, which ends with a ``device_action`` event of
``read_calendar`` (``query_id``, ``from_date``, ``to_date``). The phone reads its
calendar and answers on this socket with ``{"type": "device_result",
"query_id": ..., "status": "ok" | "denied" | "cancelled" |
"permission_required" | "unavailable", "entries": [...]}``. The reply goes out
like any other turn -- ``session_state`` ``PROCESSING``, the text events, the
audio, then ``LISTENING`` -- and nothing of it, the entries included, is kept.
A result the server was not waiting for is answered with a spoken line saying
the question has expired; one that arrives while the session is busy is dropped.

Authentication happens right after the socket is accepted, not before it. The
socket is upgraded first, then the caller is authenticated and checked for the
microphone permission; a caller that fails either receives a structured
``error`` frame and a close with a policy code, and no audio is ever read from
an unauthenticated or unpermitted socket. Rejecting after the upgrade rather
than before it is deliberate: a pre-accept close is delivered as a bare HTTP
rejection followed by an immediate TCP close, which dart:io and other clients --
especially across an ``adb reverse`` tunnel -- report as "connection closed
before full header was received", an opaque failure indistinguishable from a
crash. An accepted socket can always say *why* it is closing.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from app.api.dependencies import (
    get_conversation_service,
    get_database,
    get_model_gateway,
    get_token_verifier,
)
from app.api.middleware import BETA_PAUSED_CODE, BETA_PAUSED_MESSAGE
from app.auth.errors import InvalidCredentialsError, SigningKeyUnavailableError
from app.auth.tokens import extract_bearer_token
from app.brain.events import BrainEvent
from app.common.config import get_settings
from app.conversation.calendar_read import MAX_ENTRIES
from app.conversation.errors import ConversationNotFoundError
from app.conversation.local_time import LocalClock
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter
from app.usage.limits import UsageLimiter, UserUsage
from app.voice.contracts import (
    MAX_AUDIO_FRAME_BYTES,
    AudioChunk,
    VoiceEvent,
    VoiceEventType,
    VoiceState,
)
from app.voice.interpreter import (
    ExchangeLog,
    InterpreterTurn,
    TranslationGateway,
    hints_from_request,
    language_hints,
    parse_settings,
)
from app.voice.interpreter_save import (
    DatabaseTranscriptSaver,
    TranscriptSaver,
    conversation_title,
)
from app.voice.session import VoiceSession, VoiceSessionConfig
from app.voice.stt import STTProvider
from app.voice.tts import NullTTSProvider, TTSProvider
from app.voice.turn import VoiceTurn

router = APIRouter(tags=["voice"])

logger = logging.getLogger("pulse-api")

#: Close codes. 1008 is "policy violation", which is what an unauthenticated or
#: unpermitted upgrade attempt is.
CLOSE_UNAUTHENTICATED = status.WS_1008_POLICY_VIOLATION
CLOSE_PERMISSION_DENIED = status.WS_1008_POLICY_VIOLATION
CLOSE_UNAVAILABLE = status.WS_1011_INTERNAL_ERROR
#: 1013, "try again later": the beta is paused, nothing is wrong with the caller.
CLOSE_BETA_PAUSED = status.WS_1013_TRY_AGAIN_LATER


def encode_event(event: VoiceEvent) -> str:
    """Render a voice event as a JSON text frame.

    ``ensure_ascii=False`` so Hungarian and the other non-ASCII canonical
    languages travel as themselves rather than as escape sequences.
    """
    return json.dumps(
        {"type": event.type.value, "session_id": event.session_id, **event.payload},
        separators=(",", ":"),
        ensure_ascii=False,
    )


async def _resolve_identity(websocket: WebSocket) -> UUID | None:
    """Verify the caller before accepting the socket.

    The token arrives in a query parameter because browsers cannot set headers
    on a WebSocket handshake. That is a real exposure — query strings reach
    access logs — so a native client should prefer the ``Authorization``
    header, which is checked first.
    """
    header = websocket.headers.get("authorization")
    token = websocket.query_params.get("access_token")

    try:
        raw = extract_bearer_token(header) if header else token
        if not raw:
            return None
        identity = await get_token_verifier(websocket).verify(raw)  # type: ignore[arg-type]
    except (InvalidCredentialsError, SigningKeyUnavailableError):
        return None
    return identity.user_id


@router.websocket("/v1/voice/session")
async def voice_session(websocket: WebSocket) -> None:
    """Open a realtime voice session.

    The socket is accepted first, then the caller is authenticated and checked
    for the microphone permission. No audio is read and no work is done until
    both checks pass, so accepting first exposes nothing; on failure the client
    is told why with an ``error`` frame and a close code. See the module
    docstring for why rejecting after the upgrade is more robust than before it.
    """
    logger.info("voice.handshake: connection received")
    await websocket.accept()

    if get_settings().beta_paused:
        # Before the token is even looked at: a paused beta does no work for
        # anyone. The middleware cannot do this, it never sees a WebSocket.
        logger.info("voice.handshake: rejected -- beta is paused")
        await _reject(
            websocket,
            close_code=CLOSE_BETA_PAUSED,
            code=BETA_PAUSED_CODE,
            message=BETA_PAUSED_MESSAGE,
        )
        return

    try:
        user_id = await _resolve_identity(websocket)
        if user_id is None:
            logger.info("voice.handshake: rejected -- not authenticated")
            await _reject(
                websocket,
                close_code=CLOSE_UNAUTHENTICATED,
                code="UNAUTHENTICATED",
                message="Your session has expired. Sign in again to use voice.",
            )
            return

        database = get_database(websocket)  # type: ignore[arg-type]
        async with database.authenticated_session(user_id) as session:
            decision = await PermissionCenter(session).check(Capability.MICROPHONE)

        if not decision.allowed:
            logger.info(
                "voice.handshake: rejected -- microphone permission is %s",
                decision.reason.value,
            )
            await _reject(
                websocket,
                close_code=CLOSE_PERMISSION_DENIED,
                code="PERMISSION_DENIED",
                message=("Pulse needs microphone permission. Enable it in the Permission Center."),
            )
            return

        provider: STTProvider | None = getattr(websocket.app.state, "stt_provider", None)
        if provider is None:
            logger.warning("voice.handshake: rejected -- no STT provider configured")
            await _reject(
                websocket,
                close_code=CLOSE_UNAVAILABLE,
                code="UNAVAILABLE",
                message="Voice is not available right now.",
            )
            return
    except Exception:
        # No credential is logged: the traceback carries the failing operation
        # (a database error, say), never the caller's token.
        logger.exception("voice.handshake: unexpected error during setup")
        await _reject(
            websocket,
            close_code=CLOSE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Voice is temporarily unavailable.",
        )
        return

    logger.info("voice.session: accepted; streaming")

    conversations = get_conversation_service(websocket)  # type: ignore[arg-type]
    tts: TTSProvider = getattr(websocket.app.state, "tts_provider", None) or NullTTSProvider()
    # The phone says what time it is where it is, once, when it connects; the
    # clock keeps that moving so "tomorrow" means the right day however long the
    # session runs. An unusable report leaves the turns without a local time.
    usage = UsageLimiter(database, get_settings()).for_user(user_id)
    turn = VoiceTurn(
        conversations,
        tts,
        user_id,
        local_clock=LocalClock.from_report(websocket.query_params.get("local_time")),
        usage=usage,
        # Asked for by the phone when it connects; anything but "1" is off.
        car_mode=websocket.query_params.get("car_mode") == "1",
    )
    voice = VoiceSession(provider, user_id, VoiceSessionConfig(), turn=turn)
    modes = _Modes(
        assistant=turn,
        tts=tts,
        gateway=get_model_gateway(websocket),  # type: ignore[arg-type]
        user_id=user_id,
        saver=getattr(websocket.app.state, "transcript_saver", None)
        or DatabaseTranscriptSaver(database),
        usage=usage,
    )
    # The recogniser is told what to expect only when it connects, and the
    # interpreter's own settings arrive after that. So the client names the two
    # languages in the address as well; they only make a hint when both are
    # usable, and ``_recogniser_hints`` follows the settings from then on.
    modes.startup_hints = hints_from_request(
        websocket.query_params.get("self_language"),
        websocket.query_params.get("partner_language"),
    )
    voice.use_language_hints(lambda: _recogniser_hints(modes))

    try:
        async for item in voice.listen(_audio_frames(websocket, voice, modes)):
            await _send(websocket, item)
    except WebSocketDisconnect:
        # The user closed the connection. Not an error.
        voice.interrupt()
    finally:
        # ``close`` sets the cancellation flag, which unwinds the answering
        # generator and, through its ``finally``, the provider sockets it
        # holds. Nothing here owns a database session: the conversation
        # pipeline opens and returns its own, per step.
        closing = voice.close()
        try:
            await websocket.send_text(encode_event(closing))
            await websocket.close()
        except (RuntimeError, WebSocketDisconnect):
            # Socket already gone; nothing to report to.
            pass


async def _reject(websocket: WebSocket, *, close_code: int, code: str, message: str) -> None:
    """Tell an accepted socket why it cannot proceed, then close it.

    Sends one ``error`` frame -- the same shape the client already handles for
    a mid-session failure -- so a rejected caller sees a concrete reason instead
    of an opaque dropped connection, then closes with a policy code. Swallows a
    close race: the socket may already be gone, and that must not mask the
    reason we are here.
    """
    try:
        await websocket.send_text(
            json.dumps(
                {"type": "error", "code": code, "message": message},
                separators=(",", ":"),
                ensure_ascii=False,
            )
        )
        await websocket.close(code=close_code)
    except (RuntimeError, WebSocketDisconnect):
        pass


async def _send(websocket: WebSocket, item: object) -> None:
    """Write one item in the frame type its kind calls for."""
    if isinstance(item, AudioChunk):
        await websocket.send_bytes(item.data)
    elif isinstance(item, BrainEvent):
        await websocket.send_text(encode_brain_event_frame(item))
    else:
        await websocket.send_text(encode_event(item))  # type: ignore[arg-type]


def encode_brain_event_frame(event: BrainEvent) -> str:
    """Render a Brain event as a JSON text frame.

    The same payload the SSE transport sends, with the event name inside the
    object rather than in an ``event:`` line -- a WebSocket frame has no
    envelope to put it in, and a client switching on ``type`` then reads voice
    and Brain events the same way.
    """
    return json.dumps(
        {"type": event.type.value, "trace_id": event.trace_id, **event.payload},
        separators=(",", ":"),
        ensure_ascii=False,
    )


@dataclass(slots=True)
class _Modes:
    """The two answering halves a session can switch between."""

    assistant: VoiceTurn
    tts: TTSProvider
    gateway: TranslationGateway
    user_id: UUID
    saver: TranscriptSaver
    interpreter: InterpreterTurn | None = None
    startup_hints: tuple[str, ...] = ()
    """The languages named in the connection address, until a mode is chosen."""
    log: ExchangeLog = field(default_factory=ExchangeLog)
    """Outlives the interpreter: switching modes and back loses nothing."""
    usage: UserUsage | None = None
    """The caller's daily allowance; shared by both halves of a session."""


#: The fields of a ``config`` frame that belong to interpreter mode.
_INTERPRETER_FIELDS = ("self_language", "partner_language", "speak")


async def _audio_frames(
    websocket: WebSocket, voice: VoiceSession, modes: _Modes
) -> AsyncIterator[AudioChunk]:
    """Yield inbound audio, handling control frames in line.

    Control messages share the socket so an interrupt cannot be queued behind
    buffered audio — the one message that must arrive immediately.
    """
    sequence = 0
    while True:
        try:
            message = await websocket.receive()
        except WebSocketDisconnect:
            return

        if message.get("type") == "websocket.disconnect":
            return

        payload = message.get("bytes")
        if payload is not None:
            if len(payload) > MAX_AUDIO_FRAME_BYTES:
                # Refuse rather than buffer: an oversized frame is a
                # misconfigured or hostile client.
                await websocket.send_text(
                    encode_event(
                        VoiceEvent(
                            VoiceEventType.VOICE_ERROR,
                            str(voice.session_id),
                            {"reason": "INVALID_AUDIO", "retrying": False},
                        )
                    )
                )
                return
            yield AudioChunk(data=payload, sequence=sequence)
            sequence += 1
            continue

        text = message.get("text")
        if text is None:
            continue

        try:
            control = json.loads(text)
        except ValueError:
            continue
        if not isinstance(control, dict):
            continue

        action = control.get("type")
        if action == "config":
            await _configure(websocket, voice, modes, control)
            continue
        if action == "save":
            await _save(websocket, voice, modes)
            continue
        if action == "device_result":
            await _device_result(websocket, voice, modes, control)
            continue
        if action == "interrupt":
            voice.interrupt()
            return
        if action == "close":
            return


async def _configure(
    websocket: WebSocket, voice: VoiceSession, modes: _Modes, control: dict[str, Any]
) -> None:
    """Apply a client ``config`` frame.

    Two independent parts: the conversation to speak into, and the mode. The
    conversation id is checked against the database under the caller's own
    row level security, so an id belonging to someone else is not found rather
    than adopted -- a client-supplied identifier is a request, never an
    authorisation. The mode fields are validated whole before any is applied.
    """
    requested = control.get("conversation_id")
    if requested is not None:
        try:
            await modes.assistant.use_conversation(UUID(str(requested)))
        except (ValueError, ConversationNotFoundError):
            await _voice_error(websocket, voice, "NOT_FOUND")

    mode = control.get("mode")
    if mode == "assistant":
        modes.interpreter = None
        modes.startup_hints = ()
        voice.use_turn(modes.assistant)
        await _send_voice_event(websocket, voice, VoiceEventType.MODE_CHANGED, mode="assistant")
        return
    if mode is not None and mode != "interpreter":
        await _voice_error(websocket, voice, "INVALID_CONFIG")
        return
    if mode is None and (
        modes.interpreter is None or not any(key in control for key in _INTERPRETER_FIELDS)
    ):
        return

    current = modes.interpreter.settings if modes.interpreter is not None else None
    try:
        settings = parse_settings(control, current)
    except ValueError:
        await _voice_error(websocket, voice, "INVALID_CONFIG")
        return

    if modes.interpreter is None:
        modes.interpreter = InterpreterTurn(
            modes.gateway,
            modes.tts,
            settings,
            session_id=str(voice.session_id),
            log=modes.log,
            usage=modes.usage,
        )
        voice.use_turn(modes.interpreter)
    else:
        modes.interpreter.configure(settings)
    await _send_voice_event(
        websocket,
        voice,
        VoiceEventType.MODE_CHANGED,
        mode="interpreter",
        self_language=settings.self_language,
        partner_language=settings.partner_language,
        speak=settings.speak,
    )


def _recogniser_hints(modes: _Modes) -> tuple[str, ...]:
    """The languages the recogniser should expect right now."""
    if modes.interpreter is not None:
        return language_hints(modes.interpreter.settings)
    return modes.startup_hints


async def _save(websocket: WebSocket, voice: VoiceSession, modes: _Modes) -> None:
    """Keep the interpreted conversation so far, because the person asked.

    The only place interpreted words reach the database, and only on this
    explicit request. A refusal or a failure leaves the log untouched, so the
    request can simply be made again; the failure's detail goes to the log,
    never to the socket.
    """
    interpreter = modes.interpreter
    if interpreter is None:
        await _voice_error(websocket, voice, "NOT_INTERPRETING")
        return
    batch = modes.log.batch()
    if not batch.exchanges:
        await _voice_error(websocket, voice, "NOTHING_TO_SAVE")
        return

    try:
        conversation_id = await modes.saver.save(
            modes.user_id, conversation_title(interpreter.settings), batch
        )
    except Exception:
        logger.exception("voice.interpreter: saving the conversation failed")
        await _voice_error(websocket, voice, "SAVE_FAILED")
        return

    modes.log.commit(batch, conversation_id)
    await _send_voice_event(
        websocket,
        voice,
        VoiceEventType.INTERPRETATION_SAVED,
        conversation_id=str(conversation_id),
        saved=len(batch.exchanges),
        omitted=batch.omitted,
    )


#: The longest ``query_id`` a result may carry. The server's own are 32 hex
#: characters; anything longer is not one of them.
_MAX_QUERY_ID_LENGTH = 64


async def _device_result(
    websocket: WebSocket, voice: VoiceSession, modes: _Modes, control: dict[str, Any]
) -> None:
    """Answer a calendar question from what the phone read -- the second half.

    The reply is sent as an ordinary turn would be: the session moves to
    ``PROCESSING``, the text and audio follow, and it returns to ``LISTENING``,
    which is what lets the client play the answer and reopen the microphone.
    Nothing here is stored; see :meth:`VoiceTurn.respond_to_device_result`.

    Only while the session is ``LISTENING``: a result that arrives mid-answer is
    dropped rather than interleaved with audio already going out.
    """
    query_id = control.get("query_id")
    result_status = control.get("status")
    raw_entries = control.get("entries")
    if (
        not isinstance(query_id, str)
        or not 0 < len(query_id) <= _MAX_QUERY_ID_LENGTH
        or not isinstance(result_status, str)
    ):
        return
    if voice.state is not VoiceState.LISTENING:
        logger.info("voice.calendar: result dropped -- session is %s", voice.state.value)
        return
    entries = (
        tuple(item for item in raw_entries[:MAX_ENTRIES] if isinstance(item, dict))
        if isinstance(raw_entries, list)
        else ()
    )
    language, _ = voice.output_language()

    voice.transition(VoiceState.PROCESSING)
    await _send(websocket, voice.state_event())
    try:
        async with contextlib.aclosing(
            modes.assistant.respond_to_device_result(
                query_id=query_id,
                status=result_status,
                entries=entries,
                language=language,
            )
        ) as answer:
            async for item in answer:
                if isinstance(item, AudioChunk) and voice.state is not VoiceState.SPEAKING:
                    voice.transition(VoiceState.SPEAKING)
                    await _send(websocket, voice.state_event())
                await _send(websocket, item)
    finally:
        if voice.state in (VoiceState.PROCESSING, VoiceState.SPEAKING):
            voice.transition(VoiceState.LISTENING)
    await _send(websocket, voice.state_event())


async def _voice_error(websocket: WebSocket, voice: VoiceSession, reason: str) -> None:
    await _send_voice_event(
        websocket, voice, VoiceEventType.VOICE_ERROR, reason=reason, retrying=False
    )


async def _send_voice_event(
    websocket: WebSocket, voice: VoiceSession, event_type: VoiceEventType, **payload: object
) -> None:
    await websocket.send_text(encode_event(VoiceEvent(event_type, str(voice.session_id), payload)))


__all__ = [
    "encode_brain_event_frame",
    "encode_event",
    "router",
    "voice_session",
]
