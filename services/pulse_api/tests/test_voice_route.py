"""Voice WebSocket route tests (TASK 09).

The server/client boundary: the socket is accepted first, then authentication
and permission are resolved. A caller that fails either receives a structured
``error`` frame and a close code -- never a pre-accept drop, which clients
report as an opaque "connection closed before full header was received".
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from collections.abc import Iterator
from uuid import UUID, uuid4

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import dependencies
from app.api.routes.voice import encode_event
from app.main import create_app
from app.permissions.capabilities import (
    Capability,
    PermissionState,
    evaluate,
)
from app.voice.contracts import Transcript, TranscriptKind, VoiceEvent, VoiceEventType
from app.voice.stt import MockSTTProvider

USER = UUID("11111111-1111-4111-8111-111111111111")


class FakeSession:
    user_id = USER

    def __init__(self, granted: bool) -> None:
        self.granted = granted

    async def fetchval(self, query: str, *args: object) -> object:
        return PermissionState.ALWAYS.value if self.granted else None


class FakeDatabase:
    def __init__(self, granted: bool) -> None:
        self.granted = granted

    def authenticated_session(self, user_id: UUID):  # type: ignore[no-untyped-def]
        granted = self.granted

        class Ctx:
            async def __aenter__(self):  # type: ignore[no-untyped-def]
                return FakeSession(granted)

            async def __aexit__(self, *args: object) -> None:
                return None

        return Ctx()


def _install_fakes(app: FastAPI, *, granted: bool, authenticated: bool) -> None:
    """Point the app at offline fakes.

    Must run **after** the lifespan has started. `lifespan` assigns
    `app.state.verifier`, `.database` and `.stt_provider` unconditionally, so
    anything installed before `TestClient.__enter__` is overwritten by the real
    objects -- the real verifier then rejects the test token and the route
    closes with 1008 before `accept()`, which is what these tests were seeing.
    """

    class Verifier:
        async def verify(self, token: str):  # type: ignore[no-untyped-def]
            from app.auth.errors import InvalidCredentialsError
            from app.auth.tokens import VerifiedIdentity

            if not authenticated:
                raise InvalidCredentialsError("no")
            return VerifiedIdentity(
                user_id=USER, session_id=None, issued_at=None, expires_at=None
            )

    app.state.verifier = Verifier()
    app.state.database = FakeDatabase(granted)
    app.state.stt_provider = MockSTTProvider()


def app_with(*, granted: bool = True, authenticated: bool = True) -> FastAPI:
    """Kept for tests that only inspect the app without opening a client."""
    app = create_app()
    _install_fakes(app, granted=granted, authenticated=authenticated)
    return app


@contextmanager
def client_for(
    *, granted: bool = True, authenticated: bool = True
) -> Iterator[TestClient]:
    """A client whose fakes survive startup.

    Entering `TestClient` runs the lifespan; the fakes are installed after that
    and before the first request, so the route resolves identity through the
    test verifier and reaches `websocket.accept()`.
    """
    with TestClient(create_app()) as client:
        _install_fakes(
            client.app,  # type: ignore[arg-type]
            granted=granted,
            authenticated=authenticated,
        )
        yield client


@pytest.fixture
def granted_app() -> Iterator[FastAPI]:
    yield app_with(granted=True)


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------
def test_events_encode_as_json_text_frames() -> None:
    frame = encode_event(
        VoiceEvent(VoiceEventType.TRANSCRIPT_FINAL, "s1", {"text": "hello"})
    )
    body = json.loads(frame)

    assert body == {"type": "transcript_final", "session_id": "s1", "text": "hello"}


def test_hungarian_is_not_escaped_in_a_frame() -> None:
    """Escaping would bloat every Hungarian frame in a voice-first product."""
    frame = encode_event(
        VoiceEvent(
            VoiceEventType.TRANSCRIPT_FINAL,
            "s1",
            {"text": "Hány percet játszott Szoboszlai?"},
        )
    )

    assert "Szoboszlai" in frame
    assert "játszott" in frame
    assert "\\u" not in frame


# ---------------------------------------------------------------------------
# The boundary
# ---------------------------------------------------------------------------
def test_an_unauthenticated_socket_is_accepted_then_told_why() -> None:
    """The upgrade must complete so the client gets a reason, not a bare drop.

    Regression guard: closing *before* ``accept()`` reaches dart:io (and, over
    an adb-reverse tunnel, other clients) as "connection closed before full
    header was received" -- indistinguishable from a crash. The handshake must
    accept first and send a typed ``error`` frame instead.
    """
    with client_for(authenticated=False) as client:
        with client.websocket_connect(
            "/v1/voice/session?access_token=bad"
        ) as socket:
            event = json.loads(socket.receive_text())

    assert event["type"] == "error"
    assert event["code"] == "UNAUTHENTICATED"
    assert event["message"]


def test_a_missing_microphone_permission_is_reported_after_acceptance() -> None:
    """A denied microphone is a reason the client can show, not a dropped socket."""
    with client_for(granted=False) as client:
        with client.websocket_connect(
            "/v1/voice/session?access_token=good"
        ) as socket:
            event = json.loads(socket.receive_text())

    assert event["type"] == "error"
    assert event["code"] == "PERMISSION_DENIED"
    assert event["message"]


def test_a_permitted_session_opens_and_streams() -> None:
    with client_for(granted=True) as client:
        with client.websocket_connect(
            "/v1/voice/session?access_token=good"
        ) as socket:
            first = json.loads(socket.receive_text())
            assert first["type"] == "session_started"

            socket.send_bytes(b"\x00\x01" * 160)
            types = []
            for _ in range(6):
                message = json.loads(socket.receive_text())
                types.append(message["type"])
                if message["type"] == "transcript_final":
                    break

    assert "transcript_final" in types


def test_an_interrupt_control_frame_stops_the_session() -> None:
    with client_for(granted=True) as client:
        with client.websocket_connect(
            "/v1/voice/session?access_token=good"
        ) as socket:
            socket.receive_text()
            socket.send_text(json.dumps({"type": "interrupt"}))
            messages = []
            for _ in range(6):
                try:
                    messages.append(json.loads(socket.receive_text()))
                except Exception:
                    break

    assert any(m["type"] == "session_closed" for m in messages)


# ---------------------------------------------------------------------------
# No credentials reach the client
# ---------------------------------------------------------------------------
def test_no_provider_credential_is_ever_sent_to_the_client() -> None:
    """The whole reason audio detours through Pulse rather than going direct."""
    import inspect

    from app.api.routes import voice

    source = inspect.getsource(voice)

    for token in ("api_key", "API_KEY", "x-api-key", "ANTHROPIC", "ELEVENLABS"):
        assert token not in source


def test_the_permission_checked_is_microphone() -> None:
    import inspect

    from app.api.routes import voice

    assert "Capability.MICROPHONE" in inspect.getsource(voice)


def test_a_denied_permission_decision_is_not_allowed() -> None:
    assert evaluate(Capability.MICROPHONE, None).allowed is False
    assert evaluate(Capability.MICROPHONE, PermissionState.PAUSED).allowed is False
    assert evaluate(Capability.MICROPHONE, PermissionState.ALWAYS).allowed is True


# ---------------------------------------------------------------------------
# No audio persistence
# ---------------------------------------------------------------------------
def test_nothing_in_the_voice_package_writes_audio() -> None:
    """Blueprint §13.3: no continuous recording without a documented mode."""
    import pathlib

    voice_dir = pathlib.Path(dependencies.__file__).resolve().parents[1] / "voice"

    # Substrings, except for `open(` -- as a bare substring it also matches the
    # adapter's own `_open()` helper and any `.open(` method call, so the check
    # reported the ElevenLabs transport as audio persistence. A word boundary
    # keeps the builtin and rejects the false positives; the boundary is the
    # only thing relaxed, and every other token is unchanged.
    substrings = ("insert into", "write_bytes", "aiofiles", "s3", "upload")
    builtin_open = re.compile(r"(?<![\w.])open\(")

    for path in voice_dir.rglob("*.py"):
        source = path.read_text(encoding="utf-8").lower()
        for token in substrings:
            assert token not in source, f"{path.name} may persist audio ({token})"
        assert not builtin_open.search(source), f"{path.name} may persist audio (open)"


def test_transcripts_carry_text_not_audio() -> None:
    transcript = Transcript(text="Szia", kind=TranscriptKind.FINAL, language="hu")

    assert not hasattr(transcript, "audio")
    assert isinstance(transcript.text, str)
