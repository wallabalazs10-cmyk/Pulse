"""Deterministic user-facing replies, in the user's language (M9.2).

The Brain writes a few sentences itself, without the model: the confirmation
of a verified save, the refusal that asks for confirmation, the unverified
and internal-error notices, and the replay refusal. They used to be English
constants. Here they are keyed, with Hungarian and English texts, and chosen
by the user's language -- ``profiles.locale`` through
:class:`app.language.service.LanguageService`, or the request's own language
tag. Anything unknown falls back to English, so an unsupported locale changes
nothing about the previous behaviour.

Only the primary subtag matters (``hu-HU`` -> ``hu``), the same rule the rest
of the language layer applies.
"""

from __future__ import annotations

from typing import Final

from app.voice.languages import normalise

FALLBACK_LANGUAGE: Final = "en"

#: key -> language -> text. ``{title}`` is the only placeholder in use.
MESSAGES: Final[dict[str, dict[str, str]]] = {
    "saved_title": {
        "en": "Saved: {title}",
        "hu": "Elmentve: {title}",
    },
    "saved": {
        "en": "Saved.",
        "hu": "Elmentve.",
    },
    "unverified": {
        "en": "The action ran but I couldn't confirm it worked.",
        "hu": "A művelet lefutott, de nem tudtam megerősíteni, hogy sikerült.",
    },
    "confirmation": {
        "en": "This would change something, so I need you to confirm it first.",
        "hu": "Ez megváltoztatna valamit, ezért előbb meg kell erősítened.",
    },
    "internal_error": {
        "en": "Something went wrong on my side.",
        "hu": "Valami hiba történt az én oldalamon.",
    },
    "already_sent": {
        "en": "That message was already sent.",
        "hu": "Ezt az üzenetet már elküldted.",
    },
    "summary_empty": {
        "en": "There are no conversations with Pulse in the last {days} day(s) to summarise.",
        "hu": "Az elmúlt {days} napból nincs összefoglalható beszélgetés a Pulse-szal.",
    },
    "opening_app": {
        "en": "Opening {app}.",
        "hu": "Megnyitom: {app}.",
    },
    "confirm_call": {
        "en": "Call {target}?",
        "hu": "Felhívjam: {target}?",
    },
    "confirm_message": {
        "en": 'Send this to {target}: "{text}"?',
        "hu": "Elküldjem {target} részére: „{text}”?",
    },
    "summary_unavailable": {
        "en": "Earlier conversations could not be read just now.",
        "hu": "A korábbi beszélgetéseket most nem sikerült elolvasni.",
    },
    "interpreter_partner_unknown": {
        "en": (
            "I don't know which language to translate into yet. "
            "Pick the other person's language, or let them speak first."
        ),
        "hu": (
            "Még nem tudom, milyen nyelvre fordítsak. "
            "Válaszd ki a partnered nyelvét, vagy hadd szólaljon meg ő először."
        ),
    },
    "interpreter_title": {
        "en": "Interpreting",
        "hu": "Tolmácsolás",
    },
}


def message(key: str, language: str | None, **values: str) -> str:
    """The text for ``key`` in ``language``, English when unknown.

    ``key`` must exist: a typo here is a programming error, not a runtime
    condition to paper over, so it raises.
    """
    texts = MESSAGES[key]
    code = normalise(language) or FALLBACK_LANGUAGE
    template = texts.get(code) or texts[FALLBACK_LANGUAGE]
    return template.format(**values) if values else template


__all__ = ["FALLBACK_LANGUAGE", "MESSAGES", "message"]
