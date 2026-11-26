"""A calendar event on the phone's own calendar (v1 of the actions).

Same shape as the clock (phase 5): the extractor keeps ACTION only when the
request is complete, the orchestrator emits one ``device_action`` event and a
deterministic localised reply, no server tool runs, and nothing is confirmed
first -- the phone opens its calendar with the event filled in and the person
saves it there. What is new is the date: the orchestrator checks it against the
person's *own* clock, because the server runs in UTC and knows neither their
time zone nor what "tomorrow" means to them.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from app.brain.events import EventType
from app.brain.intent import (
    CREATE_EVENT_ACTION,
    CREATE_REMINDER_ACTION,
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_DATE_KIND,
    DEVICE_DURATION_KIND,
    DEVICE_HOUR_KIND,
    DEVICE_MINUTE_KIND,
    DEVICE_PLACE_KIND,
    DEVICE_SECONDS_KIND,
    DEVICE_TITLE_KIND,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.states import BrainState
from app.conversation.extraction import (
    DEFAULT_EVENT_MINUTES,
    EXTRACTION_PROMPT,
    INTENT_SCHEMA,
    MAX_EVENT_MINUTES,
    MAX_EVENT_TITLE_LENGTH,
    MIN_EVENT_MINUTES,
    ModelIntentExtractor,
    _intent_from,
    _with_local_time,
    default_intent,
)
from app.permissions.capabilities import Capability, PermissionDecision, PermissionState, evaluate

#: Sunday 22 November 2026, 17:43 in a UTC+1 time zone.
NOW = datetime(2026, 11, 22, 17, 43, tzinfo=timezone(timedelta(hours=1)))

#: An event the person put in their calendar, in so many words.
GOOD: dict[str, Any] = {
    "title": "fogorvos",
    "date": "2026-11-24",
    "hour": 15,
    "minute": 0,
    "destination": "calendar",
}
#: A plain reminder: no word of where it goes.
UNSAID: dict[str, Any] = {**GOOD, "destination": "unsaid"}


def extract(event: Any, **more: Any) -> Intent:
    document: dict[str, Any] = {
        "request_types": ["ACTION", "CONVERSATION"],
        "confidence": "HIGH",
        "event": event,
        **more,
    }
    return _intent_from(document, default_intent("x"))


def acted(intent: Intent) -> bool:
    return RequestType.ACTION in intent.request_types


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------
def test_the_schema_offers_an_event_and_names_its_format_to_the_model() -> None:
    event = INTENT_SCHEMA["properties"]["event"]["properties"]

    assert set(event) == {
        "title",
        "date",
        "hour",
        "minute",
        "duration_minutes",
        "place",
        "destination",
    }
    assert event["destination"]["enum"] == ["calendar", "unsaid"]
    # Strict mode allows 24 optional parameters in all, and the schema is close to
    # that: inside the event nothing may be optional, so "not said" is 0 and "".
    assert set(INTENT_SCHEMA["properties"]["event"]["required"]) == set(event)
    assert "YYYY-MM-DD" in event["date"]["description"]
    assert "0 to 23" in event["hour"]["description"]
    assert str(MAX_EVENT_MINUTES) in event["duration_minutes"]["description"]


def test_the_prompt_explains_the_event_and_where_the_date_comes_from() -> None:
    assert "event.date" in EXTRACTION_PROMPT
    assert "Local date and time of the person" in EXTRACTION_PROMPT


def test_an_event_becomes_entities() -> None:
    intent = extract({**GOOD, "duration_minutes": 45, "place": "  Rendelő "})

    assert acted(intent)
    assert intent.entities == (
        Entity(DEVICE_ACTION_KIND, CREATE_EVENT_ACTION),
        Entity(DEVICE_TITLE_KIND, "fogorvos"),
        Entity(DEVICE_DATE_KIND, "2026-11-24"),
        Entity(DEVICE_HOUR_KIND, "15"),
        Entity(DEVICE_MINUTE_KIND, "0"),
        Entity(DEVICE_DURATION_KIND, "45"),
        Entity(DEVICE_PLACE_KIND, "Rendelő"),
    )


def test_not_said_arrives_as_zero_and_an_empty_string() -> None:
    """The schema makes every field required, so the model writes what it was not told as 0 and ""."""
    intent = extract({**GOOD, "duration_minutes": 0, "place": ""})

    assert acted(intent)
    assert Entity(DEVICE_DURATION_KIND, str(DEFAULT_EVENT_MINUTES)) in intent.entities
    assert all(entity.kind != DEVICE_PLACE_KIND for entity in intent.entities)


def test_a_whole_hour_with_no_length_gets_minute_zero_and_an_hour() -> None:
    intent = extract({"title": "  edzés ", "date": "2026-11-24", "hour": 9})

    assert Entity(DEVICE_TITLE_KIND, "edzés") in intent.entities
    assert Entity(DEVICE_MINUTE_KIND, "0") in intent.entities
    assert Entity(DEVICE_DURATION_KIND, str(DEFAULT_EVENT_MINUTES)) in intent.entities
    assert all(entity.kind != DEVICE_PLACE_KIND for entity in intent.entities)


BAD_EVENTS: list[Any] = [
    None,
    {},
    {"date": "2026-11-24", "hour": 15},
    {**GOOD, "title": ""},
    {**GOOD, "title": "x" * (MAX_EVENT_TITLE_LENGTH + 1)},
    {**GOOD, "date": None},
    {**GOOD, "date": "holnap"},
    {**GOOD, "date": "2026-13-01"},
    {**GOOD, "date": "2026-02-30"},
    {**GOOD, "date": "2026-1-5"},
    {**GOOD, "date": "20261124"},
    {**GOOD, "hour": None},
    {**GOOD, "hour": 24},
    {**GOOD, "hour": True},
    {**GOOD, "hour": "15"},
    {**GOOD, "minute": 60},
    {**GOOD, "minute": -1},
    {**GOOD, "duration_minutes": MIN_EVENT_MINUTES - 1},
    {**GOOD, "duration_minutes": MAX_EVENT_MINUTES + 1},
    {**GOOD, "duration_minutes": "60"},
    {**GOOD, "duration_minutes": False},
]


@pytest.mark.parametrize("event", BAD_EVENTS, ids=[str(i) for i in range(len(BAD_EVENTS))])
def test_incomplete_or_out_of_range_events_are_dropped_whole(event: Any) -> None:
    intent = extract(event)

    assert not acted(intent)
    assert intent.entities == ()


def test_a_reminder_that_names_no_place_is_a_question_not_an_event() -> None:
    intent = extract({**UNSAID, "duration_minutes": 0, "place": ""})

    assert acted(intent)
    assert Entity(DEVICE_ACTION_KIND, CREATE_REMINDER_ACTION) in intent.entities
    assert Entity(DEVICE_ACTION_KIND, CREATE_EVENT_ACTION) not in intent.entities
    assert Entity(DEVICE_TITLE_KIND, "fogorvos") in intent.entities
    assert Entity(DEVICE_DATE_KIND, "2026-11-24") in intent.entities


@pytest.mark.parametrize("destination", [None, "", "alarm", "clock", 7])
def test_a_missing_or_unknown_destination_is_read_as_unsaid(destination: Any) -> None:
    """Asking is the safe side: anything but "calendar" puts the question to the person."""
    event_with = {**GOOD, "destination": destination}

    intent = extract(event_with)

    assert Entity(DEVICE_ACTION_KIND, CREATE_REMINDER_ACTION) in intent.entities


def test_a_destination_left_out_altogether_is_read_as_unsaid() -> None:
    without = {key: value for key, value in GOOD.items() if key != "destination"}

    assert Entity(DEVICE_ACTION_KIND, CREATE_REMINDER_ACTION) in extract(without).entities


def test_a_request_that_names_the_calendar_is_an_event_whatever_the_model_marked() -> None:
    document = {"request_types": ["ACTION"], "confidence": "HIGH", "event": UNSAID}

    intent = _intent_from(document, default_intent("Írd be a naptáramba holnap háromra."))

    assert Entity(DEVICE_ACTION_KIND, CREATE_EVENT_ACTION) in intent.entities


def test_the_prompt_leaves_the_destination_to_the_person_and_has_pulse_ask() -> None:
    assert "Where a reminder goes is the person's to say" in EXTRACTION_PROMPT
    assert "unsaid" in EXTRACTION_PROMPT


def test_the_prompt_gives_a_reminder_with_no_named_thing_a_plain_title() -> None:
    assert "'Emlékeztető' (in English 'Reminder')" in EXTRACTION_PROMPT


def test_the_clock_wins_over_an_event_the_model_also_filled_in() -> None:
    intent = extract(GOOD, clock={"kind": "set_timer", "seconds": 60})

    assert Entity(DEVICE_SECONDS_KIND, "60") in intent.entities
    assert all(entity.kind != DEVICE_TITLE_KIND for entity in intent.entities)


@pytest.mark.parametrize(
    "request_text",
    [
        "Írd be a naptáramba ma este nyolcra.",
        "Put it in my calendar for tonight at eight.",
        "Trag es in meinen Kalender ein.",
    ],
)
def test_a_person_who_names_the_calendar_gets_the_event_over_a_clock(request_text: str) -> None:
    document = {
        "request_types": ["ACTION"],
        "confidence": "HIGH",
        "event": GOOD,
        "clock": {"kind": "set_timer", "seconds": 60},
    }

    intent = _intent_from(document, default_intent(request_text))

    assert Entity(DEVICE_TITLE_KIND, "fogorvos") in intent.entities
    assert all(entity.kind != DEVICE_SECONDS_KIND for entity in intent.entities)


def test_without_the_word_calendar_the_clock_still_wins() -> None:
    document = {
        "request_types": ["ACTION"],
        "confidence": "HIGH",
        "event": GOOD,
        "clock": {"kind": "set_timer", "seconds": 60},
    }

    intent = _intent_from(document, default_intent("Emlékeztess két óra múlva."))

    assert Entity(DEVICE_SECONDS_KIND, "60") in intent.entities
    assert all(entity.kind != DEVICE_TITLE_KIND for entity in intent.entities)


def test_the_prompt_asks_for_a_time_when_only_a_part_of_the_day_was_said() -> None:
    assert "A part of the day with no clock time" in EXTRACTION_PROMPT
    assert "is not a time" in EXTRACTION_PROMPT


def test_the_prompt_counts_noon_and_midnight_as_clock_times() -> None:
    assert "Noon and midnight are clock times" in EXTRACTION_PROMPT
    assert "péntek délre" in EXTRACTION_PROMPT


def test_the_prompt_sends_a_named_calendar_to_an_event_and_forbids_both() -> None:
    assert "naptár" in EXTRACTION_PROMPT
    assert "it is always an event" in EXTRACTION_PROMPT
    assert "never both" in EXTRACTION_PROMPT


def test_the_event_wins_over_an_app_the_model_also_filled_in() -> None:
    intent = extract(GOOD, action={"app": "Calendar"})

    assert Entity(DEVICE_TITLE_KIND, "fogorvos") in intent.entities
    assert all(entity.kind != DEVICE_APP_KIND for entity in intent.entities)


# ---------------------------------------------------------------------------
# What the model is told about today
# ---------------------------------------------------------------------------
def test_no_local_time_leaves_the_request_exactly_as_it_was() -> None:
    assert _with_local_time("tedd be a naptárba", None) == "tedd be a naptárba"


def test_the_local_time_heads_the_request_with_weekday_date_and_offset() -> None:
    assert _with_local_time("tedd be a naptárba", NOW) == (
        "Local date and time of the person: Sunday, 2026-11-22 17:43 (UTC+01:00).\n\n"
        "tedd be a naptárba"
    )


def test_a_negative_offset_with_minutes_is_written_out() -> None:
    moment = datetime(2026, 11, 22, 12, 0, tzinfo=timezone(timedelta(hours=-5, minutes=-30)))

    assert "(UTC-05:30)" in _with_local_time("x", moment)


class _RecordingGateway:
    def __init__(self) -> None:
        self.request: Any = None

    async def structured_output(self, request: Any, schema: dict[str, Any]) -> dict[str, Any]:
        self.request = request
        return {"request_types": ["CONVERSATION"], "confidence": "HIGH"}


async def test_the_extractor_tells_the_model_what_day_it_is_outside_the_cached_prompt() -> None:
    gateway = _RecordingGateway()
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]
    context = ExecutionContext(request_id=uuid4(), user_id=uuid4(), local_time=NOW)

    await extractor.extract("tedd be a naptárba", context)

    content = gateway.request.messages[0].content
    assert content.startswith("Local date and time of the person: Sunday, 2026-11-22 17:43")
    assert content.endswith("tedd be a naptárba")
    assert gateway.request.system == EXTRACTION_PROMPT
    assert "17:43" not in gateway.request.system


async def test_without_a_local_time_the_extractor_sends_the_text_alone() -> None:
    gateway = _RecordingGateway()
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    await extractor.extract("tedd be a naptárba", ExecutionContext(request_id=uuid4(), user_id=uuid4()))

    assert gateway.request.messages[0].content == "tedd be a naptárba"


# ---------------------------------------------------------------------------
# The orchestrator
# ---------------------------------------------------------------------------
class _Permissions:
    async def check(self, capability: Capability, scope: Any = None) -> PermissionDecision:
        return evaluate(capability, PermissionState.ALWAYS)


class _Extractor:
    def __init__(self, intent: Intent) -> None:
        self._intent = intent

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        return self._intent


class _Tools:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: Any
    ) -> dict[str, Any]:
        self.calls.append(tool_id)
        return {}

    async def verify(self, tool_id: str, result: dict[str, Any], context: Any) -> bool:
        self.calls.append(f"verify:{tool_id}")
        return True


def event(
    title: str = "fogorvos",
    day: str = "2026-11-24",
    hour: str = "15",
    minute: str = "0",
    length: str = "60",
    place: str | None = None,
) -> Intent:
    entities = [
        Entity(DEVICE_ACTION_KIND, CREATE_EVENT_ACTION),
        Entity(DEVICE_TITLE_KIND, title),
        Entity(DEVICE_DATE_KIND, day),
        Entity(DEVICE_HOUR_KIND, hour),
        Entity(DEVICE_MINUTE_KIND, minute),
        Entity(DEVICE_DURATION_KIND, length),
    ]
    if place:
        entities.append(Entity(DEVICE_PLACE_KIND, place))
    return Intent(
        goal="event",
        request_types=(RequestType.ACTION,),
        entities=tuple(entities),
        confidence=Confidence.HIGH,
    )


def context(language: str | None = None, now: datetime | None = NOW) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), language=language, local_time=now)


def brain(intent: Intent, tools: _Tools | None = None) -> BrainOrchestrator:
    return BrainOrchestrator(
        _Permissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=_Extractor(intent), tools=tools or _Tools()),
    )


def device_actions(events: Any) -> list[Any]:
    return [e for e in events if e.type is EventType.DEVICE_ACTION]


async def test_an_event_asks_the_phone_and_needs_no_confirmation() -> None:
    tools = _Tools()
    result = await brain(event(), tools).handle("tedd be a naptárba", context("hu"))

    assert result.succeeded
    assert result.final_state is BrainState.COMPLETE
    assert tools.calls == []
    actions = device_actions(result.events)
    assert len(actions) == 1
    assert actions[0].payload == {
        "action": CREATE_EVENT_ACTION,
        "title": "fogorvos",
        "start": "2026-11-24T15:00",
        "duration_minutes": "60",
    }
    assert result.user_message == "Megnyitom a naptárat: fogorvos, november 24., kedd 15:00."


async def test_the_reply_is_in_the_persons_language() -> None:
    result = await brain(event(title="dentist"), _Tools()).handle("add it", context("en"))

    assert result.user_message == "Opening your calendar: dentist, Tuesday, November 24 at 15:00."


async def test_a_place_and_a_length_travel_with_the_event() -> None:
    result = await brain(event(length="45", place="Rendelő"), _Tools()).handle("x", context("hu"))

    payload = device_actions(result.events)[0].payload
    assert payload["duration_minutes"] == "45"
    assert payload["place"] == "Rendelő"


async def test_streaming_takes_the_same_path() -> None:
    events = [e async for e in brain(event(title="dentist"), _Tools()).stream("x", context("en"))]

    assert events[0].type is EventType.DEVICE_ACTION
    assert events[-1].type is EventType.RESPONSE_COMPLETED
    assert "".join(e.payload.get("text", "") for e in events) == (
        "Opening your calendar: dentist, Tuesday, November 24 at 15:00."
    )


async def test_without_the_persons_clock_there_is_no_event() -> None:
    """No local time, no way to tell what "tomorrow" meant: the phone is not asked."""
    result = await brain(event(), _Tools()).handle("tedd be", context("hu", now=None))

    assert device_actions(result.events) == []


async def test_an_event_in_the_past_never_reaches_the_phone() -> None:
    for day, hour, minute in (
        ("2026-11-21", "15", "0"),  # yesterday
        ("2026-11-22", "17", "30"),  # thirteen minutes ago
    ):
        result = await brain(event(day=day, hour=hour, minute=minute), _Tools()).handle(
            "x", context("en")
        )

        assert device_actions(result.events) == [], (day, hour, minute)


async def test_a_moment_just_gone_still_counts_as_now() -> None:
    """Five minutes of grace: 17:40 said at 17:43 is the moment the person meant."""
    result = await brain(event(day="2026-11-22", hour="17", minute="40"), _Tools()).handle(
        "x", context("en")
    )

    assert device_actions(result.events)[0].payload["start"] == "2026-11-22T17:40"


async def test_an_event_more_than_a_year_away_is_a_misheard_date() -> None:
    far = await brain(event(day="2027-11-24"), _Tools()).handle("x", context("en"))
    near = await brain(event(day="2027-11-22"), _Tools()).handle("x", context("en"))

    assert device_actions(far.events) == []
    assert len(device_actions(near.events)) == 1


async def test_the_comparison_is_on_the_persons_own_wall_clock() -> None:
    """The same instant in another time zone is another local time, and another today."""
    new_york = datetime(2026, 11, 22, 11, 43, tzinfo=timezone(timedelta(hours=-5)))

    # 17:00 on the 22nd has already passed in UTC+1 (17:43) -- but not in New York (11:43).
    here = await brain(event(day="2026-11-22", hour="17"), _Tools()).handle("x", context("en"))
    there = await brain(event(day="2026-11-22", hour="17"), _Tools()).handle(
        "x", context("en", now=new_york)
    )

    assert device_actions(here.events) == []
    assert len(device_actions(there.events)) == 1


async def test_malformed_values_never_reach_the_phone() -> None:
    """Even if bad values got past the extractor, the orchestrator re-checks."""
    for bad in (
        event(title=""),
        event(day="2026-02-30"),
        event(day="holnap"),
        event(hour="24"),
        event(minute="60"),
        event(hour="x"),
        event(length="x"),
    ):
        result = await brain(bad, _Tools()).handle("x", context("en"))

        assert device_actions(result.events) == []


# ---------------------------------------------------------------------------
# A reminder: where it goes is the person's to say
# ---------------------------------------------------------------------------
def reminder(
    title: str = "fogorvos",
    day: str = "2026-11-24",
    hour: str = "15",
    minute: str = "0",
) -> Intent:
    base = event(title=title, day=day, hour=hour, minute=minute)
    entities = tuple(
        Entity(DEVICE_ACTION_KIND, CREATE_REMINDER_ACTION) if e.kind == DEVICE_ACTION_KIND else e
        for e in base.entities
    )
    return Intent(
        goal="reminder",
        request_types=(RequestType.ACTION,),
        entities=entities,
        confidence=Confidence.HIGH,
    )


async def test_a_reminder_asks_the_phone_to_put_the_question_and_waits_for_the_answer() -> None:
    tools = _Tools()
    result = await brain(reminder(), tools).handle("emlékeztess a fogorvosra", context("hu"))

    assert result.succeeded
    assert tools.calls == []
    actions = device_actions(result.events)
    assert len(actions) == 1
    assert actions[0].payload == {
        "action": CREATE_REMINDER_ACTION,
        "title": "fogorvos",
        "start": "2026-11-24T15:00",
        "requires_confirmation": True,
    }
    assert result.user_message == (
        "Hová tegyem: fogorvos, november 24., kedd 15:00? "
        "Naptárba, az órába, vagy Pulse-emlékeztetőnek?"
    )


async def test_the_question_is_in_the_persons_language() -> None:
    result = await brain(reminder(title="dentist"), _Tools()).handle("remind me", context("en"))

    assert result.user_message == (
        "Where should I put dentist, Tuesday, November 24 at 15:00? "
        "In your calendar, in the clock, or as a Pulse reminder?"
    )


async def test_a_reminder_carries_no_length_and_no_place() -> None:
    result = await brain(reminder(), _Tools()).handle("x", context("hu"))

    payload = device_actions(result.events)[0].payload
    assert "duration_minutes" not in payload
    assert "place" not in payload


async def test_a_reminder_is_checked_like_an_event() -> None:
    """No local time, a past moment, a date over a year away, or bad values: no question either."""
    for bad, now in (
        (reminder(), None),
        (reminder(day="2026-11-21"), NOW),
        (reminder(day="2027-11-24"), NOW),
        (reminder(title=""), NOW),
        (reminder(hour="24"), NOW),
        (reminder(day="holnap"), NOW),
    ):
        result = await brain(bad, _Tools()).handle("x", context("en", now=now))

        assert device_actions(result.events) == []
