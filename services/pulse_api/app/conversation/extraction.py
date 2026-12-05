"""Model-backed intent extraction.

The adapter between the Brain's :class:`IntentExtractor` port and the Model
Gateway, and the sibling of :mod:`app.conversation.generation`. It lives here
rather than in ``app.brain`` for the same reason that one does: ``app.brain``
imports nothing from ``app.model_gateway``, so the Brain never learns which
provider is behind its understanding.

Two rules shape this module.

**Master §7 -- model output is never authorization.** Nothing here proposes a
permission, a capability or a risk level. Those are the routing table's to
decide, and the orchestrator applies them through
:meth:`Intent.with_server_authority` after this returns. The only fields this
module fills are ``goal``, ``request_types``, ``confidence`` and -- for an
explicit request to remember something -- the ``entities`` that carry what to
remember. Those entities are arguments, never authority: the tool gateway
validates them against the tool's schema and checks the permission itself.

**A failed understanding must not fail the turn.** Every error path -- provider
unavailable, circuit open, malformed JSON, an unrecognised value -- falls back
to the same conservative intent the Brain used before an extractor existed.
Pulse answering a classified-as-conversation message is a small loss; Pulse
refusing to answer because classification failed is a large one.
"""

from __future__ import annotations

import copy
import logging
from datetime import date, datetime
from typing import Any, Final

from app.brain.intent import (
    CALL_ACTION,
    CAR_ACTIONS,
    CAR_AC_POWER_ACTION,
    CAR_CLIMATE_ADJUST_ACTION,
    CAR_CLIMATE_SET_ACTION,
    CAR_DEFROST_ACTION,
    CAR_FAN_ADJUST_ACTION,
    CAR_SEAT_HEAT_ACTION,
    CAR_VOLUME_ADJUST_ACTION,
    CAR_WINDOW_ACTION,
    CREATE_EVENT_ACTION,
    CREATE_REMINDER_ACTION,
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_CONTACT_KIND,
    DEVICE_DATE_KIND,
    DEVICE_DELTA_KIND,
    DEVICE_DURATION_KIND,
    DEVICE_FROM_DATE_KIND,
    DEVICE_HOUR_KIND,
    DEVICE_MINUTE_KIND,
    DEVICE_NUMBER_KIND,
    DEVICE_PARTNER_LANGUAGE_KIND,
    DEVICE_PLACE_KIND,
    DEVICE_SECONDS_KIND,
    DEVICE_SEAT_KIND,
    DEVICE_SELF_LANGUAGE_KIND,
    DEVICE_STATE_KIND,
    DEVICE_TARGET_KIND,
    DEVICE_TEMPERATURE_KIND,
    DEVICE_TEXT_KIND,
    DEVICE_TITLE_KIND,
    DEVICE_TO_DATE_KIND,
    DEVICE_WINDOW_KIND,
    OPEN_APP_ACTION,
    READ_CALENDAR_ACTION,
    SEND_MESSAGE_ACTION,
    SET_ALARM_ACTION,
    SET_TIMER_ACTION,
    START_INTERPRETER_ACTION,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.memory.repository import MemoryCategory
from app.model_gateway.contracts import Message, ModelRequest
from app.model_gateway.errors import ModelUnavailableError
from app.model_gateway.gateway import ModelGateway
from app.telemetry.logging import log_event
from app.voice.languages import is_supported, normalise

logger = logging.getLogger("pulse-api")

#: Longest goal kept, matching the Brain's own default intent.
MAX_GOAL_LENGTH: Final = 200

#: The only request types this extractor may produce.
#:
#: ``MEMORY_UPDATE`` is the one server write: an explicit request to remember
#: something, which the orchestrator executes through ``memory.save``.
#: ``ACTION`` (M12.2) is the one device action -- opening an app on the
#: phone -- and is kept only when the app was named, so a classification
#: without one cannot end the turn in a confirmation stop. ``AUTOMATION``
#: stays absent until something exists behind it.
#:
#: ``VISION_ANALYSIS`` is absent because vision is out of MVP scope, and
#: ``MIXED`` because it carries no routing information the union of real types
#: does not already carry.
PERMITTED_REQUEST_TYPES: Final[frozenset[RequestType]] = frozenset(
    {
        RequestType.CONVERSATION,
        RequestType.INFORMATION,
        RequestType.MEMORY_RETRIEVAL,
        RequestType.MEMORY_UPDATE,
        RequestType.CLARIFICATION,
        RequestType.SUMMARY,
        RequestType.ACTION,
        RequestType.COMMUNICATION,
    }
)

#: Longest contact name, phone number and message text accepted (M12.3).
MAX_CONTACT_LENGTH: Final = 80

#: Words that stand in for a person without naming one. A call or message
#: "to him" has no contact, so the turn asks who rather than acting.
PRONOUN_CONTACTS: Final[frozenset[str]] = frozenset(
    {
        "he", "him", "she", "her", "they", "them", "it", "someone", "somebody",
        "ő", "őt", "ők", "őket", "neki", "nekik", "valaki", "valakit", "valakinek",
    }
)
MAX_NUMBER_LENGTH: Final = 32
MAX_MESSAGE_TEXT_LENGTH: Final = 1000

#: Longest app name accepted from the model (the entity kind and the action
#: name live in ``app.brain.intent``, where the orchestrator reads them).
MAX_APP_NAME_LENGTH: Final = 80

#: What the model writes in the app field when it has no app to name. It is
#: an answer of "I don't know", not an app, and opening "<UNKNOWN>" would send
#: the phone off after something that does not exist instead of asking which app.
NO_APP_PLACEHOLDERS: Final[frozenset[str]] = frozenset(
    {"unknown", "none", "null", "n/a", "na", "undefined", "ismeretlen", "nincs"}
)

#: Bounds for a timer or alarm. A timer is at most a day, which is also the most
#: the Android clock accepts; a label is a few words.
MAX_TIMER_SECONDS: Final = 24 * 60 * 60
MAX_CLOCK_LABEL_LENGTH: Final = 80

#: Bounds for a calendar event. A title is a few words; a place a short line.
#: The length defaults to an hour, which is what most calendars offer and what
#: the person is shown before saving; a length is accepted from five minutes to
#: a day.
MAX_EVENT_TITLE_LENGTH: Final = 120
MAX_EVENT_PLACE_LENGTH: Final = 120
DEFAULT_EVENT_MINUTES: Final = 60
MIN_EVENT_MINUTES: Final = 5
MAX_EVENT_MINUTES: Final = 24 * 60

#: Weekday names for the line that tells the model what day it is. English on
#: purpose: it is for the model, not the person, and independent of the
#: server's locale.
#: Words by which a person says the entry belongs in the calendar. When one is in
#: the request, an event outranks a timer or an alarm the model also filled in.
CALENDAR_WORDS: Final = ("naptár", "calendar", "kalender")

_WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

#: Entity kind carrying how far back a SUMMARY looks, in whole days (M11).
SUMMARY_WINDOW_KIND: Final = "summary.window_days"

#: Longest window a summary may cover. Bounds cost and latency; decided as
#: "time based, 7 days" for the first version.
MAX_SUMMARY_WINDOW_DAYS: Final = 7

#: Window used when the person named none ("summarise our conversation").
DEFAULT_SUMMARY_WINDOW_DAYS: Final = 1

#: Longest title the memory tool accepts (``memory.save`` schema).
MAX_MEMORY_TITLE_LENGTH: Final = 200

#: Longest summary the memory tool accepts.
MAX_MEMORY_SUMMARY_LENGTH: Final = 4000

#: Longest language tag read from the model ("zh-Hans-CN" fits with room).
MAX_LANGUAGE_TAG_LENGTH: Final = 16

#: Entity kinds that carry ``memory.save`` arguments. The ``memory.`` namespace
#: is what the orchestrator maps onto the tool's arguments.
MEMORY_TITLE_KIND: Final = "memory.title"
MEMORY_SUMMARY_KIND: Final = "memory.summary"
MEMORY_CATEGORY_KIND: Final = "memory.category"

#: Classification instructions. Short on purpose: this call sits in front of
#: every turn, and its latency is the user's latency.
EXTRACTION_PROMPT: Final = (
    "Classify what the person is asking for. Reply only through the tool.\n\n"
    "CONVERSATION -- chat, greetings, opinions, anything answerable directly.\n"
    "INFORMATION -- facts about the world that may need looking up.\n"
    "MEMORY_RETRIEVAL -- asking about something they told Pulse before, or "
    "about their own life, preferences or past.\n"
    "MEMORY_UPDATE -- the person explicitly asks Pulse to remember, note or "
    "save something for later, in any language. For example: "
    "'Jegyezd meg, hogy szeretem a teát.' / 'Remember that I prefer tea.' / "
    "'Merk dir, dass ich Tee mag.' / 'Souviens-toi que j'aime le thé.' / "
    "'Recuerda que me gusta el té.' "
    "Merely stating or discussing something is NOT a request to remember it: "
    "'Szeretem a teát.', 'Miért szeretem a teát?' and 'Beszéljünk a teáról.' "
    "are CONVERSATION.\n"
    "ACTION -- asking Pulse to open or launch an app on the phone, in any "
    "language: 'Nyisd meg a Spotify-t.' / 'Open WhatsApp.' / 'Starte "
    "YouTube.' Fill action.app with the app's name as the person said it "
    "('Spotify', not 'a Spotify-t'). People mix languages in one sentence "
    "('Open a Spotify-t'): judge the request by its verb, not by the language "
    "of the names in it. Switching on the torch or flashlight counts as "
    "opening its app.\n"
    "ACTION also covers setting a timer or an alarm: 'Állíts be egy "
    "tízperces időzítőt.' / 'Set a timer for ten minutes.' / 'Ébressz fel "
    "holnap hatkor.' / 'Wake me at 6:30.' Fill clock.kind with 'set_timer' "
    "or 'set_alarm'. For a timer fill clock.seconds with its length in whole "
    "seconds. For an alarm fill clock.hour (0-23) and clock.minute (0-59) as a "
    "24-hour time ('reggel hétre' = 7:00, 'fél nyolc' = 7:30, 'este nyolc' = "
    "20:00). Fill clock.label only when the person named one. Never guess a "
    "length or a time that was not said; leave clock out and ask instead "
    "(CLARIFICATION).\n"
    "ACTION also covers starting the interpreter, the translation mode: "
    "'Indítsd el a tolmácsot magyarról angolra.' / 'Start the interpreter "
    "from English to Hungarian.' / 'Kapcsold be a tolmács módot.' / 'Segíts "
    "fordítani, mindjárt angolul beszélek valakivel.' Fill interpreter, and "
    "leave it empty when no language was said. interpreter.self_language is "
    "the language the person speaks and interpreter.partner_language the "
    "language of the other person, each as a two-letter code ('hu', 'en', "
    "'de'): 'magyarról angolra' is hu then en. Give a code only for a "
    "language that was named. Only turning the interpreter on, or asking for "
    "help interpreting a live conversation, counts. Saying or translating one "
    "sentence is not starting it, and is answered directly ('Mondd el "
    "angolul, hogy hol van a pályaudvar.' / 'How do you say thank you in "
    "Spanish?' are CONVERSATION).\n"
    "COMMUNICATION -- asking Pulse to call someone or to send them a text "
    "message, in any language: 'Hívd fel anyát.' / 'Call Anna.' / 'Írj "
    "Petinek, hogy késem.' / 'Text Mark that I am on my way.' Fill "
    "communication.kind with 'call' or 'send_message', communication.contact "
    "with the person as named ('anya', 'Anna'), communication.number only "
    "when a phone number was said, and communication.text with the message "
    "in the person's own words, without the request phrase. Never invent a "
    "number or a message. Spoken Hungarian uses imperatives and case endings: "
    "hív, tárcsáz, telefonál, üzen, ír and küld are all commands to call or "
    "message, and a name may carry an ending ('Zolinak', 'Annát', 'apámnak'). "
    "Give the contact in its base form ('Zoli', 'Anna', 'apám'). A pronoun "
    "is not a contact: if nobody is named, only 'him', 'her', 'őt' or the "
    "like, the request is CLARIFICATION (ask who), never a call.\n"
    "ACTION also covers a calendar entry or a reminder for a particular "
    "day: 'Tedd be a naptárba, hogy holnap háromkor fogorvos.' / 'Emlékeztess "
    "szerdán kilenckor, hogy hívjam az orvost.' / 'Add a meeting with Anna "
    "next Tuesday at 2 pm to my calendar.' Fill event.title with what it is, "
    "in the person's own words and without the request phrase ('fogorvos', "
    "not 'tedd be a naptárba, hogy fogorvos'), event.date as the local date "
    "YYYY-MM-DD, and event.hour (0-23) and event.minute (0-59) as a 24-hour "
    "time. Fill event.duration_minutes with the length in minutes, or 0 when "
    "none was said, and event.place with the place, or an empty string when "
    "none was named. Work the date out from the "
    "line 'Local date and time of the person' at the top of the request, "
    "which gives today's date and weekday: 'holnap' is the next day, 'jövő "
    "kedden' the first Tuesday after today. If that line is missing, or the "
    "day or the time was not said, leave event out and ask instead "
    "(CLARIFICATION); never guess a day or a time. A part of the day with no "
    "clock time ('péntek délután', 'tomorrow morning', 'ma este') is not a "
    "time: leave event out and ask what time. Noon and midnight are clock "
    "times, not parts of the day ('péntek délre' = Friday 12:00, 'éjfélre' = "
    "0:00, 'at noon'). Where a reminder goes is the person's to say. When "
    "they name the calendar ('naptár', 'calendar', 'Írd be a naptáramba ma "
    "este nyolcra.' / 'Put it in my calendar for in two hours.'), fill event "
    "with event.destination 'calendar': it is always an event, even for today "
    "or a few hours away. Use clock only when they name a timer or an alarm "
    "('időzítő', 'ébresztő', 'timer', 'alarm', 'wake me'). A plain reminder "
    "that names neither ('Emlékeztess két óra múlva.' / 'Emlékeztess szerdán "
    "kilenckor.' / 'Remind me tomorrow at nine to call the bank.') is also "
    "an event, with event.destination 'unsaid': work out its date, hour and "
    "minute yourself from the local time ('két óra múlva' at 09:10 is "
    "11:10) and leave clock empty; Pulse then asks the person where to put "
    "it. When no thing to be reminded of is named ('Emlékeztess két óra "
    "múlva.' / 'Remind me in two hours.'), event.title is the plain word "
    "'Emlékeztető' (in English 'Reminder'), never empty. Fill event or "
    "clock, never both.\n"
    "Other requests to do things on the phone are CLARIFICATION for now.\n"
    "SCHEDULE QUESTION -- asking what is in their own calendar, or whether "
    "they are free at some time. For example: 'Mi van holnap a naptáramban?' / "
    "'Ráérek pénteken délután?' / 'What is on my calendar next week?' Use "
    "ACTION and fill only schedule.from_date and schedule.to_date, both "
    "YYYY-MM-DD, worked out from the local time line: the first and the last "
    "day to look at (the same day for a single day, at most 14 days). This "
    "only reads the calendar, so leave event and clock out.\n"
    "SUMMARY -- asking Pulse to summarise, recap or report on what was "
    "discussed with it or what they told it, over some recent period. For "
    "example: 'Mi volt a mai beszélgetésünk lényege?' / 'Summarise my notes "
    "from last week.' / 'Foglald össze, amit a projektről mondtam.' Fill "
    "summary.window_days with how far back they mean, in whole days (today = "
    "1, 'this week' or 'last week' = 7); leave it out when unsaid.\n"
    "CLARIFICATION -- too ambiguous to act on without asking back.\n\n"
    "When MEMORY_UPDATE applies, fill memory.title with the thing to remember "
    "in the person's own words and language, without the request phrase "
    "('szeretem a teát', not 'jegyezd meg, hogy szeretem a teát'). Never "
    "invent or embellish; if the person did not say what to remember, leave "
    "title out. summary is optional and only for detail the person gave. "
    "category is optional; pick one only when it clearly fits.\n\n"
    "Several may apply. Judge the language the person used; do not translate. "
    "Set confidence HIGH only when the classification is obvious.\n\n"
    "Keep the reply short: request_types and confidence always, and memory, "
    "action, clock, event, communication or summary only when its category applies. "
    "Leave out every field the person did not give; never fill one with a "
    "placeholder."
)

#: The structure the provider must return.
#:
#: Written for the provider's strict mode: every object is closed, nothing is
#: nullable, and there are no length or range keywords (they are not accepted
#: there). A field the person did not give is simply left out, which also keeps
#: the answer short -- and its latency with it. The limits live in the field
#: descriptions for the model and in the ``_..._from`` helpers below for the
#: code, which checks every value again whatever the model was told.
INTENT_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "request_types": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": sorted(str(t) for t in PERMITTED_REQUEST_TYPES),
            },
            "description": "Every category that applies.",
        },
        "confidence": {
            "type": "string",
            "enum": ["HIGH", "MEDIUM", "LOW"],
            "description": "How sure the classification is.",
        },
        "memory": {
            "type": "object",
            "additionalProperties": False,
            "description": "Only for MEMORY_UPDATE: what the person asked to remember.",
            "properties": {
                "title": {
                    "type": "string",
                    "description": (
                        "The thing to remember, in the person's own words "
                        f"(at most {MAX_MEMORY_TITLE_LENGTH} characters)."
                    ),
                },
                "summary": {
                    "type": "string",
                    "description": "Optional detail the person gave. Never invented.",
                },
                "category": {
                    "type": "string",
                    "enum": sorted(category.value for category in MemoryCategory),
                },
            },
        },
        "action": {
            "type": "object",
            "additionalProperties": False,
            "description": "Only for ACTION: the app the person asked to open.",
            "properties": {
                "app": {
                    "type": "string",
                    "description": "The app's name, as the person said it.",
                },
            },
        },
        "clock": {
            "type": "object",
            "additionalProperties": False,
            "description": "Only for ACTION: a timer or an alarm to set.",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [SET_TIMER_ACTION, SET_ALARM_ACTION],
                },
                "seconds": {
                    "type": "integer",
                    "description": (
                        f"For a timer: its length in whole seconds (1 to {MAX_TIMER_SECONDS})."
                    ),
                },
                "hour": {
                    "type": "integer",
                    "description": "For an alarm: the hour, 24-hour clock (0 to 23).",
                },
                "minute": {
                    "type": "integer",
                    "description": "For an alarm: the minute (0 to 59).",
                },
                "label": {
                    "type": "string",
                    "description": "A name the person gave it. Never invented.",
                },
            },
        },
        "event": {
            "type": "object",
            "additionalProperties": False,
            "description": (
                "Only for ACTION: a calendar entry or a reminder for a particular "
                "day. Leave out when the day or the time was not said."
            ),
            # Every field is required: strict mode allows only 24 optional
            # parameters in the whole schema, and this schema was already close.
            # What was not said is therefore written as 0 and "" -- see
            # ``_event_entities_from``.
            "required": [
                "title",
                "date",
                "hour",
                "minute",
                "duration_minutes",
                "place",
                "destination",
            ],
            "properties": {
                "destination": {
                    "type": "string",
                    "enum": ["calendar", "unsaid"],
                    "description": (
                        "'calendar' when the person named the calendar; 'unsaid' for a "
                        "plain reminder that named neither the calendar nor a timer or "
                        "alarm, which Pulse then asks about."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": (
                        "What it is, in the person's words, without the request phrase "
                        f"(at most {MAX_EVENT_TITLE_LENGTH} characters)."
                    ),
                },
                "date": {
                    "type": "string",
                    "description": "The local date, YYYY-MM-DD, worked out from today's date.",
                },
                "hour": {
                    "type": "integer",
                    "description": "The hour, 24-hour clock (0 to 23).",
                },
                "minute": {
                    "type": "integer",
                    "description": "The minute (0 to 59); 0 for a whole hour.",
                },
                "duration_minutes": {
                    "type": "integer",
                    "description": (
                        f"The length in minutes ({MIN_EVENT_MINUTES} to {MAX_EVENT_MINUTES}), "
                        "or 0 when no length was said."
                    ),
                },
                "place": {
                    "type": "string",
                    "description": "The place, as named, or an empty string when none was named.",
                },
            },
        },
        "interpreter": {
            "type": "object",
            "additionalProperties": False,
            "description": (
                "Only for ACTION: start the interpreter. Empty when no language was named."
            ),
            "properties": {
                "self_language": {
                    "type": "string",
                    "description": "The language the person speaks, two letters ('hu').",
                },
                "partner_language": {
                    "type": "string",
                    "description": "The other person's language, two letters ('en').",
                },
            },
        },
        "schedule": {
            "type": "object",
            "additionalProperties": False,
            "description": "Only for a schedule question: the days to look at.",
            "required": ["from_date", "to_date"],
            "properties": {
                "from_date": {
                    "type": "string",
                    "description": "The first day to look at, YYYY-MM-DD.",
                },
                "to_date": {
                    "type": "string",
                    "description": "The last day to look at, YYYY-MM-DD.",
                },
            },
        },
        "communication": {
            "type": "object",
            "additionalProperties": False,
            "description": "Only for COMMUNICATION: whom to call or text, and what.",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [CALL_ACTION, SEND_MESSAGE_ACTION],
                },
                "contact": {
                    "type": "string",
                    "description": "The person, as named. Leave out when a number was said.",
                },
                "number": {
                    "type": "string",
                    "description": "A phone number the person said. Never invented.",
                },
                "text": {
                    "type": "string",
                    "description": "For send_message: the message, in the person's words.",
                },
            },
        },
        "summary": {
            "type": "object",
            "additionalProperties": False,
            "description": "Only for SUMMARY: the period the person asked about.",
            "properties": {
                "window_days": {
                    "type": "integer",
                    "description": (
                        f"How many days back, counting today as 1 (1 to {MAX_SUMMARY_WINDOW_DAYS})."
                    ),
                },
            },
        },
    },
    "required": ["request_types", "confidence"],
}

#: Added to the classification instructions in car mode, and only then. It
#: widens ACTION to the cabin controls and says how to read the words that are
#: ambiguous in a car (a seat or a bank, to turn on or to call).
CAR_PROMPT_ADDENDUM: Final = (
    "\n\nCAR MODE. The person is driving and speaks to the car's voice assistant. "
    "ACTION also covers the car's cabin controls: fill vehicle, and leave action, "
    "clock and event out. vehicle.kind is one of: car_climate_set (an exact "
    "temperature: vehicle.temperature in degrees Celsius as plain digits, '22' or "
    "'19.5'); car_climate_adjust (warmer or cooler: vehicle.delta, a signed whole "
    "number of degrees: '+1' for warmer and '-1' for cooler when no amount was said, "
    "'+2' for two degrees warmer); car_fan_adjust (the fan stronger or weaker: "
    "vehicle.delta '+1' or '-1'; Czech 'zesil' and Slovak 'zosilni' mean stronger, "
    "'+1', and 'zeslab' and 'zoslab' mean weaker, '-1'); car_seat_heat (vehicle.seat "
    "'driver' or 'passenger', 'driver' when the person says their own seat or names "
    "none, and vehicle.state 'on' or 'off'); car_defrost (vehicle.target "
    "'windshield', or 'rear' for the rear window; a fogged or misted glass with no "
    "other word is the windshield); car_window (vehicle.window 'driver', "
    "'passenger', 'rear' or 'all', and vehicle.state 'open' or 'closed'); "
    "car_volume_adjust (the audio louder or quieter: vehicle.delta '+1' or '-1'); "
    "car_ac_power (the air conditioning: vehicle.state 'on' or 'off'). Anything "
    "about the sound, volume, music or radio is car_volume_adjust, never the climate "
    "or the fan, in every language ('Sesi kıs' / 'Sesi aç' in Turkish, 'Mach leiser' "
    "in German). Read what the person means, not only what they literally say: 'I am "
    "cold' / 'Fázom' means warmer ('+1'), 'It is too hot' means cooler ('-1'). A "
    "request with no amount is one step; asking back while driving is worse than one "
    "step. A cabin part with a state word and no verb ('every window closed', 'seat "
    "heating on', 'A/C off') is a command to put it in that state, never a "
    "statement: the state word decides whether it opens or closes, turns on or off. "
    "Speech is often transcribed without its verb, in lower case and without "
    "punctuation. Whenever the request is about the cabin, request_types ACTION "
    "always comes with vehicle filled in; ACTION with no vehicle is never an answer. "
    "Fill every vehicle field and write an empty string for a field that does not "
    "apply. A word that can mean a car part or an institution or a person "
    "(Portuguese 'banco' is a seat or a bank, 'liga' is turn on or call) is the car "
    "part when the request is about the cabin; use COMMUNICATION only when someone "
    "is clearly named to call or message. Safety systems (airbags, stability control "
    "or ESP, traction control, brake assist, the engine, the bonnet or hood, "
    "steering) are never a vehicle action: leave vehicle out, and the request is "
    "CONVERSATION. A request that names no control ('Állítsd be.' / 'Set it.') is "
    "CLARIFICATION."
)

#: The car's cabin controls as the provider must return them (car mode only).
#: Every field is required, because strict mode allows only 24 optional
#: parameters in the whole schema: what does not apply is written as "" and
#: ``_vehicle_entities_from`` forwards only the fields the kind uses.
_VEHICLE_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "description": "Only in car mode, for ACTION: a control of the car's cabin.",
    "required": ["kind", "temperature", "delta", "seat", "window", "target", "state"],
    "properties": {
        "kind": {"type": "string", "enum": sorted(CAR_ACTIONS)},
        "temperature": {
            "type": "string",
            "description": "For car_climate_set: degrees Celsius as digits, else an empty string.",
        },
        "delta": {
            "type": "string",
            "description": (
                "For the adjust kinds: a signed whole number such as '+1' or '-2', "
                "else an empty string."
            ),
        },
        "seat": {"type": "string", "enum": ["driver", "passenger", ""]},
        "window": {"type": "string", "enum": ["driver", "passenger", "rear", "all", ""]},
        "target": {"type": "string", "enum": ["windshield", "rear", ""]},
        "state": {"type": "string", "enum": ["on", "off", "open", "closed", ""]},
    },
}

def _car_schema() -> dict[str, Any]:
    """The schema in car mode: the ordinary one plus the vehicle object.

    The ordinary schema already uses all 24 optional parameters strict mode
    allows, so the vehicle object is paid for by making ``kind`` required inside
    ``clock`` and ``communication`` -- an object that is given always has one --
    which leaves one optional parameter free. Built as a copy: the ordinary schema
    is untouched.
    """
    schema = copy.deepcopy(INTENT_SCHEMA)
    schema["properties"]["vehicle"] = copy.deepcopy(_VEHICLE_SCHEMA)
    for name in ("clock", "communication"):
        schema["properties"][name]["required"] = ["kind"]
    return schema


INTENT_SCHEMA_CAR: Final[dict[str, Any]] = _car_schema()

#: Tokens allowed for the extraction itself. The classification needs very
#: few; the budget exists for a memory title and summary in the person's own
#: words, and a larger one would only buy latency.
MAX_EXTRACTION_TOKENS: Final = 512

#: How many times the model is asked about one sentence. The second ask only
#: happens when the first answer had no usable structure (see
#: :func:`_classification_from`); a clean answer costs exactly one call.
MAX_EXTRACTION_ATTEMPTS: Final = 2


def default_intent(text: str) -> Intent:
    """The conservative intent used when understanding is unavailable.

    Identical to what the Brain produced before an extractor existed, so a
    failed extraction leaves the turn exactly as it would have been.
    """
    return Intent(
        goal=text.strip()[:MAX_GOAL_LENGTH],
        request_types=(RequestType.CONVERSATION,),
        confidence=Confidence.LOW,
    )


class ModelIntentExtractor:
    """Classifies a request through the model gateway."""

    __slots__ = ("_gateway", "_max_tokens")

    def __init__(self, gateway: ModelGateway, *, max_tokens: int = MAX_EXTRACTION_TOKENS) -> None:
        self._gateway = gateway
        self._max_tokens = max_tokens

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        """Propose an intent for ``text``.

        Never raises. The caller is mid-turn with a person waiting, so every
        failure resolves to :func:`default_intent` rather than an exception.
        """
        fallback = default_intent(text)
        if not text.strip():
            return fallback

        system = EXTRACTION_PROMPT + CAR_PROMPT_ADDENDUM if context.car_mode else EXTRACTION_PROMPT
        request = ModelRequest(
            messages=(Message(role="user", content=_with_local_time(text, context.local_time)),),
            system=system,
            max_tokens=self._max_tokens,
            requires_structured_output=True,
        )

        for attempt in range(1, MAX_EXTRACTION_ATTEMPTS + 1):
            try:
                document = await self._gateway.structured_output(
                    request, INTENT_SCHEMA_CAR if context.car_mode else INTENT_SCHEMA
                )
            except ModelUnavailableError as error:
                log_event(
                    logger,
                    "intent.extraction_unavailable",
                    level=logging.WARNING,
                    reason=error.unavailability.reason.value,
                )
                return fallback
            except Exception:
                # An adapter or parsing bug must not cost the person their answer.
                logger.exception("Intent extraction failed; falling back.")
                return fallback

            classification = _classification_from(document)
            if classification is not None:
                if attempt > 1:
                    log_event(logger, "intent.extraction_recovered", count=attempt)
                return _intent_from(classification, fallback, car_mode=context.car_mode)
            # The model answered, but not in the shape asked for. Which attempt
            # it was is the only thing logged; the answer itself never is.
            log_event(
                logger, "intent.extraction_malformed", level=logging.WARNING, count=attempt
            )

        return fallback


def _with_local_time(text: str, local_time: datetime | None) -> str:
    """``text``, headed by the person's own date and time when it is known.

    Kept out of the system prompt on purpose: that prompt is identical for every
    request and is cached, and a date inside it would change it every minute.
    The line is plain data the model reads to turn "tomorrow" into a date; the
    request itself follows, unchanged.
    """
    if local_time is None:
        return text
    offset = local_time.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return (
        f"Local date and time of the person: {_WEEKDAYS[local_time.weekday()]}, "
        f"{local_time:%Y-%m-%d %H:%M} (UTC{sign}{hours:02d}:{rest:02d}).\n\n{text}"
    )


def _classification_from(document: object) -> dict[str, Any] | None:
    """The classification inside a model answer, or ``None`` when it has none.

    A usable answer names at least one permitted request type at the top
    level. The model sometimes wraps an otherwise complete answer one level
    down (under ``action``, say); exactly one such wrapped object is accepted.
    Anything else -- nothing usable, or two candidates to choose between -- is
    not guessed at: the caller asks again, then gives up.
    """
    if not isinstance(document, dict):
        return None
    if _request_types_from(document.get("request_types")):
        return document
    wrapped = [
        value
        for value in document.values()
        if isinstance(value, dict) and _request_types_from(value.get("request_types"))
    ]
    return wrapped[0] if len(wrapped) == 1 else None


def _intent_from(document: object, fallback: Intent, *, car_mode: bool = False) -> Intent:
    """Build an Intent from untrusted provider output.

    Anything unrecognised is dropped rather than interpreted. A document that
    yields no permitted request type is not a classification, so the fallback
    stands.
    """
    if not isinstance(document, dict):
        return fallback

    request_types = _request_types_from(document.get("request_types"))
    entities: tuple[Entity, ...] = ()
    vehicle: tuple[Entity, ...] = ()
    if RequestType.MEMORY_UPDATE in request_types:
        entities = _memory_entities_from(document.get("memory"))
        if not entities:
            # A request to remember with nothing usable to remember. Rather
            # than invent a title, the turn is answered as whatever else it
            # was -- and as conversation when it was nothing else.
            request_types = tuple(t for t in request_types if t is not RequestType.MEMORY_UPDATE)
    if RequestType.ACTION in request_types:
        clock = _clock_entities_from(document.get("clock"))
        event = _event_entities_from(
            document.get("event"), calendar_named=_names_the_calendar(fallback.goal)
        )
        calendar = _calendar_entities_from(document.get("schedule"))
        interpreter = _interpreter_entities_from(document.get("interpreter"))
        app = _app_entity_from(document.get("action"))
        # Cabin controls exist only in car mode: outside it the field is not in the
        # schema, and a document that carries one anyway is ignored here.
        vehicle = _vehicle_entities_from(document.get("vehicle")) if car_mode else ()
        if vehicle:
            # In a car a cabin control is the most specific reading, more than an
            # app, a timer or an event the model may also have filled in.
            entities = (*entities, *vehicle)
        elif clock and not (event and _names_the_calendar(fallback.goal)):
            # A timer or alarm is more specific than an app name the model may
            # also have filled in; the clock wins, and the two never both ride.
            # The exception is a person who said "calendar": they chose where it
            # goes, so an event the model also filled in wins over the clock.
            entities = (*entities, *clock)
        elif event:
            # A day and a time is more specific than an app the model may also
            # have named ("calendar"); the event wins.
            entities = (*entities, *event)
        elif calendar:
            # A question about the schedule is a read of the calendar, a more
            # specific reading than an app the model may also have named.
            entities = (*entities, *calendar)
        elif interpreter:
            # "Start the interpreter" may also arrive as an app called
            # "interpreter"; the interpreter is the more specific reading.
            entities = (*entities, *interpreter)
        elif app is None:
            # An action with no app named: nothing the device could do, so
            # the request is answered as whatever else it was.
            request_types = tuple(t for t in request_types if t is not RequestType.ACTION)
        else:
            entities = (*entities, app)
    if vehicle and RequestType.COMMUNICATION in request_types:
        # One request, one meaning: a cabin control wins over a call the model also
        # proposed ("Liga o aquecimento do meu banco" is not a call to the bank).
        request_types = tuple(t for t in request_types if t is not RequestType.COMMUNICATION)
    if RequestType.COMMUNICATION in request_types:
        communication = _communication_entities_from(document.get("communication"))
        if _names_only_a_pronoun(document.get("communication")):
            # "Call him": a real request with nobody named. Ask who instead of
            # answering as conversation or guessing -- and never reach a
            # "contact" that is only a pronoun.
            request_types = (RequestType.CLARIFICATION,)
        elif not communication:
            # Nobody to reach, or a message with no text: nothing the device
            # could confirm, so the request is answered as whatever else it was.
            request_types = tuple(t for t in request_types if t is not RequestType.COMMUNICATION)
        else:
            entities = (*entities, *communication)
    if not request_types:
        return fallback
    if RequestType.SUMMARY in request_types:
        entities = (*entities, *_summary_entities_from(document.get("summary")))

    return Intent(
        goal=fallback.goal,
        request_types=request_types,
        entities=entities,
        confidence=_confidence_from(document.get("confidence")),
    )


#: Which vehicle fields each car action uses, and the entity kind each travels as.
#: The values are checked where the request is built (the orchestrator), not here.
_VEHICLE_FIELDS: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    CAR_CLIMATE_SET_ACTION: (("temperature", DEVICE_TEMPERATURE_KIND),),
    CAR_CLIMATE_ADJUST_ACTION: (("delta", DEVICE_DELTA_KIND),),
    CAR_FAN_ADJUST_ACTION: (("delta", DEVICE_DELTA_KIND),),
    CAR_VOLUME_ADJUST_ACTION: (("delta", DEVICE_DELTA_KIND),),
    CAR_SEAT_HEAT_ACTION: (("seat", DEVICE_SEAT_KIND), ("state", DEVICE_STATE_KIND)),
    CAR_DEFROST_ACTION: (("target", DEVICE_TARGET_KIND),),
    CAR_WINDOW_ACTION: (("window", DEVICE_WINDOW_KIND), ("state", DEVICE_STATE_KIND)),
    CAR_AC_POWER_ACTION: (("state", DEVICE_STATE_KIND),),
}


def _vehicle_entities_from(raw: object) -> tuple[Entity, ...]:
    """Cabin-control entities (car mode), or nothing for an unknown kind.

    Only the fields the kind uses are forwarded, and only when they carry a
    value; whether the values are usable is decided where the request is built.
    """
    if not isinstance(raw, dict):
        return ()
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in CAR_ACTIONS:
        return ()
    entities = [Entity(kind=DEVICE_ACTION_KIND, value=kind)]
    for field_name, entity_kind in _VEHICLE_FIELDS[kind]:
        value = raw.get(field_name)
        if isinstance(value, str) and value.strip():
            entities.append(Entity(kind=entity_kind, value=value.strip()))
    return tuple(entities)


def _app_entity_from(raw: object) -> Entity | None:
    """The app to open as an entity, or ``None`` when nothing usable was named."""
    if not isinstance(raw, dict):
        return None
    app = raw.get("app")
    if not isinstance(app, str):
        return None
    app = " ".join(app.split())
    if not app or len(app) > MAX_APP_NAME_LENGTH:
        return None
    if _is_placeholder(app):
        return None
    return Entity(kind=DEVICE_APP_KIND, value=app)


def _is_placeholder(name: str) -> bool:
    """Whether ``name`` is a stand-in for "no app" rather than an app's name.

    ``<UNKNOWN>``, ``[none]``, ``N/A`` and the like: anything wrapped in angle
    brackets, or one of :data:`NO_APP_PLACEHOLDERS` once case and the
    punctuation around it are set aside.
    """
    text = name.strip()
    if text.startswith("<") and text.endswith(">"):
        return True
    return text.strip(" []()<>{}.,!?:;'\"-_/\\").casefold() in NO_APP_PLACEHOLDERS


def _clock_entities_from(raw: object) -> tuple[Entity, ...]:
    """Timer / alarm entities, or nothing when the request is not actionable.

    A timer needs a length in whole seconds, an alarm an hour; anything out of
    range is dropped whole rather than clamped, because a timer for the wrong
    length is worse than a question. An alarm with an hour and no minute is
    "at six": minute zero. Booleans are refused explicitly -- they are ``int``
    to Python and not a time.
    """
    if not isinstance(raw, dict):
        return ()
    kind = raw.get("kind")
    label = _bounded_text(raw.get("label"), MAX_CLOCK_LABEL_LENGTH)

    if kind == SET_TIMER_ACTION:
        seconds = _whole_number(raw.get("seconds"), 1, MAX_TIMER_SECONDS)
        if seconds is None:
            return ()
        entities = [
            Entity(kind=DEVICE_ACTION_KIND, value=SET_TIMER_ACTION),
            Entity(kind=DEVICE_SECONDS_KIND, value=str(seconds)),
        ]
    elif kind == SET_ALARM_ACTION:
        hour = _whole_number(raw.get("hour"), 0, 23)
        if hour is None:
            return ()
        minute = 0 if raw.get("minute") is None else _whole_number(raw.get("minute"), 0, 59)
        if minute is None:
            return ()
        entities = [
            Entity(kind=DEVICE_ACTION_KIND, value=SET_ALARM_ACTION),
            Entity(kind=DEVICE_HOUR_KIND, value=str(hour)),
            Entity(kind=DEVICE_MINUTE_KIND, value=str(minute)),
        ]
    else:
        return ()

    if label is not None:
        entities.append(Entity(kind=DEVICE_TEXT_KIND, value=label))
    return tuple(entities)


def _names_the_calendar(text: str) -> bool:
    """Whether the request says, in so many words, that it is for the calendar."""
    lowered = text.lower()
    return any(word in lowered for word in CALENDAR_WORDS)


def _event_entities_from(raw: object, calendar_named: bool = False) -> tuple[Entity, ...]:
    """Calendar-event entities, or nothing when the request is not actionable.

    An event needs a title, a real calendar date and a time. Anything missing
    or out of range drops the whole event rather than being repaired: a meeting
    on the wrong day is worse than a question. Whether the moment is in the
    past or too far off is not decided here -- that needs the person's own
    clock, which the orchestrator has.

    Where it goes is the person's to say. An event the model marked ``unsaid``
    becomes a *reminder*, a question to the person (calendar or clock?) rather
    than an entry -- unless the request itself names the calendar, which is
    taken at its word whatever the model marked. A missing or unknown
    destination is read as ``unsaid``: asking is the safe side.
    """
    if not isinstance(raw, dict):
        return ()
    title = _bounded_text(raw.get("title"), MAX_EVENT_TITLE_LENGTH)
    day = _calendar_date(raw.get("date"))
    hour = _whole_number(raw.get("hour"), 0, 23)
    minute = 0 if raw.get("minute") is None else _whole_number(raw.get("minute"), 0, 59)
    if title is None or day is None or hour is None or minute is None:
        return ()
    said = raw.get("duration_minutes")
    if said is None or (isinstance(said, int) and not isinstance(said, bool) and said == 0):
        # Not said. The schema requires the field, so "not said" arrives as 0.
        length: int | None = DEFAULT_EVENT_MINUTES
    else:
        length = _whole_number(said, MIN_EVENT_MINUTES, MAX_EVENT_MINUTES)
    if length is None:
        return ()

    asks_where = raw.get("destination") != "calendar" and not calendar_named
    entities = [
        Entity(
            kind=DEVICE_ACTION_KIND,
            value=CREATE_REMINDER_ACTION if asks_where else CREATE_EVENT_ACTION,
        ),
        Entity(kind=DEVICE_TITLE_KIND, value=title),
        Entity(kind=DEVICE_DATE_KIND, value=day),
        Entity(kind=DEVICE_HOUR_KIND, value=str(hour)),
        Entity(kind=DEVICE_MINUTE_KIND, value=str(minute)),
        Entity(kind=DEVICE_DURATION_KIND, value=str(length)),
    ]
    place = _bounded_text(raw.get("place"), MAX_EVENT_PLACE_LENGTH)
    if place is not None:
        entities.append(Entity(kind=DEVICE_PLACE_KIND, value=place))
    return tuple(entities)


def _calendar_date(raw: object) -> str | None:
    """``raw`` as ``YYYY-MM-DD`` when it is exactly that and a real date."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _calendar_entities_from(raw: object) -> tuple[Entity, ...]:
    """Entities for reading the calendar, or nothing when the window is unusable.

    Two real calendar dates, the first not after the last. Whether the window
    is sensible (not too long, not too far away) needs the person's own clock,
    which the orchestrator has, so that is decided there.
    """
    if not isinstance(raw, dict):
        return ()
    first = _calendar_date(raw.get("from_date"))
    last = _calendar_date(raw.get("to_date"))
    if first is None or last is None or first > last:
        return ()
    return (
        Entity(kind=DEVICE_ACTION_KIND, value=READ_CALENDAR_ACTION),
        Entity(kind=DEVICE_FROM_DATE_KIND, value=first),
        Entity(kind=DEVICE_TO_DATE_KIND, value=last),
    )


def _calendar_date(raw: object) -> str | None:
    """``raw`` as ``YYYY-MM-DD`` when it is exactly that and a real date."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _interpreter_entities_from(raw: object) -> tuple[Entity, ...]:
    """Entities for starting the interpreter, or nothing when it was not asked for.

    An object, even an empty one, is the request: the person need not name a
    language, and the screen then asks or detects. A language is kept only when
    it is one Pulse can interpret, and the two are never the same -- a person
    cannot be translated to themselves -- in which case the other person's is
    dropped, because a wrong direction is worse than an open one.
    """
    if not isinstance(raw, dict):
        return ()
    own = _language_code(raw.get("self_language"))
    other = _language_code(raw.get("partner_language"))
    if own is not None and own == other:
        other = None
    entities = [Entity(kind=DEVICE_ACTION_KIND, value=START_INTERPRETER_ACTION)]
    if own is not None:
        entities.append(Entity(kind=DEVICE_SELF_LANGUAGE_KIND, value=own))
    if other is not None:
        entities.append(Entity(kind=DEVICE_PARTNER_LANGUAGE_KIND, value=other))
    return tuple(entities)


def _language_code(value: object) -> str | None:
    """A supported language's primary code, or ``None`` for anything else."""
    if not isinstance(value, str):
        return None
    code = normalise(value[:MAX_LANGUAGE_TAG_LENGTH])
    return code if code is not None and is_supported(code) else None


def _whole_number(value: object, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def _communication_entities_from(raw: object) -> tuple[Entity, ...]:
    """Call / message entities, or nothing when the request is not actionable.

    Actionable means: a known kind, someone to reach (a contact name or a
    number that looks like one), and -- for a message -- its text. Each value
    is whitespace-normalised and bounded; anything else is dropped whole
    rather than partially, because a half-filled call is a wrong call.
    """
    if not isinstance(raw, dict):
        return ()
    kind = raw.get("kind")
    if kind not in (CALL_ACTION, SEND_MESSAGE_ACTION):
        return ()
    contact = _bounded_text(raw.get("contact"), MAX_CONTACT_LENGTH)
    number = _bounded_text(raw.get("number"), MAX_NUMBER_LENGTH)
    if number is not None and not _looks_like_number(number):
        number = None
    if contact is None and number is None:
        return ()
    text = _bounded_text(raw.get("text"), MAX_MESSAGE_TEXT_LENGTH)
    if kind == SEND_MESSAGE_ACTION and text is None:
        return ()
    entities = [Entity(kind=DEVICE_ACTION_KIND, value=kind)]
    if contact is not None:
        entities.append(Entity(kind=DEVICE_CONTACT_KIND, value=contact))
    if number is not None:
        entities.append(Entity(kind=DEVICE_NUMBER_KIND, value=number))
    if kind == SEND_MESSAGE_ACTION and text is not None:
        entities.append(Entity(kind=DEVICE_TEXT_KIND, value=text))
    return tuple(entities)


def _names_only_a_pronoun(raw: object) -> bool:
    """True for a call or message aimed at a pronoun, with no number given."""
    if not isinstance(raw, dict) or raw.get("kind") not in (CALL_ACTION, SEND_MESSAGE_ACTION):
        return False
    contact = _bounded_text(raw.get("contact"), MAX_CONTACT_LENGTH)
    number = _bounded_text(raw.get("number"), MAX_NUMBER_LENGTH)
    if contact is None or (number is not None and _looks_like_number(number)):
        return False
    return contact.casefold().strip(" .,!?") in PRONOUN_CONTACTS


def _looks_like_number(value: str) -> bool:
    """Digits, with the usual separators and an optional leading plus."""
    digits = [c for c in value if c.isdigit()]
    allowed = set("0123456789 +-()./")
    return len(digits) >= 3 and set(value) <= allowed


def _summary_entities_from(raw: object) -> tuple[Entity, ...]:
    """The summary window as an entity, clamped to the permitted range.

    Absent, malformed or out-of-range input yields no entity; the port then
    uses :data:`DEFAULT_SUMMARY_WINDOW_DAYS`. A bool is rejected explicitly
    because it is an ``int`` to Python but not a number of days.
    """
    if not isinstance(raw, dict):
        return ()
    days = raw.get("window_days")
    if isinstance(days, bool) or not isinstance(days, int):
        return ()
    if not 1 <= days <= MAX_SUMMARY_WINDOW_DAYS:
        return ()
    return (Entity(kind=SUMMARY_WINDOW_KIND, value=str(days)),)


def _request_types_from(raw: object) -> tuple[RequestType, ...]:
    """Keep the permitted types, in a stable order, without duplicates."""
    if not isinstance(raw, list):
        return ()

    kept: list[RequestType] = []
    for value in raw:
        if not isinstance(value, str):
            continue
        try:
            request_type = RequestType(value.strip().upper())
        except ValueError:
            continue
        if request_type in PERMITTED_REQUEST_TYPES and request_type not in kept:
            kept.append(request_type)
    return tuple(kept)


def _memory_entities_from(raw: object) -> tuple[Entity, ...]:
    """Entities carrying ``memory.save`` arguments, or nothing.

    Nothing unless there is a usable title: a non-empty string within the
    tool's limit. An over-long title is refused rather than truncated, because
    a cut title can say something the person did not. Summary and category
    are kept only when valid, and never substitute for a missing title.
    """
    if not isinstance(raw, dict):
        return ()
    title = _bounded_text(raw.get("title"), MAX_MEMORY_TITLE_LENGTH)
    if title is None:
        return ()
    entities = [Entity(MEMORY_TITLE_KIND, title)]
    summary = _bounded_text(raw.get("summary"), MAX_MEMORY_SUMMARY_LENGTH)
    if summary is not None:
        entities.append(Entity(MEMORY_SUMMARY_KIND, summary))
    category = _category_from(raw.get("category"))
    if category is not None:
        entities.append(Entity(MEMORY_CATEGORY_KIND, category.value))
    return tuple(entities)


def _bounded_text(raw: object, limit: int) -> str | None:
    """``raw`` stripped, if it is a non-empty string no longer than ``limit``."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > limit:
        return None
    return text


def _category_from(raw: object) -> MemoryCategory | None:
    if not isinstance(raw, str):
        return None
    try:
        return MemoryCategory(raw.strip().upper())
    except ValueError:
        return None


def _confidence_from(raw: object) -> Confidence:
    """LOW unless the provider clearly said otherwise."""
    if not isinstance(raw, str):
        return Confidence.LOW
    try:
        return Confidence(raw.strip().upper())
    except ValueError:
        return Confidence.LOW


__all__ = [
    "DEFAULT_SUMMARY_WINDOW_DAYS",
    "DEVICE_APP_KIND",
    "EXTRACTION_PROMPT",
    "INTENT_SCHEMA",
    "MAX_SUMMARY_WINDOW_DAYS",
    "MEMORY_CATEGORY_KIND",
    "MEMORY_SUMMARY_KIND",
    "MEMORY_TITLE_KIND",
    "OPEN_APP_ACTION",
    "PERMITTED_REQUEST_TYPES",
    "SUMMARY_WINDOW_KIND",
    "ModelIntentExtractor",
    "default_intent",
]
