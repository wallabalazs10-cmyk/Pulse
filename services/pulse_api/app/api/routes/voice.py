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
    server → client   text frames    = voice events, JSON

Authentication happens before the socket is accepted. An unauthenticated or
unpermitted caller is closed with a policy code rather than being upgraded and
then told no — accepting a socket implies a right to speak into it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from app.api.dependencies import get_database, get_token_verifier
from app.auth.errors import InvalidCredentialsError, SigningKeyUnavailableError
from app.auth.tokens import extract_bearer_token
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
    voice = VoiceSession(provider, user_id, VoiceSessionConfig())

    try:
        async for event in voice.listen(_audio_frames(websocket, voice)):
            await websocket.send_text(encode_event(event))
    except WebSocketDisconnect:
        # The user closed the connection. Not an error.
        voice.interrupt()
    finally:
        closing = voice.close()
        try:
            await websocket.send_text(encode_event(closing))
            await websocket.close()
        except (RuntimeError, WebSocketDisconnect):
            # Socket already gone; nothing to report to.
            pass


async def _audio_frames(
    websocket: WebSocket, voice: VoiceSession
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
        if action == "interrupt":
            voice.interrupt()
            return
        if action == "close":
            return


__all__ = ["encode_event", "router", "voice_session"]
