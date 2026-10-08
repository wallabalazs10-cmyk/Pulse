"""Language registry tests (TASK 09).

The registry is capability-aware rather than a flat list, because speech
recognition and speech synthesis cover different sets. These assert that the
difference is respected — a language Pulse can hear but not speak must never be
answered aloud.
"""

from __future__ import annotations

import pytest
from app.voice import languages
from app.voice.languages import TTS_MODEL

CANONICAL = (
    "en",
    "hu",
    "de",
    "fr",
    "es",
    "it",
    "pt",
    "nl",
    "pl",
    "cs",
    "sk",
    "ro",
    "uk",
    "tr",
    "ru",
)


def test_the_registry_holds_exactly_the_canonical_fifteen() -> None:
    assert set(languages.supported_codes()) == set(CANONICAL)
    assert len(languages.LANGUAGES) == 15


@pytest.mark.parametrize("code", CANONICAL)
def test_every_canonical_language_is_fully_supported(code: str) -> None:
    """Both understood and answerable. Anything less is a broken turn."""
    language = languages.get(code)

    assert language is not None
    assert language.is_fully_supported is True


@pytest.mark.parametrize("code", CANONICAL)
def test_every_language_uses_the_canonical_tts_model(code: str) -> None:
    """Multilingual v2 lacks Hungarian; Flash v2.5 is why the set works."""
    assert languages.tts_model_for(code) == TTS_MODEL


def test_hungarian_is_present_and_speakable() -> None:
    """The language the TTS model choice was made for."""
    hungarian = languages.get("hu")

    assert hungarian is not None
    assert hungarian.endonym == "Magyar"
    assert languages.can_speak("hu") is True
    assert languages.can_transcribe("hu") is True


@pytest.mark.parametrize("code", ["sk", "uk", "cs"])
def test_the_late_added_languages_are_present(code: str) -> None:
    """Slovak, Ukrainian and Czech were called out explicitly."""
    assert languages.can_speak(code) is True


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hu", "hu"),
        ("hu-HU", "hu"),
        ("HU", "hu"),
        ("hu_HU", "hu"),
        ("  Hu  ", "hu"),
        ("en-GB", "en"),
        ("", None),
        (None, None),
    ],
)
def test_tags_are_normalised_to_the_primary_subtag(raw: str | None, expected: str | None) -> None:
    """Providers and users both supply varying forms; normalise once."""
    assert languages.normalise(raw) == expected


def test_an_unknown_language_is_not_supported() -> None:
    assert languages.get("ja") is None
    assert languages.is_supported("ja") is False
    assert languages.can_speak("ja") is False
    assert languages.tts_model_for("ja") is None


# ---------------------------------------------------------------------------
# Output resolution
# ---------------------------------------------------------------------------
def test_a_supported_detected_language_is_answered_in() -> None:
    assert languages.resolve_output_language("hu", None) == ("hu", False)


def test_a_locked_language_overrides_detection_and_discloses_it() -> None:
    """Hungarian-locked user speaking English is answered in Hungarian."""
    assert languages.resolve_output_language("en", "hu") == ("hu", True)


def test_a_lock_matching_the_detection_is_not_a_substitution() -> None:
    assert languages.resolve_output_language("hu", "hu") == ("hu", False)


def test_an_unsupported_language_falls_back_and_discloses_it() -> None:
    """Constitution R4 applies to language as much as to facts."""
    assert languages.resolve_output_language("ja", None) == ("en", True)


def test_a_lock_wins_even_when_detection_is_unsupported() -> None:
    assert languages.resolve_output_language("ja", "hu") == ("hu", True)


def test_no_detection_and_no_lock_falls_back_and_discloses() -> None:
    assert languages.resolve_output_language(None, None) == ("en", True)


def test_an_unsupported_lock_is_ignored() -> None:
    """A lock Pulse cannot honour must not silently break the answer."""
    assert languages.resolve_output_language("hu", "ja") == ("hu", False)


def test_substitution_is_always_disclosed_when_it_happens() -> None:
    """Sweeps the matrix: answering in a different language is never silent."""
    for detected in (*CANONICAL, "ja", None):
        for preferred in ("hu", None, "ja"):
            resolved, substituted = languages.resolve_output_language(detected, preferred)
            normalised = languages.normalise(detected)
            if normalised is not None and normalised != resolved:
                assert substituted is True, f"{detected}/{preferred} hid a switch"


# ---------------------------------------------------------------------------
# Seeding the future table
# ---------------------------------------------------------------------------
def test_seed_rows_match_the_registry() -> None:
    """One source of truth, so the eventual migration cannot drift."""
    rows = languages.seed_rows()

    assert len(rows) == 15
    assert {row["language_code"] for row in rows} == set(CANONICAL)
    assert all(row["tts_model"] == TTS_MODEL for row in rows)


def test_seed_rows_carry_the_capability_flags() -> None:
    row = next(r for r in languages.seed_rows() if r["language_code"] == "hu")

    assert set(row) == {
        "language_code",
        "display_name",
        "stt_supported",
        "tts_supported",
        "tts_model",
        "enabled",
    }
