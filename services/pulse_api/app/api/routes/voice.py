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
                      text frames    = {"type": "interrupt" | "close" | "config"}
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

Authentication happens before the socket is accepted. An unauthenticated or
unpermitted caller is closed with a policy code rather than being upgraded and
then told no — accepting a socket implies a right to speak into it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from app.api.dependencies import (
    get_conversation_service,
    get_database,
    get_token_verifier,
)
from app.auth.errors import InvalidCredentialsError, SigningKeyUnavailableError
from app.auth.tokens import extract_bearer_token
from app.brain.events import BrainEvent
from app.conversation.errors import ConversationNotFoundError
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter
from app.voice.contracts import (
    MAX_AUDIO_FRAME_BYTES,
    AudioChunk,
    VoiceEvent,
    VoiceEventType,
)
from app.voice.session import VoiceSession, VoiceSessionConfig
from app.voice.stt import STTProvider
from app.voice.tts import NullTTSProvider, TTSProvider
from app.voice.turn import VoiceTurn

router = APIRouter(tags=["voice"])

#: Close codes. 1008 is "policy violation", which is what an unauthenticated or
#: unpermitted upgrade attempt is.
CLOSE_UNAUTHENTICATED = status.WS_1008_POLICY_VIOLATION
CLOSE_PERMISSION_DENIED = status.WS_1008_POLICY_VIOLATION
CLOSE_UNAVAILABLE = status.WS_1011_INTERNAL_ERROR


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

    Order matters: identity, then permission, then accept. A socket that has
    been accepted is a socket the user reasonably believes is listening.
    """
    user_id = await _resolve_identity(websocket)
    if user_id is None:
        await websocket.close(code=CLOSE_UNAUTHENTICATED, reason="Not authenticated.")
        return

    database = get_database(websocket)  # type: ignore[arg-type]
    async with database.authenticated_session(user_id) as session:
        decision = await PermissionCenter(session).check(Capability.MICROPHONE)

    if not decision.allowed:
        # Refused before the upgrade. Accepting and then refusing would show a
        # listening indicator for a microphone Pulse may not use.
        await websocket.close(
            code=CLOSE_PERMISSION_DENIED,
            reason=f"MICROPHONE permission is {decision.reason.value}.",
        )
        return

    provider: STTProvider | None = getattr(
        websocket.app.state, "stt_provider", None
    )
    if provider is None:
        await websocket.close(
            code=CLOSE_UNAVAILABLE, reason="Voice is not available."
        )
        return

    await websocket.accept()

    conversations = get_conversation_service(websocket)  # type: ignore[arg-type]
    tts: TTSProvider = (
        getattr(websocket.app.state, "tts_provider", None) or NullTTSProvider()
    )
    turn = VoiceTurn(conversations, tts, user_id)
    voice = VoiceSession(provider, user_id, VoiceSessionConfig(), turn=turn)

    try:
        async for item in voice.listen(_audio_frames(websocket, voice, turn)):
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


async def _audio_frames(
    websocket: WebSocket, voice: VoiceSession, turn: VoiceTurn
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
            await _configure(websocket, voice, turn, control)
            continue
        if action == "interrupt":
            voice.interrupt()
            return
        if action == "close":
            return


async def _configure(
    websocket: WebSocket, voice: VoiceSession, turn: VoiceTurn, control: dict
) -> None:
    """Apply a client ``config`` frame.

    The only field that matters today is the conversation to speak into. It is
    checked against the database under the caller's own row level security, so
    an id belonging to someone else is not found rather than adopted -- a
    client-supplied identifier is a request, never an authorisation.
    """
    requested = control.get("conversation_id")
    if requested is None:
        return

    try:
        await turn.use_conversation(UUID(str(requested)))
    except (ValueError, ConversationNotFoundError):
        await websocket.send_text(
            encode_event(
                VoiceEvent(
                    VoiceEventType.VOICE_ERROR,
                    str(voice.session_id),
                    {"reason": "NOT_FOUND", "retrying": False},
                )
            )
        )


__all__ = [
    "encode_brain_event_frame",
    "encode_event",
    "router",
    "voice_session",
]
