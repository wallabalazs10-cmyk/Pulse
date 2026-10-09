"""ElevenLabs Flash v2.5 adapter tests (TASK 10).

No network. A fake WebSocket replays the documented frames.

**Live provider compatibility is not verified here.** These assert the adapter
speaks the protocol as documented.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from app.common.config import Settings
from app.voice.contracts import VoiceUnavailableReason
from app.voice.errors import VoiceUnavailableError
from app.voice.providers.elevenlabs_tts import (
    CLOSE_TEXT,
    KEEPALIVE_TEXT,
    ElevenLabsTTSProvider,
)
from pydantic import SecretStr

API_KEY = "el-tts-key-must-never-appear"
VOICE_ID = "voice_abc123"


class FakeSocket:
    def __init__(self, frames: list[dict[str, Any]], *, hang: bool = False) -> None:
        self._frames = list(frames)
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self._hang = hang

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if self._frames:
            return json.dumps(self._frames.pop(0))
        if self._hang:
            await asyncio.sleep(3600)
        from websockets.exceptions import ConnectionClosedOK

        raise ConnectionClosedOK(None, None)

    async def close(self) -> None:
        self.closed = True


def settings_for(*, key: str = API_KEY, voice: str = VOICE_ID) -> Settings:
    return Settings(
        _env_file=None,
        voice_tts_api_key=SecretStr(key) if key else None,
        voice_tts_voice_id=voice,
        voice_connect_timeout_seconds=1.0,
        voice_idle_timeout_seconds=1.0,
    )


def provider_with(
    socket: FakeSocket, **kwargs: Any
) -> tuple[ElevenLabsTTSProvider, dict[str, Any]]:
    captured: dict[str, Any] = {}

    async def connect(url: str, **connect_kwargs: Any) -> FakeSocket:
        captured["url"] = url
        captured["headers"] = connect_kwargs.get("additional_headers", {})
        return socket

    return ElevenLabsTTSProvider(settings_for(**kwargs), connect=connect), captured


def audio_frame(payload: bytes, *, final: bool = False) -> dict[str, Any]:
    return {"audio": base64.b64encode(payload).decode("ascii"), "isFinal": final}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
async def test_missing_credential_reports_not_configured() -> None:
    provider = ElevenLabsTTSProvider(settings_for(key=""))

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.synthesize("hello", "en"):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.NOT_CONFIGURED


async def test_missing_voice_id_reports_not_configured() -> None:
    """No invented default: a made-up voice fails confusingly at the provider."""
    provider = ElevenLabsTTSProvider(settings_for(voice=""))

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.synthesize("hello", "en"):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.NOT_CONFIGURED


def test_capabilities_report_flash_and_the_canonical_languages() -> None:
    capabilities = ElevenLabsTTSProvider(settings_for()).capabilities()

    assert capabilities.model_id == "eleven_flash_v2_5"
    assert capabilities.supports_streaming is True
    assert {"hu", "sk", "uk", "cs"} <= capabilities.languages


# ---------------------------------------------------------------------------
# Handshake and framing
# ---------------------------------------------------------------------------
async def test_the_endpoint_carries_the_voice_and_flash_model() -> None:
    socket = FakeSocket([audio_frame(b"pcm", final=True)])
    provider, captured = provider_with(socket)

    async for _ in provider.synthesize("hello", "en"):
        pass

    assert f"/v1/text-to-speech/{VOICE_ID}/stream-input" in captured["url"]
    assert "model_id=eleven_flash_v2_5" in captured["url"]


async def test_hungarian_uses_the_flash_model() -> None:
    """Multilingual v2 lacks Hungarian; this is the concrete reason for Flash."""
    socket = FakeSocket([audio_frame(b"pcm", final=True)])
    provider, captured = provider_with(socket)

    async for _ in provider.synthesize("Szia!", "hu"):
        pass

    assert "model_id=eleven_flash_v2_5" in captured["url"]


async def test_the_credential_is_not_in_the_url() -> None:
    socket = FakeSocket([audio_frame(b"pcm", final=True)])
    provider, captured = provider_with(socket)

    async for _ in provider.synthesize("hello", "en"):
        pass

    assert API_KEY not in captured["url"]
    assert captured["headers"]["xi-api-key"] == API_KEY


async def test_the_documented_open_text_close_sequence_is_used() -> None:
    socket = FakeSocket([audio_frame(b"pcm", final=True)])
    provider, _ = provider_with(socket)

    async for _ in provider.synthesize("hello", "en"):
        pass

    assert socket.sent[0]["text"] == KEEPALIVE_TEXT
    assert "voice_settings" in socket.sent[0]
    assert "hello" in socket.sent[1]["text"]
    assert socket.sent[-1]["text"] == CLOSE_TEXT


# ---------------------------------------------------------------------------
# Audio translation
# ---------------------------------------------------------------------------
async def test_audio_frames_are_decoded_in_order() -> None:
    socket = FakeSocket(
        [audio_frame(b"one"), audio_frame(b"two"), audio_frame(b"three", final=True)]
    )
    provider, _ = provider_with(socket)

    chunks = [chunk async for chunk in provider.synthesize("hello", "en")]

    assert b"".join(chunks) == b"onetwothree"


async def test_the_stream_ends_on_the_final_flag() -> None:
    socket = FakeSocket([audio_frame(b"a", final=True), audio_frame(b"never")])
    provider, _ = provider_with(socket)

    chunks = [chunk async for chunk in provider.synthesize("hello", "en")]

    assert chunks == [b"a"]


async def test_frames_without_audio_are_skipped() -> None:
    socket = FakeSocket([{"isFinal": False}, audio_frame(b"a", final=True)])
    provider, _ = provider_with(socket)

    chunks = [chunk async for chunk in provider.synthesize("hello", "en")]

    assert chunks == [b"a"]


# ---------------------------------------------------------------------------
# Language gating
# ---------------------------------------------------------------------------
async def test_an_unspeakable_language_is_refused_before_connecting() -> None:
    """Never silence at the end of a working turn."""
    socket = FakeSocket([])
    provider, captured = provider_with(socket)

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.synthesize("hello", "zz"):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.LANGUAGE_UNSUPPORTED
    assert "url" not in captured


@pytest.mark.parametrize("language", ["hu", "sk", "uk", "cs", "en", "ro", "tr"])
async def test_every_canonical_language_is_accepted(language: str) -> None:
    socket = FakeSocket([audio_frame(b"pcm", final=True)])
    provider, _ = provider_with(socket)

    chunks = [chunk async for chunk in provider.synthesize("test", language)]

    assert chunks == [b"pcm"]


async def test_empty_text_opens_no_socket() -> None:
    socket = FakeSocket([])
    provider, captured = provider_with(socket)

    chunks = [chunk async for chunk in provider.synthesize("   ", "en")]

    assert chunks == []
    assert "url" not in captured


# ---------------------------------------------------------------------------
# Interruption and failures
# ---------------------------------------------------------------------------
async def test_interruption_closes_the_socket_immediately() -> None:
    """Voice Spec §3: the rest of the audio must never arrive."""
    socket = FakeSocket([audio_frame(b"first")], hang=True)
    provider, _ = provider_with(socket)

    stream = provider.synthesize("a long reply", "en")
    first = await anext(stream)
    await cast(AsyncGenerator[bytes, None], stream).aclose()

    assert first == b"first"
    assert socket.closed is True


async def test_a_provider_error_frame_raises() -> None:
    socket = FakeSocket([{"error": "something went wrong"}])
    provider, _ = provider_with(socket)

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.synthesize("hello", "en"):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.PROVIDER_ERROR


async def test_an_error_frame_never_echoes_the_credential() -> None:
    socket = FakeSocket([{"error": API_KEY}])
    provider, _ = provider_with(socket)

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.synthesize("hello", "en"):
            pass

    assert API_KEY not in str(excinfo.value)


async def test_the_socket_is_closed_on_a_clean_finish() -> None:
    socket = FakeSocket([audio_frame(b"a", final=True)])
    provider, _ = provider_with(socket)

    async for _ in provider.synthesize("hello", "en"):
        pass

    assert socket.closed is True


async def test_health_is_false_without_configuration() -> None:
    assert await ElevenLabsTTSProvider(settings_for(key="")).health() is False
