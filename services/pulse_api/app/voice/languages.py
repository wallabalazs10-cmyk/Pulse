"""The canonical language registry.

Fifteen MVP languages, each carrying **per-capability** flags rather than being
a flat list. That shape is not decoration: speech recognition and speech
synthesis cover different sets, so a language can be transcribable without
being speakable. A flat list would let Pulse happily transcribe a language it
cannot answer in, and the failure would surface as silence at the end of an
otherwise working turn.

**Hungarian is the reason this matters concretely.** ElevenLabs Multilingual v2
covers 29 languages and does *not* include Hungarian; Flash v2.5 covers 32 and
does. The canonical TTS decision is `eleven_flash_v2_5` precisely so that every
language here is speakable — and this registry is where that is checked rather
than assumed.

**Relationship to the database.** The canonicalization report placed a
`languages` table in TASK 03; the TASK 03 specification did not include it, so
it does not exist yet. This module is the code-level source of truth in the
meantime and the seed source for that table when it lands (before TASK 17).
Adding a language stays a data change: one entry here, one seed row later.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

#: Model identifiers, from the canonical decisions.
STT_MODEL: Final = "scribe_v2_realtime"
TTS_MODEL: Final = "eleven_flash_v2_5"


@dataclass(frozen=True, slots=True)
class Language:
    """One supported language and what Pulse can do in it."""

    code: str
    display_name: str
    endonym: str
    stt_supported: bool
    tts_supported: bool
    tts_model: str | None
    enabled: bool = True

    @property
    def is_fully_supported(self) -> bool:
        """Whether Pulse can both understand and answer in this language."""
        return self.enabled and self.stt_supported and self.tts_supported


def _language(code: str, name: str, endonym: str) -> Language:
    """Every MVP language is covered by both canonical models.

    Written as a helper rather than repeated so that a future language with
    partial coverage stands out as an explicit exception instead of hiding in a
    wall of identical rows.
    """
    return Language(
        code=code,
        display_name=name,
        endonym=endonym,
        stt_supported=True,
        tts_supported=True,
        tts_model=TTS_MODEL,
    )


#: The canonical fifteen.
LANGUAGES: Final[tuple[Language, ...]] = (
    _language("en", "English", "English"),
    _language("hu", "Hungarian", "Magyar"),
    _language("de", "German", "Deutsch"),
    _language("fr", "French", "Français"),
    _language("es", "Spanish", "Español"),
    _language("it", "Italian", "Italiano"),
    _language("pt", "Portuguese", "Português"),
    _language("nl", "Dutch", "Nederlands"),
    _language("pl", "Polish", "Polski"),
    _language("cs", "Czech", "Čeština"),
    _language("sk", "Slovak", "Slovenčina"),
    _language("ro", "Romanian", "Română"),
    _language("uk", "Ukrainian", "Українська"),
    _language("tr", "Turkish", "Türkçe"),
    _language("ru", "Russian", "Русский"),
)

_BY_CODE: Final[dict[str, Language]] = {language.code: language for language in LANGUAGES}

#: Used when a detected language is outside the registry. English is the
#: fallback because it is the one language every provider covers; the
#: substitution is always disclosed rather than made quietly.
FALLBACK_LANGUAGE: Final = "en"


def normalise(code: str | None) -> str | None:
    """Reduce a BCP-47 tag to its primary subtag.

    ``hu-HU`` and ``HU`` both become ``hu``. Providers return varying forms and
    users configure varying forms; normalising once here keeps every comparison
    downstream from having to think about it.
    """
    if not code:
        return None
    primary = code.strip().lower().replace("_", "-").split("-")[0]
    return primary or None


def get(code: str | None) -> Language | None:
    """Look up a language, or ``None`` when it is not in the registry."""
    normalised = normalise(code)
    return _BY_CODE.get(normalised) if normalised else None


def is_supported(code: str | None) -> bool:
    language = get(code)
    return language is not None and language.enabled


def can_transcribe(code: str | None) -> bool:
    language = get(code)
    return language is not None and language.enabled and language.stt_supported


def can_speak(code: str | None) -> bool:
    """Whether Pulse can answer aloud in this language.

    The Voice layer must call this before every synthesis attempt. A language
    that transcribes but cannot be spoken degrades to a text reply with an
    explanation — never silence, and never a raw provider error.
    """
    language = get(code)
    return language is not None and language.enabled and language.tts_supported


def tts_model_for(code: str | None) -> str | None:
    language = get(code)
    if language is None or not language.tts_supported:
        return None
    return language.tts_model


def resolve_output_language(detected: str | None, preferred: str | None = None) -> tuple[str, bool]:
    """Decide which language to answer in.

    Returns ``(language_code, substituted)``. ``substituted`` is ``True`` when
    the answer will not be in the language the user spoke, so the caller can
    say so — Constitution R4 applies to language as much as to facts.

    Precedence:

    1. an explicit preference the user has locked, if speakable;
    2. the language actually detected, if speakable;
    3. the fallback, disclosed.

    The lock governs *output* while detection keeps running, so a
    Hungarian-locked user can be transcribed speaking English and still be
    answered in Hungarian.
    """
    if preferred and can_speak(preferred):
        resolved = normalise(preferred)
        if resolved is None:  # can_speak() guarantees otherwise; never stripped by -O
            raise ValueError(f"Speakable language {preferred!r} did not normalise.")
        detected_normalised = normalise(detected)
        return resolved, detected_normalised is not None and detected_normalised != resolved

    if can_speak(detected):
        resolved = normalise(detected)
        if resolved is None:  # as above
            raise ValueError(f"Speakable language {detected!r} did not normalise.")
        return resolved, False

    return FALLBACK_LANGUAGE, True


def supported_codes() -> tuple[str, ...]:
    return tuple(language.code for language in LANGUAGES if language.enabled)


def seed_rows() -> tuple[dict[str, object], ...]:
    """Rows for the future ``languages`` table.

    Exists so the eventual migration seeds from this module rather than
    restating the list — two sources of truth for supported languages is how
    they drift.
    """
    return tuple(
        {
            "language_code": language.code,
            "display_name": language.display_name,
            "stt_supported": language.stt_supported,
            "tts_supported": language.tts_supported,
            "tts_model": language.tts_model,
            "enabled": language.enabled,
        }
        for language in LANGUAGES
    )


__all__ = [
    "FALLBACK_LANGUAGE",
    "LANGUAGES",
    "STT_MODEL",
    "TTS_MODEL",
    "Language",
    "can_speak",
    "can_transcribe",
    "get",
    "is_supported",
    "normalise",
    "resolve_output_language",
    "seed_rows",
    "supported_codes",
    "tts_model_for",
]
