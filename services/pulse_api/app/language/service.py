"""Language preference and cross-language routing.

Owns three things:

* the user's stored preference (``profiles.locale``);
* deciding which language a turn is *in*;
* deciding which language to answer *in*.

**Routing is not reimplemented here.** ``app.voice.languages`` already owns the
canonical registry and ``resolve_output_language``; duplicating either would
create two sources of truth that drift. This module supplies the inputs and
persists the outcome.

The acceptance criterion — *language switching does not reset context* — is a
property of what this module deliberately does **not** touch. Language is
recorded per turn, on the turn. It is not part of conversation identity, so
switching language mid-conversation changes one column on one row and leaves
history, memory and the conversation itself untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.common.database import AuthenticatedSession
from app.language.detection import LanguageGuess, detect
from app.voice.languages import (
    FALLBACK_LANGUAGE,
    Language,
    can_speak,
    get,
    is_supported,
    normalise,
    resolve_output_language,
    supported_codes,
)


class UnsupportedLanguageError(ValueError):
    """A preference outside the canonical fifteen was requested.

    Refused rather than stored. A preference Pulse cannot honour would be a
    setting that silently does nothing, which is worse than a clear refusal.
    """


@dataclass(frozen=True, slots=True)
class TurnLanguage:
    """The language decision for one turn.

    ``substituted`` drives disclosure: when Pulse answers in a language other
    than the one the user used, it says so rather than switching silently.
    """

    input_language: str | None
    output_language: str
    substituted: bool
    detection: LanguageGuess | None = None
    preference: str | None = None

    @property
    def switched(self) -> bool:
        """Whether the user changed language relative to their preference."""
        return (
            self.input_language is not None
            and self.preference is not None
            and self.input_language != self.preference
        )

    @property
    def reason(self) -> str:
        if self.detection is not None:
            return self.detection.reason
        if self.input_language is None:
            return "no reliable language signal; used the stored preference"
        return "language supplied by the transcriber"


class LanguageService:
    """Preference storage and per-turn language resolution."""

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    async def get_preference(self) -> str | None:
        """The user's stored language, or ``None`` if never set."""
        value = await self._session.fetchval(
            "select locale from profiles where id = $1", self._session.user_id
        )
        return normalise(value) if value else None

    async def set_preference(self, code: str | None) -> str | None:
        """Store a preferred language, or clear it.

        Clearing is meaningful: it returns the user to per-turn detection
        rather than pinning them to a language they once chose.
        """
        if code is None:
            await self._session.execute(
                "update profiles set locale = null where id = $1",
                self._session.user_id,
            )
            return None

        resolved = normalise(code)
        if resolved is None or not is_supported(resolved):
            raise UnsupportedLanguageError(
                f"{code!r} is not one of the supported languages."
            )
        if not can_speak(resolved):
            # Understanding a language Pulse cannot speak would make every
            # reply a substitution. Refused at the point of setting rather
            # than surprising the user on every turn.
            raise UnsupportedLanguageError(
                f"Pulse cannot yet speak {resolved!r}."
            )

        await self._session.execute(
            "update profiles set locale = $1 where id = $2",
            resolved,
            self._session.user_id,
        )
        return resolved

    # ------------------------------------------------------------------
    async def resolve_turn(
        self, text: str | None = None, *, transcribed_language: str | None = None
    ) -> TurnLanguage:
        """Decide the input and output language for one turn.

        ``transcribed_language`` wins over text detection when present: the
        transcriber heard the audio, and its judgement beats guessing from a
        transcript that may already have lost the evidence.
        """
        preference = await self.get_preference()

        guess: LanguageGuess | None = None
        detected = normalise(transcribed_language)
        if detected is None or not is_supported(detected):
            detected = None
            if text:
                guess = detect(text)
                detected = guess.code if guess else None

        output, substituted = resolve_output_language(detected, preference)

        return TurnLanguage(
            input_language=detected,
            output_language=output,
            substituted=substituted,
            detection=guess,
            preference=preference,
        )

    async def language_history(self, conversation_id: UUID) -> tuple[str | None, ...]:
        """Languages used across a conversation, in order.

        Exists to make the switching guarantee observable: a conversation that
        moved between languages shows both, on the same conversation.
        """
        rows = await self._session.fetch(
            "select language from conversation_turns "
            "where conversation_id = $1 order by created_at asc",
            conversation_id,
        )
        return tuple(dict(row)["language"] for row in rows)

    # ------------------------------------------------------------------
    @staticmethod
    def supported() -> tuple[Language, ...]:
        return tuple(
            language for code in supported_codes() if (language := get(code))
        )

    @staticmethod
    def fallback() -> str:
        return FALLBACK_LANGUAGE


__all__ = ["LanguageService", "TurnLanguage", "UnsupportedLanguageError"]
