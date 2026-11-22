"""ElevenLabs Flash v2.5 adapter tests (TASK 10).

No network. A fake WebSocket replays the documented frames.

**Live provider compatibility is not verified here.** These assert the adapter
speaks the protocol as documented.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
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


# ---------------------------------------------------------------------------
# What each synthesis delivered, for telling a short reply from a lost one
# ---------------------------------------------------------------------------
class ClosingSocket(FakeSocket):
    """Plays its frames, then closes the connection in a chosen way."""

    def __init__(self, frames: list[dict[str, Any]], *, error: Exception) -> None:
        super().__init__(frames)
        self._error = error

    async def recv(self) -> str:
        if self._frames:
            return json.dumps(self._frames.pop(0))
        raise self._error


async def synthesise_logged(
    socket: FakeSocket, caplog: pytest.LogCaptureFixture, text: str = "hello there"
) -> str:
    provider, _ = provider_with(socket)
    with caplog.at_level(logging.INFO, logger="pulse-api"):
        with contextlib.suppress(VoiceUnavailableError):
            async for _ in provider.synthesize(text, "en"):
                pass
    return "\n".join(r.getMessage() for r in caplog.records if "elevenlabs.tts" in r.getMessage())


async def test_a_finished_synthesis_logs_how_much_audio_it_delivered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 3200 bytes of 16 kHz, 16-bit mono audio is 100 ms.
    socket = FakeSocket([audio_frame(b"\x00" * 1600), audio_frame(b"\x00" * 1600, final=True)])

    line = await synthesise_logged(socket, caplog, text="hello there")

    assert "chars=11" in line
    assert "audio_ms=100" in line
    assert "chunks=2" in line
    assert "ended=final" in line
    assert all(r.levelno == logging.INFO for r in caplog.records if "tts: done" in r.getMessage())


async def test_a_close_without_the_final_flag_is_logged_as_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The one way a reply can end short without any error being reported."""
    from websockets.exceptions import ConnectionClosedError
    from websockets.frames import Close

    socket = ClosingSocket(
        [audio_frame(b"\x00" * 3200)], error=ConnectionClosedError(Close(1011, ""), None)
    )

    line = await synthesise_logged(socket, caplog)

    assert "ended=closed" in line
    assert "close_code=1011" in line
    assert "audio_ms=100" in line
    assert any(r.levelno == logging.WARNING for r in caplog.records)


async def test_a_quiet_close_without_the_final_flag_is_told_apart(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from websockets.exceptions import ConnectionClosedOK

    socket = ClosingSocket([audio_frame(b"\x00" * 3200)], error=ConnectionClosedOK(None, None))

    line = await synthesise_logged(socket, caplog)

    assert "ended=closed_ok" in line


async def test_a_synthesiser_that_goes_silent_is_logged_with_what_it_had_sent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    socket = FakeSocket([audio_frame(b"\x00" * 3200)], hang=True)

    line = await synthesise_logged(socket, caplog)

    assert "ended=timeout" in line
    assert "audio_ms=100" in line


async def test_an_error_frame_is_logged_as_the_way_the_synthesis_ended(
    caplog: pytest.LogCaptureFixture,
) -> None:
    line = await synthesise_logged(FakeSocket([{"error": "boom"}]), caplog)

    assert "ended=error_frame" in line
    assert "boom" not in line


async def test_stopping_a_synthesis_early_is_logged_as_abandoned_not_a_fault(
    caplog: pytest.LogCaptureFixture,
) -> None:
    socket = FakeSocket([audio_frame(b"first")], hang=True)
    provider, _ = provider_with(socket)

    with caplog.at_level(logging.INFO, logger="pulse-api"):
        stream = provider.synthesize("a long reply", "en")
        await anext(stream)
        await cast(AsyncGenerator[bytes, None], stream).aclose()

    done = [r for r in caplog.records if "tts: done" in r.getMessage()]
    assert len(done) == 1
    assert "ended=abandoned" in done[0].getMessage()
    assert done[0].levelno == logging.INFO


async def test_the_synthesis_log_carries_no_text_and_no_credential(
    caplog: pytest.LogCaptureFixture,
) -> None:
    spoken_words = "my private sentence"
    socket = FakeSocket([audio_frame(b"\x00" * 3200, final=True)])

    line = await synthesise_logged(socket, caplog, text=spoken_words)

    assert spoken_words not in line
    assert "private" not in line
    assert API_KEY not in caplog.text
    assert VOICE_ID not in caplog.text
