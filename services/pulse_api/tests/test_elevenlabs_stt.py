"""ElevenLabs Scribe v2 Realtime adapter tests (TASK 10).

No network. A fake WebSocket replays the documented message shapes, so the
translation is exercised in both directions against realistic frames.

**Live provider compatibility is not verified by any of this.** These assert
that the adapter speaks the protocol as documented; whether the live service
matches the documentation is PENDING VERIFICATION.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import SecretStr

from app.common.config import Settings
from app.voice.contracts import (
    AudioChunk,
    AudioEncoding,
    AudioFormat,
    TranscriptKind,
    VoiceUnavailableReason,
)
from app.voice.errors import VoiceUnavailableError
from app.voice.providers.elevenlabs_stt import STT_ENDPOINT, ElevenLabsSTTProvider

API_KEY = "el-test-key-must-never-appear-in-output"


class FakeSocket:
    """Replays scripted provider frames and records what was sent."""

    def __init__(self, frames: list[dict[str, Any]], *, close_after: bool = True) -> None:
        self._frames = list(frames)
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self._close_after = close_after

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        """Replay frames, then close the way a real transcriber does.

        A real provider keeps the socket open until the client commits, so the
        close is not signalled until the commit appears in ``sent``. Closing
        immediately made the receive loop exit before the audio pump had been
        scheduled at all, which no real transport does and which left ``sent``
        empty regardless of what the adapter did.
        """
        if self._frames:
            return json.dumps(self._frames.pop(0))
        if self._close_after:
            from websockets.exceptions import ConnectionClosedOK

            # Yield until the pump has finished sending and committed.
            for _ in range(1000):
                if any(m.get("commit") for m in self.sent):
                    break
                await asyncio.sleep(0)
            raise ConnectionClosedOK(None, None)
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def close(self) -> None:
        self.closed = True


def settings_for(*, key: str = API_KEY) -> Settings:
    return Settings(
        _env_file=None,
        voice_stt_api_key=SecretStr(key) if key else None,
        voice_connect_timeout_seconds=1.0,
        voice_idle_timeout_seconds=1.0,
    )


def provider_with(socket: FakeSocket, **kwargs: Any) -> tuple[ElevenLabsSTTProvider, dict]:
    captured: dict[str, Any] = {}

    async def connect(url: str, **connect_kwargs: Any) -> FakeSocket:
        captured["url"] = url
        captured["headers"] = connect_kwargs.get("additional_headers", {})
        return socket

    return ElevenLabsSTTProvider(settings_for(**kwargs), connect=connect), captured


async def audio_stream(*payloads: bytes) -> AsyncIterator[AudioChunk]:
    for index, payload in enumerate(payloads):
        yield AudioChunk(data=payload, sequence=index)


FORMAT = AudioFormat(encoding=AudioEncoding.PCM_S16LE, sample_rate_hz=16_000, channels=1)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
async def test_missing_credential_reports_not_configured() -> None:
    provider = ElevenLabsSTTProvider(settings_for(key=""))

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.transcribe(audio_stream(b"x"), audio_format=FORMAT):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.NOT_CONFIGURED
    assert excinfo.value.unavailability.retryable is False


async def test_health_is_false_without_a_credential() -> None:
    assert await ElevenLabsSTTProvider(settings_for(key="")).health() is False


def test_capabilities_declare_the_documented_features() -> None:
    capabilities = ElevenLabsSTTProvider(settings_for()).capabilities()

    assert capabilities.supports_auto_language_detection is True
    assert capabilities.supports_mid_stream_language_switch is True
    assert capabilities.supports_partial_transcripts is True
    assert capabilities.supports_text_conditioning is True
    assert "hu" in capabilities.languages


# ---------------------------------------------------------------------------
# Handshake
# ---------------------------------------------------------------------------
async def test_the_endpoint_and_model_match_the_documentation() -> None:
    socket = FakeSocket([{"message_type": "session_started"}])
    provider, captured = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass

    assert captured["url"].startswith(STT_ENDPOINT)
    assert "model_id=scribe_v2_realtime" in captured["url"]
    assert "commit_strategy=vad" in captured["url"]


async def test_the_credential_travels_in_a_header_not_the_url() -> None:
    """Query strings end up in proxy logs and error messages."""
    socket = FakeSocket([])
    provider, captured = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass

    assert captured["headers"]["xi-api-key"] == API_KEY
    assert API_KEY not in captured["url"]


async def test_no_language_code_is_sent_when_detecting() -> None:
    """`language_code` omitted means detect -- the default Pulse wants."""
    socket = FakeSocket([])
    provider, captured = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass

    assert "language_code" not in captured["url"]


async def test_a_language_hint_is_forwarded_when_given() -> None:
    socket = FakeSocket([])
    provider, captured = provider_with(socket)

    async for _ in provider.transcribe(
        audio_stream(b"a"), audio_format=FORMAT, language="hu"
    ):
        pass

    assert "language_code=hu" in captured["url"]


# ---------------------------------------------------------------------------
# Audio framing
# ---------------------------------------------------------------------------
async def test_audio_is_sent_as_base64_input_audio_chunks() -> None:
    socket = FakeSocket([])
    provider, _ = provider_with(socket)

    async for _ in provider.transcribe(
        audio_stream(b"first", b"second"), audio_format=FORMAT
    ):
        pass

    chunks = [m for m in socket.sent if m["message_type"] == "input_audio_chunk"]
    assert base64.b64decode(chunks[0]["audio_base_64"]) == b"first"
    assert base64.b64decode(chunks[1]["audio_base_64"]) == b"second"


async def test_the_stream_is_committed_when_audio_ends() -> None:
    socket = FakeSocket([])
    provider, _ = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass

    assert socket.sent[-1]["commit"] is True


async def test_prior_text_rides_only_on_the_first_frame() -> None:
    """The provider rejects previous_text on any later chunk."""
    socket = FakeSocket([])
    provider, _ = provider_with(socket)

    async for _ in provider.transcribe(
        audio_stream(b"a", b"b", b"c"), audio_format=FORMAT, prior_text="earlier words"
    ):
        pass

    carrying = [m for m in socket.sent if "previous_text" in m]
    assert len(carrying) == 1
    assert carrying[0]["previous_text"] == "earlier words"
    assert socket.sent.index(carrying[0]) == 0


async def test_no_prior_text_is_sent_when_there_is_none() -> None:
    socket = FakeSocket([])
    provider, _ = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass

    assert not any("previous_text" in m for m in socket.sent)


async def test_unsupported_audio_is_refused_before_connecting() -> None:
    """Reported, not silently resampled.

    MULAW rather than stereo: the contract accepts μ-law as a valid capture
    format (telephony), but this transcriber does not, so it is the case that
    actually reaches ``transcribe``. A stereo ``AudioFormat`` cannot be built at
    all — see the construction test below — so it could never arrive here.
    """
    socket = FakeSocket([])
    provider, captured = provider_with(socket)
    audio_format = AudioFormat(
        encoding=AudioEncoding.MULAW, sample_rate_hz=8_000, channels=1
    )

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.transcribe(audio_stream(b"a"), audio_format=audio_format):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.INVALID_AUDIO
    # Refused before the handshake: an unusable format must not open a socket.
    assert "url" not in captured


def test_stereo_audio_cannot_be_constructed() -> None:
    """The mono rule is enforced at construction, which is why the provider's
    own channel check is unreachable defence in depth rather than dead code.

    Accepting stereo would mean silently discarding a channel — quiet data loss
    that resurfaces later as unexplained accuracy problems.
    """
    with pytest.raises(ValueError, match="mono"):
        AudioFormat(
            encoding=AudioEncoding.PCM_S16LE, sample_rate_hz=16_000, channels=2
        )


# ---------------------------------------------------------------------------
# Transcript translation
# ---------------------------------------------------------------------------
async def test_partial_and_final_transcripts_are_distinguished() -> None:
    socket = FakeSocket(
        [
            {"message_type": "session_started"},
            {"message_type": "partial_transcript", "text": "hello wor"},
            {"message_type": "final_transcript", "text": "hello world"},
        ]
    )
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert [(t.kind, t.text) for t in results] == [
        (TranscriptKind.PARTIAL, "hello wor"),
        (TranscriptKind.FINAL, "hello world"),
    ]


async def test_committed_transcripts_count_as_final() -> None:
    socket = FakeSocket(
        [{"message_type": "committed_transcript", "text": "hello world"}]
    )
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert results[0].kind is TranscriptKind.FINAL


async def test_session_started_is_not_emitted_as_a_transcript() -> None:
    socket = FakeSocket(
        [
            {
                "message_type": "session_started",
                "session_id": "sess_1",
                "config": {"model_id": "scribe_v2_realtime"},
            }
        ]
    )
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert results == []


async def test_hungarian_is_carried_through_untouched() -> None:
    socket = FakeSocket(
        [
            {
                "message_type": "final_transcript",
                "text": "Szia! Hogy vagy? Őrült jó nap ez.",
                "language_code": "hu",
            }
        ]
    )
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert results[0].text == "Szia! Hogy vagy? Őrült jó nap ez."
    assert results[0].language == "hu"


async def test_a_mid_stream_language_switch_is_reported_per_transcript() -> None:
    """Detection is per utterance; the session is not reset."""
    socket = FakeSocket(
        [
            {"message_type": "final_transcript", "text": "hello", "language_code": "en"},
            {"message_type": "final_transcript", "text": "szia", "language_code": "hu"},
        ]
    )
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert [t.language for t in results] == ["en", "hu"]


async def test_unknown_message_types_are_ignored() -> None:
    """A provider adding a message must not break a running deployment."""
    socket = FakeSocket(
        [
            {"message_type": "something_new", "payload": 1},
            {"message_type": "final_transcript", "text": "ok"},
        ]
    )
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert [t.text for t in results] == ["ok"]


async def test_malformed_frames_are_skipped() -> None:
    class BadSocket(FakeSocket):
        async def recv(self) -> str:
            if self._frames:
                self._frames.pop(0)
                return "{not json"
            from websockets.exceptions import ConnectionClosedOK

            raise ConnectionClosedOK(None, None)

    socket = BadSocket([{"x": 1}])
    provider, _ = provider_with(socket)

    results = [
        t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    ]

    assert results == []


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------
async def test_rate_limiting_is_retryable() -> None:
    socket = FakeSocket(
        [{"message_type": "rate_limited", "error": "You have reached your rate limit."}]
    )
    provider, _ = provider_with(socket)

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.RATE_LIMITED
    assert excinfo.value.unavailability.retryable is True


@pytest.mark.parametrize(
    ("frame", "reason", "retryable"),
    [
        (
            {"message_type": "auth_error", "error": "Invalid API key"},
            VoiceUnavailableReason.NOT_CONFIGURED,
            False,
        ),
        (
            {"message_type": "input_error", "error": "Unsupported audio format"},
            VoiceUnavailableReason.INVALID_AUDIO,
            False,
        ),
        (
            {"message_type": "quota_exceeded", "error": "Quota exceeded"},
            VoiceUnavailableReason.RATE_LIMITED,
            False,
        ),
        (
            {"message_type": "unrecognised_message", "error": "Unknown message"},
            VoiceUnavailableReason.PROVIDER_ERROR,
            False,
        ),
        (
            {"message_type": "error", "error": "Internal error"},
            VoiceUnavailableReason.PROVIDER_ERROR,
            False,
        ),
    ],
)
async def test_documented_provider_errors_are_surfaced_not_swallowed(
    frame: dict[str, Any], reason: VoiceUnavailableReason, retryable: bool
) -> None:
    """Regression guard: an error frame from the provider must end the session
    with a typed reason. Dropping it as an "unknown message" left the session
    waiting for transcripts that could never come, which looked exactly like a
    microphone that heard nothing."""
    socket = FakeSocket([frame])
    provider, _ = provider_with(socket)

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
            pass

    assert excinfo.value.unavailability.reason is reason
    assert excinfo.value.unavailability.retryable is retryable


async def test_a_provider_error_is_logged_without_the_credential(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    import logging

    monkeypatch.setattr(logging.getLogger("pulse-api"), "propagate", True)
    socket = FakeSocket([{"message_type": "auth_error", "error": "Invalid API key"}])
    provider, _ = provider_with(socket)

    with caplog.at_level(logging.WARNING, logger="pulse-api"):
        with pytest.raises(VoiceUnavailableError):
            async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
                pass

    text = " ".join(r.getMessage() for r in caplog.records)
    assert "auth_error" in text
    assert API_KEY not in text


async def test_unknown_message_types_are_logged_not_silent(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Still ignored (a provider may add messages), but never invisibly."""
    import logging

    monkeypatch.setattr(logging.getLogger("pulse-api"), "propagate", True)
    socket = FakeSocket(
        [
            {"message_type": "something_new", "payload": 1},
            {"message_type": "final_transcript", "text": "ok"},
        ]
    )
    provider, _ = provider_with(socket)

    with caplog.at_level(logging.INFO, logger="pulse-api"):
        results = [
            t async for t in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
        ]

    assert [t.text for t in results] == ["ok"]
    assert any("something_new" in r.getMessage() for r in caplog.records)


async def test_the_socket_is_closed_even_on_failure() -> None:
    socket = FakeSocket([{"message_type": "rate_limited", "error": "x"}])
    provider, _ = provider_with(socket)

    with pytest.raises(VoiceUnavailableError):
        async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
            pass

    assert socket.closed is True


async def test_the_socket_is_closed_on_a_clean_finish() -> None:
    socket = FakeSocket([{"message_type": "final_transcript", "text": "ok"}])
    provider, _ = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass

    assert socket.closed is True


async def test_cancellation_tears_the_socket_down() -> None:
    """Interrupting must not leave a provider connection billing away."""
    socket = FakeSocket(
        [{"message_type": "partial_transcript", "text": "a"}], close_after=False
    )
    provider, _ = provider_with(socket)

    stream = provider.transcribe(audio_stream(b"a"), audio_format=FORMAT)
    await anext(stream)
    await stream.aclose()

    assert socket.closed is True


async def test_an_error_message_never_echoes_the_credential() -> None:
    socket = FakeSocket([{"message_type": "rate_limited", "error": API_KEY}])
    provider, _ = provider_with(socket)

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
            pass

    assert API_KEY not in str(excinfo.value)


async def test_a_clean_close_is_not_reported_as_a_lost_connection() -> None:
    """Regression: cleanliness was decided by background task state.

    The receive loop treated any `ConnectionClosed` as a failure unless the
    audio pump had already finished, so a provider that closed normally before
    the pump was scheduled to completion surfaced as CONNECTION_LOST. Whether a
    close is clean is a property of the close, not of task scheduling.
    """
    socket = FakeSocket([{"message_type": "session_started"}])
    provider, _ = provider_with(socket)

    async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
        pass  # completing without raising is the assertion


async def test_an_abnormal_close_is_still_a_lost_connection() -> None:
    """The fix must not swallow genuine drops."""
    from websockets.exceptions import ConnectionClosedError

    class DroppingSocket(FakeSocket):
        async def recv(self) -> str:
            raise ConnectionClosedError(None, None)

    provider, _ = provider_with(DroppingSocket([]))

    with pytest.raises(VoiceUnavailableError) as excinfo:
        async for _ in provider.transcribe(audio_stream(b"a"), audio_format=FORMAT):
            pass

    assert excinfo.value.unavailability.reason is VoiceUnavailableReason.CONNECTION_LOST
