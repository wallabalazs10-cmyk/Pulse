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
    "car_command_done": {
        "en": "Done.",
        "hu": "Rendben.",
    },
    "starting_interpreter": {
        "en": "Opening the interpreter.",
        "hu": "Megnyitom a tolmácsot.",
    },
    "setting_timer": {
        "en": "Setting a timer for {duration}.",
        "hu": "Beállítom az időzítőt: {duration}.",
    },
    "setting_alarm": {
        "en": "Setting an alarm for {time}.",
        "hu": "Beállítom az ébresztőt: {time}.",
    },
    "duration_hours": {
        "en": "{n} h",
        "hu": "{n} óra",
    },
    "duration_minutes": {
        "en": "{n} min",
        "hu": "{n} perc",
    },
    "duration_seconds": {
        "en": "{n} s",
        "hu": "{n} mp",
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
    # --- Documents (M14). One key per DocumentErrorReason: document_<reason>. ---
    "document_empty": {
        "en": "That file is empty.",
        "hu": "Ez a fájl üres.",
    },
    "document_too_large": {
        "en": "That file is larger than {max_mb} MB.",
        "hu": "Ez a fájl nagyobb {max_mb} MB-nál.",
    },
    "document_too_many_pages": {
        "en": "That file has more than {max_pages} pages.",
        "hu": "Ennek a fájlnak több mint {max_pages} oldala van.",
    },
    "document_text_too_long": {
        "en": "There is more text in that file than I can read at once.",
        "hu": "Ebben a fájlban több szöveg van, mint amennyit egyszerre el tudok olvasni.",
    },
    "document_unsupported_type": {
        "en": "I can read PDF files, Word (.docx) documents and pictures (PNG, JPEG, GIF, WEBP).",
        "hu": "PDF fájlokat, Word (.docx) dokumentumokat és képeket (PNG, JPEG, GIF, WEBP) tudok olvasni.",
    },
    "document_encrypted": {
        "en": "That file is password-protected. Remove the password and try again.",
        "hu": "Ez a fájl jelszóval védett. Vedd le a jelszót, és próbáld újra.",
    },
    "document_corrupt": {
        "en": "I couldn't read that file. It may be damaged.",
        "hu": "Ezt a fájlt nem tudtam elolvasni. Lehet, hogy sérült.",
    },
    "document_no_text_layer": {
        "en": "I couldn't find any readable text in that PDF, even after reading its pages.",
        "hu": "Nem találtam olvasható szöveget ebben a PDF-ben, az oldalak elolvasása után sem.",
    },
    "document_scan_too_long": {
        "en": "That scan has more than {max_ocr_pages} pages I would have to read as pictures. Send up to {max_ocr_pages} pages at a time.",
        "hu": "Ebben a szkennelt fájlban több mint {max_ocr_pages} oldalt kellene képként elolvasnom. Egyszerre legfeljebb {max_ocr_pages} oldalt küldj.",
    },
    "document_timeout": {
        "en": "Reading that file took too long.",
        "hu": "A fájl elolvasása túl sokáig tartott.",
    },
    "document_image_too_large": {
        "en": "That picture is larger than {max_image_mb} MB. Send a smaller one.",
        "hu": "Ez a kép nagyobb {max_image_mb} MB-nál. Küldj egy kisebbet.",
    },
    "document_image_no_text": {
        "en": "I couldn't find any text in that picture.",
        "hu": "Nem találtam szöveget ezen a képen.",
    },
    "document_reader_unavailable": {
        "en": "I couldn't read that picture just now. Please try again in a moment.",
        "hu": "Most nem tudtam elolvasni ezt a képet. Próbáld újra egy kicsit később.",
    },
    "document_not_found": {
        "en": "I couldn't find that document.",
        "hu": "Nem találom ezt a dokumentumot.",
    },
    "document_unreadable_answer": {
        "en": "I couldn't search that document just now.",
        "hu": "Most nem tudtam átkeresni ezt a dokumentumot.",
    },
    # A calendar event handed to the phone's own calendar (the person saves it
    # there). ``event_when`` and the day and month names word its date.
    "creating_event": {
        "en": "Opening your calendar: {title}, {when}.",
        "hu": "Megnyitom a naptárat: {title}, {when}.",
    },
    # A plain reminder: where it goes is the person's to say, so Pulse asks.
    "asking_reminder_place": {
        "en": (
            "Where should I put {title}, {when}? In your calendar, in the clock, "
            "or as a Pulse reminder?"
        ),
        "hu": (
            "Hová tegyem: {title}, {when}? Naptárba, az órába, vagy "
            "Pulse-emlékeztetőnek?"
        ),
    },
    # Reading the calendar: asked first when the person has not allowed it for
    # good, said plainly when they have.
    "reading_calendar": {
        "en": "Checking your calendar ({when}).",
        "hu": "Megnézem a naptárad ({when}).",
    },
    "asking_calendar_read": {
        "en": "May I look at your calendar ({when})?",
        "hu": "Megnézhetem a naptárad ({when})?",
    },
    "window_day": {
        "en": "{weekday}, {month} {day}",
        "hu": "{month} {day}., {weekday}",
    },
    "window_range": {
        "en": "from {start} to {end}",
        "hu": "{start} és {end} között",
    },
    "calendar_declined": {
        "en": "All right, I won't look.",
        "hu": "Rendben, nem nézem meg.",
    },
    "calendar_blocked": {
        "en": "The phone did not allow reading the calendar. You can allow it in the phone's settings.",
        "hu": "A telefon nem engedte a naptár olvasását. A telefon beállításaiban engedélyezheted.",
    },
    "calendar_unavailable": {
        "en": "I can't reach the calendar on this phone.",
        "hu": "Nem érem el a naptárat ezen a telefonon.",
    },
    "daily_limit_reached": {
        "en": "You have reached today's limit. Try again tomorrow.",
        "hu": "Elérted a mai korlátot. Próbáld újra holnap.",
    },
    "calendar_expired": {
        "en": "That calendar request has expired. Ask again.",
        "hu": "Ez a naptárkérés lejárt. Kérdezd meg újra.",
    },
    "event_when": {
        "en": "{weekday}, {month} {day} at {time}",
        "hu": "{month} {day}., {weekday} {time}",
    },
    "weekday_0": {
        "en": "Monday",
        "hu": "hétfő",
    },
    "weekday_1": {
        "en": "Tuesday",
        "hu": "kedd",
    },
    "weekday_2": {
        "en": "Wednesday",
        "hu": "szerda",
    },
    "weekday_3": {
        "en": "Thursday",
        "hu": "csütörtök",
    },
    "weekday_4": {
        "en": "Friday",
        "hu": "péntek",
    },
    "weekday_5": {
        "en": "Saturday",
        "hu": "szombat",
    },
    "weekday_6": {
        "en": "Sunday",
        "hu": "vasárnap",
    },
    "month_1": {
        "en": "January",
        "hu": "január",
    },
    "month_2": {
        "en": "February",
        "hu": "február",
    },
    "month_3": {
        "en": "March",
        "hu": "március",
    },
    "month_4": {
        "en": "April",
        "hu": "április",
    },
    "month_5": {
        "en": "May",
        "hu": "május",
    },
    "month_6": {
        "en": "June",
        "hu": "június",
    },
    "month_7": {
        "en": "July",
        "hu": "július",
    },
    "month_8": {
        "en": "August",
        "hu": "augusztus",
    },
    "month_9": {
        "en": "September",
        "hu": "szeptember",
    },
    "month_10": {
        "en": "October",
        "hu": "október",
    },
    "month_11": {
        "en": "November",
        "hu": "november",
    },
    "month_12": {
        "en": "December",
        "hu": "december",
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
