"""Speech provider selection.

Regression guard for a real incident: the Android voice screen showed the
mock transcriber's fixed sentence ("Szia, mit akartam venni?") while the
deployment was configured for ElevenLabs. The cause was an environment value
``VOICE_STT_PROVIDER=mock`` left over in the launching shell, which overrides
``.env``. These tests pin the contract that makes such a mix-up impossible to
miss: the configured ElevenLabs provider is what gets built, the mock is only
ever built when asked for by name and never in production, and a missing
credential is a diagnosable state rather than a silent one.
"""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import SecretStr

from app.common.config import ConfigurationError, Settings
from app.voice.factory import build_stt_provider, voice_status
from app.voice.providers.elevenlabs_stt import ElevenLabsSTTProvider
from app.voice.stt import MockSTTProvider, NullSTTProvider, _default_script

MOCK_SENTENCE = "Szia, mit akartam venni?"


def settings_for(
    *,
    provider: str = "elevenlabs",
    key: str | None = "xi-test-key",
    app_env: Literal["development", "staging", "production"] = "development",
) -> Settings:
    # ``model_construct`` skips ``Settings`` validation (which would demand
    # every production-required variable) and reads nothing from the
    # environment. These tests are about provider *selection*, not about
    # configuration completeness, and must not depend on either.
    return Settings.model_construct(
        app_env=app_env,
        voice_stt_provider=provider,
        voice_stt_api_key=SecretStr(key) if key else None,
    )


# ---------------------------------------------------------------------------
# The configured real provider is the one that gets built
# ---------------------------------------------------------------------------
def test_elevenlabs_with_a_credential_builds_the_real_transcriber() -> None:
    provider = build_stt_provider(settings_for())

    assert isinstance(provider, ElevenLabsSTTProvider)
    assert provider.provider_id == "elevenlabs"


def test_the_mock_sentence_cannot_come_from_the_elevenlabs_path() -> None:
    """The fixed script belongs to the mock alone; ElevenLabs never carries it."""
    provider = build_stt_provider(settings_for())

    assert MOCK_SENTENCE in {t.text for t in _default_script()}
    assert not isinstance(provider, MockSTTProvider)
    assert not hasattr(provider, "script")


def test_status_reports_elevenlabs_as_configured() -> None:
    status = voice_status(settings_for())

    assert status["stt_provider"] == "elevenlabs"
    assert status["stt_configured"] is True


# ---------------------------------------------------------------------------
# A missing credential is diagnosable, never a transcript
# ---------------------------------------------------------------------------
def test_elevenlabs_without_a_credential_is_a_hard_error_in_production() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        build_stt_provider(settings_for(key=None, app_env="production"))

    assert "VOICE_STT_API_KEY" in str(excinfo.value)


def test_elevenlabs_without_a_credential_refuses_rather_than_mocks_in_dev() -> None:
    """Development stays runnable, but the result must refuse on use, not speak."""
    provider = build_stt_provider(settings_for(key=None, app_env="development"))

    assert isinstance(provider, NullSTTProvider)
    assert not isinstance(provider, MockSTTProvider)
    assert voice_status(settings_for(key=None))["stt_configured"] is False


# ---------------------------------------------------------------------------
# The mock is opt-in by name, and never in production
# ---------------------------------------------------------------------------
def test_the_mock_is_only_built_when_asked_for_by_name() -> None:
    provider = build_stt_provider(settings_for(provider="mock", key=None))

    assert isinstance(provider, MockSTTProvider)


def test_the_mock_is_refused_in_production() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        build_stt_provider(settings_for(provider="mock", app_env="production"))

    assert "VOICE_STT_PROVIDER" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Explicit off and typos
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["none", ""])
def test_none_disables_voice_explicitly(value: str) -> None:
    assert isinstance(build_stt_provider(settings_for(provider=value)), NullSTTProvider)


def test_an_unknown_provider_name_is_a_hard_error_not_silent_null() -> None:
    with pytest.raises(ConfigurationError):
        build_stt_provider(settings_for(provider="elevenlab"))
