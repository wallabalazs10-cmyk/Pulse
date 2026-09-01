"""Voice provider construction.

The only place a speech provider is chosen by name. Everything else receives an
``STTProvider`` or ``TTSProvider`` and cannot tell which one it holds.

An unknown or unconfigured provider yields the null implementation, which
**raises** on use. It never yields an empty transcript or empty audio: silence
means the user said nothing, and no audio means the reply was wordless. Neither
claim can honestly be made about a provider that was never reached.
"""

from __future__ import annotations

from app.common.config import Settings
from app.voice.contracts import VoiceUnavailableReason
from app.voice.stt import MockSTTProvider, NullSTTProvider, STTProvider
from app.voice.tts import NullTTSProvider, TTSProvider


def build_stt_provider(settings: Settings) -> STTProvider:
    """Construct the speech recogniser.

    ``mock`` is selectable on purpose: it lets the whole voice path be exercised
    locally and in CI without a credential, which is what keeps a fresh
    checkout runnable.
    """
    provider = settings.voice_stt_provider.strip().lower()

    if provider == "elevenlabs":
        from app.voice.providers.elevenlabs_stt import ElevenLabsSTTProvider

        adapter = ElevenLabsSTTProvider(settings)
        if not adapter.is_configured:
            return NullSTTProvider()
        return adapter

    if provider == "mock":
        return MockSTTProvider()

    return NullSTTProvider()


def build_tts_provider(settings: Settings) -> TTSProvider:
    """Construct the speech synthesiser."""
    provider = settings.voice_tts_provider.strip().lower()

    if provider == "elevenlabs":
        from app.voice.providers.elevenlabs_tts import ElevenLabsTTSProvider

        adapter = ElevenLabsTTSProvider(settings)
        if not adapter.is_configured:
            return NullTTSProvider()
        return adapter

    return NullTTSProvider()


def voice_status(settings: Settings) -> dict[str, object]:
    """Non-sensitive readiness summary for startup logging and telemetry."""
    stt = build_stt_provider(settings)
    tts = build_tts_provider(settings)
    return {
        "stt_provider": stt.provider_id,
        "stt_model": stt.capabilities().model_id,
        "stt_configured": stt.provider_id not in ("none",),
        "tts_provider": tts.provider_id,
        "tts_model": tts.capabilities().model_id,
        "tts_configured": tts.provider_id not in ("none",),
        "unavailable_reason": (
            VoiceUnavailableReason.NOT_CONFIGURED.value
            if tts.provider_id == "none"
            else None
        ),
    }


__all__ = ["build_stt_provider", "build_tts_provider", "voice_status"]
