"""Text language detection.

Voice input arrives with a language already identified by the transcriber
(TASK 10). Text input does not, so this covers the gap for the fifteen
canonical languages.

**Deterministic and rule-based**, for the same reasons as candidate detection:
the same input must behave consistently, and when the answer comes back in the
wrong language a user deserves an explanation better than "the model thought
so". Two signal families:

* **Diacritics** — the strongest evidence available. ``ő``/``ű`` appear in
  essentially no language but Hungarian; ``ľ``/``ŕ`` mark Slovak; ``ř``/``ě``
  mark Czech. One such character usually settles a question that word
  frequency would take a paragraph to answer.
* **Function words** — the closed class every sentence uses. Short, frequent
  and far more stable than content vocabulary.

**Low confidence returns nothing rather than a guess.** A wrong detection is
worse than none: none falls back to the user's stated preference, while a wrong
one overrides it and answers a Hungarian speaker in Slovak.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Final

from app.voice.languages import is_supported, normalise

#: Below this many characters, word evidence is too thin to trust. Diacritics
#: can still decide a short string, which is why they are scored separately.
MIN_TEXT_LENGTH: Final = 12

#: Score gap the leader must hold over the runner-up. Czech and Slovak share
#: most function words, so a narrow win between them means "a West Slavic
#: language" rather than a specific one -- and saying nothing is better than
#: picking the wrong one.
MIN_MARGIN: Final = 0.15

#: Score below which nothing is claimed at all.
MIN_SCORE: Final = 0.25

#: Characters that are near-unique to one language. Weighted far above word
#: evidence because a single one is usually decisive.
_MARKERS: Final[dict[str, tuple[str, ...]]] = {
    "hu": ("ő", "ű"),
    "cs": ("ř", "ě", "ů"),
    "sk": ("ľ", "ŕ", "ô", "ä"),
    "pl": ("ł", "ą", "ę", "ż", "ź", "ś", "ń"),
    "ro": ("ă", "ș", "ț", "â", "î"),
    "tr": ("ğ", "ı", "ş"),
    "uk": ("і", "ї", "є", "ґ"),
    "ru": ("ы", "э", "ъ"),
    "de": ("ß",),
    "es": ("ñ", "¿", "¡"),
    "pt": ("ã", "õ"),
    "fr": ("œ",),
}

#: Function words. Deliberately short lists: the most frequent closed-class
#: words carry nearly all the signal, and a long list mostly adds overlap
#: between related languages.
_FUNCTION_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "en": ("the", "and", "is", "not", "to", "of", "you", "it", "that", "what"),
    "hu": ("és", "hogy", "nem", "egy", "van", "meg", "az", "ez", "mit", "vagy"),
    "de": ("der", "die", "das", "und", "ist", "nicht", "ich", "mit", "was", "ein"),
    "fr": ("le", "la", "les", "et", "est", "pas", "que", "une", "des", "vous"),
    "es": ("el", "la", "de", "que", "no", "es", "los", "una", "por", "con"),
    "it": ("il", "la", "di", "che", "non", "una", "per", "sono", "come", "più"),
    "pt": ("de", "que", "não", "uma", "com", "para", "mais", "como", "está", "por"),
    "nl": ("de", "het", "een", "en", "is", "niet", "van", "dat", "wat", "voor"),
    "pl": ("nie", "jest", "na", "to", "się", "że", "jak", "dla", "czy", "ale"),
    "cs": ("je", "na", "se", "že", "to", "ale", "jak", "pro", "nebo", "jsem"),
    "sk": ("je", "na", "sa", "že", "to", "ale", "ako", "pre", "alebo", "som"),
    "ro": ("și", "este", "nu", "cu", "care", "pentru", "din", "mai", "sau", "dar"),
    "uk": ("це", "що", "не", "як", "для", "але", "або", "так", "вже"),
    "ru": ("это", "что", "не", "как", "для", "но", "или", "так", "уже"),
    "tr": ("bir", "ve", "bu", "için", "ile", "daha", "çok", "ama", "veya", "ne"),
}

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class LanguageGuess:
    """A detection result, with the evidence that produced it."""

    code: str
    score: float
    margin: float
    markers: tuple[str, ...]
    matched_words: tuple[str, ...]

    @property
    def reason(self) -> str:
        """Why this language, in terms a person can check."""
        if self.markers:
            return f"characters {', '.join(self.markers)} are specific to this language"
        if self.matched_words:
            return f"words {', '.join(self.matched_words[:4])} are typical of it"
        return "general character distribution"


def detect(text: str) -> LanguageGuess | None:
    """Identify the language, or return ``None`` when unsure.

    ``None`` is a real answer and the caller must handle it: it means "fall
    back to what the user told us", which is better than overriding a stated
    preference on weak evidence.
    """
    cleaned = text.strip()
    if not cleaned:
        return None

    lowered = cleaned.lower()
    scores: dict[str, float] = {}
    markers: dict[str, list[str]] = {}
    matched: dict[str, list[str]] = {}

    for code, chars in _MARKERS.items():
        hits = [char for char in chars if char in lowered]
        if hits:
            # Weighted to dominate word evidence: one "ő" beats a sentence of
            # words shared across half of Central Europe.
            scores[code] = scores.get(code, 0.0) + 0.45 + 0.1 * (len(hits) - 1)
            markers[code] = hits

    words = _WORD.findall(lowered)
    if words:
        for code, function_words in _FUNCTION_WORDS.items():
            hits = [word for word in words if word in function_words]
            if hits:
                unique = set(hits)
                # Normalised by text length so a long passage does not
                # automatically outscore a short one.
                scores[code] = scores.get(code, 0.0) + min(
                    0.6, len(unique) / max(len(set(words)), 1) * 1.2
                )
                matched[code] = sorted(unique)

    if not scores:
        return _script_fallback(lowered)

    if len(cleaned) < MIN_TEXT_LENGTH and not markers:
        # Too short for word evidence, and no decisive character appeared.
        return None

    ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
    best_code, best_score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = best_score - runner_up

    if best_score < MIN_SCORE or margin < MIN_MARGIN:
        return None

    if not is_supported(best_code):
        return None

    return LanguageGuess(
        code=best_code,
        score=round(min(1.0, best_score), 3),
        margin=round(margin, 3),
        markers=tuple(markers.get(best_code, ())),
        matched_words=tuple(matched.get(best_code, ())),
    )


def _script_fallback(text: str) -> LanguageGuess | None:
    """Last resort when no marker or function word matched.

    Only claims a language where the script itself is decisive. Latin script
    tells us nothing -- it covers eleven of the fifteen -- so Latin text with
    no other evidence returns ``None`` rather than defaulting to English.
    """
    has_cyrillic = any(
        "CYRILLIC" in unicodedata.name(char, "") for char in text if char.isalpha()
    )
    if not has_cyrillic:
        return None

    # Ukrainian-specific letters separate it from Russian; without them,
    # Cyrillic alone is not enough to choose.
    if any(char in text for char in ("і", "ї", "є", "ґ")):
        return LanguageGuess("uk", 0.5, 0.5, ("і/ї/є/ґ",), ())
    return None


def detect_code(text: str) -> str | None:
    """Just the code, normalised. ``None`` when unsure."""
    guess = detect(text)
    return normalise(guess.code) if guess else None


__all__ = [
    "MIN_MARGIN",
    "MIN_SCORE",
    "MIN_TEXT_LENGTH",
    "LanguageGuess",
    "detect",
    "detect_code",
]
