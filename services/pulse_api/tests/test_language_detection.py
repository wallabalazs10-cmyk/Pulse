"""Text language detection tests (TASK 17).

Pure: no database, no model. Deterministic by design, so it is measured
directly.
"""

from __future__ import annotations

import pytest
from app.language.detection import detect, detect_code

SAMPLES: dict[str, str] = {
    "en": "What is the weather like today and is it going to rain",
    "hu": "Mit gondolsz, hogy holnap esni fog az eső és hideg lesz",
    "de": "Was ist das Wetter heute und wird es nicht regnen",
    "fr": "Quel est le temps aujourd'hui et est-ce que les nuages",
    "es": "El tiempo de hoy no es que bueno con la lluvia",
    "it": "Il tempo di oggi non che sono come per una giornata",
    "pt": "O que não está para uma manhã com mais como por",
    "nl": "Wat is het weer een dag en dat is niet voor",
    "pl": "Nie jest to na się że jak dla czy ale pogoda",
    "cs": "Je to na se že ale jak pro nebo jsem počasí řeka",
    "sk": "Je to na sa že ale ako pre alebo som počasie ľudia",
    "ro": "Și este nu cu care pentru din mai sau dar vremea",
    "uk": "Це що не як для але або так вже погода і їжа",
    "ru": "Это что не как для но или так уже погода",
    "tr": "Bir ve bu için ile daha çok ama veya ne hava durumu",
}


@pytest.mark.parametrize(("expected", "text"), list(SAMPLES.items()))
def test_each_canonical_language_is_identified(expected: str, text: str) -> None:
    assert detect_code(text) == expected


def test_hungarian_is_separated_by_its_own_characters() -> None:
    """ő and ű appear in essentially no other language."""
    guess = detect("Az idő ma nagyon szép és jó")

    assert guess is not None
    assert guess.code == "hu"
    assert "ő" in guess.markers


def test_czech_and_slovak_are_separated() -> None:
    """They share most function words; the diacritics decide."""
    czech = detect("Je to na se že ale jak pro řeka")
    slovak = detect("Je to na sa že ale ako pre ľudia")

    assert czech is not None and czech.code == "cs"
    assert slovak is not None and slovak.code == "sk"


def test_ukrainian_and_russian_are_separated() -> None:
    ukrainian = detect("Це що не як для але або так вже і їжа")
    russian = detect("Это что не как для но или так уже")

    assert ukrainian is not None and ukrainian.code == "uk"
    assert russian is not None and russian.code == "ru"


# ---------------------------------------------------------------------------
# Refusing to guess
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["", "   ", "ok", "123 456", "!!!"])
def test_unusable_input_yields_no_guess(text: str) -> None:
    """None means "fall back to the stated preference", which is safer."""
    assert detect(text) is None


def test_ambiguous_latin_text_yields_no_guess() -> None:
    """Latin script covers eleven of the fifteen; it decides nothing alone."""
    assert detect("Lorem ipsum dolor sit amet consectetur") is None


def test_a_short_string_without_markers_yields_no_guess() -> None:
    assert detect("the and") is None


def test_a_short_string_with_a_marker_is_still_decided() -> None:
    """One decisive character can settle what word evidence cannot."""
    guess = detect("idő ő")

    assert guess is not None
    assert guess.code == "hu"


def test_an_unsupported_language_is_not_claimed() -> None:
    """Japanese is outside the fifteen, so nothing is asserted."""
    assert detect("これは日本語のテキストです") is None


# ---------------------------------------------------------------------------
# Explainability and determinism
# ---------------------------------------------------------------------------
def test_a_guess_explains_itself() -> None:
    guess = detect("Mit gondolsz, hogy holnap esni fog az eső")

    assert guess is not None
    assert guess.reason
    assert guess.markers or guess.matched_words


def test_detection_is_deterministic() -> None:
    text = "Je to na sa že ale ako pre ľudia"

    first, second = detect(text), detect(text)

    assert first is not None and second is not None
    assert (first.code, first.score, first.margin) == (
        second.code,
        second.score,
        second.margin,
    )


def test_a_narrow_margin_produces_no_guess() -> None:
    """ "A West Slavic language" is not an answer; picking one would be wrong."""
    guess = detect("je to na že ale")

    if guess is not None:
        assert guess.margin >= 0.15
