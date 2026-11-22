"""A timer or an alarm on the phone's own clock (phase 5).

Same shape as "open Spotify" (M12.2): the extractor keeps ACTION only when the
request is complete, the orchestrator emits one ``device_action`` event and a
deterministic localised reply, no server tool runs, and nothing is confirmed
first -- the request itself is the consent, and the clock app is where it is
undone.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.brain.events import EventType
from app.brain.intent import (
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_HOUR_KIND,
    DEVICE_MINUTE_KIND,
    DEVICE_SECONDS_KIND,
    DEVICE_TEXT_KIND,
    SET_ALARM_ACTION,
    SET_TIMER_ACTION,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.states import BrainState
from app.conversation.extraction import (
    INTENT_SCHEMA,
    MAX_TIMER_SECONDS,
    _intent_from,
    default_intent,
)
from app.permissions.capabilities import Capability, PermissionDecision, PermissionState, evaluate


def extract(clock: Any, action: Any = None) -> Intent:
    document: dict[str, Any] = {
        "request_types": ["ACTION", "CONVERSATION"],
        "confidence": "HIGH",
        "clock": clock,
    }
    if action is not None:
        document["action"] = action
    return _intent_from(document, default_intent("x"))


def acted(intent: Intent) -> bool:
    return RequestType.ACTION in intent.request_types


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------
def test_the_schema_offers_a_clock_and_names_its_bounds_to_the_model() -> None:
    """Strict mode takes no range keywords; the bounds are in words, and the code enforces them."""
    clock = INTENT_SCHEMA["properties"]["clock"]["properties"]

    assert set(clock) == {"kind", "seconds", "hour", "minute", "label"}
    assert str(MAX_TIMER_SECONDS) in clock["seconds"]["description"]
    assert "0 to 23" in clock["hour"]["description"]
    assert "0 to 59" in clock["minute"]["description"]


def test_a_timer_becomes_entities() -> None:
    intent = extract({"kind": "set_timer", "seconds": 600})

    assert intent.entities == (
        Entity(DEVICE_ACTION_KIND, SET_TIMER_ACTION),
        Entity(DEVICE_SECONDS_KIND, "600"),
    )


def test_an_alarm_becomes_entities_and_keeps_its_label() -> None:
    intent = extract({"kind": "set_alarm", "hour": 6, "minute": 30, "label": "  edzés "})

    assert intent.entities == (
        Entity(DEVICE_ACTION_KIND, SET_ALARM_ACTION),
        Entity(DEVICE_HOUR_KIND, "6"),
        Entity(DEVICE_MINUTE_KIND, "30"),
        Entity(DEVICE_TEXT_KIND, "edzés"),
    )


def test_an_alarm_at_a_whole_hour_has_minute_zero() -> None:
    intent = extract({"kind": "set_alarm", "hour": 6, "minute": None})

    assert Entity(DEVICE_MINUTE_KIND, "0") in intent.entities


def test_incomplete_or_out_of_range_clocks_are_dropped_whole() -> None:
    bad: list[Any] = [
        None,
        {},
        {"kind": "set_timer"},
        {"kind": "set_timer", "seconds": 0},
        {"kind": "set_timer", "seconds": -5},
        {"kind": "set_timer", "seconds": MAX_TIMER_SECONDS + 1},
        {"kind": "set_timer", "seconds": True},
        {"kind": "set_timer", "seconds": "600"},
        {"kind": "set_alarm"},
        {"kind": "set_alarm", "hour": 24},
        {"kind": "set_alarm", "hour": 6, "minute": 60},
        {"kind": "set_alarm", "hour": False},
        {"kind": "open_the_pod_bay_doors", "seconds": 5},
    ]
    for clock in bad:
        intent = extract(clock)
        assert not acted(intent), clock
        assert intent.entities == (), clock


def test_the_clock_wins_over_an_app_the_model_also_filled_in() -> None:
    intent = extract({"kind": "set_timer", "seconds": 60}, action={"app": "Clock"})

    assert Entity(DEVICE_APP_KIND, "Clock") not in intent.entities
    assert Entity(DEVICE_SECONDS_KIND, "60") in intent.entities


def test_an_app_alone_still_works() -> None:
    intent = extract(None, action={"app": "Spotify"})

    assert intent.entities == (Entity(DEVICE_APP_KIND, "Spotify"),)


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


def intent_of(*entities: Entity) -> Intent:
    return Intent(
        goal="clock",
        request_types=(RequestType.ACTION,),
        entities=entities,
        confidence=Confidence.HIGH,
    )


def timer(seconds: str) -> Intent:
    return intent_of(
        Entity(DEVICE_ACTION_KIND, SET_TIMER_ACTION), Entity(DEVICE_SECONDS_KIND, seconds)
    )


def alarm(hour: str, minute: str, label: str | None = None) -> Intent:
    entities = [
        Entity(DEVICE_ACTION_KIND, SET_ALARM_ACTION),
        Entity(DEVICE_HOUR_KIND, hour),
        Entity(DEVICE_MINUTE_KIND, minute),
    ]
    if label:
        entities.append(Entity(DEVICE_TEXT_KIND, label))
    return intent_of(*entities)


def context(language: str | None = None) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), language=language)


def brain(intent: Intent, tools: _Tools | None = None) -> BrainOrchestrator:
    return BrainOrchestrator(
        _Permissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=_Extractor(intent), tools=tools or _Tools()),
    )


async def test_a_timer_asks_the_phone_and_needs_no_confirmation() -> None:
    tools = _Tools()
    result = await brain(timer("600"), tools).handle("tízperces időzítő", context("hu"))

    assert result.succeeded
    assert result.final_state is BrainState.COMPLETE
    assert tools.calls == []
    actions = [e for e in result.events if e.type is EventType.DEVICE_ACTION]
    assert len(actions) == 1
    assert actions[0].payload == {"action": SET_TIMER_ACTION, "seconds": "600"}
    assert result.user_message == "Beállítom az időzítőt: 10 perc."


async def test_an_alarm_carries_its_time_and_label() -> None:
    result = await brain(alarm("6", "30", "edzés"), _Tools()).handle("wake me", context("en"))

    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload == {
        "action": SET_ALARM_ACTION,
        "hour": "6",
        "minute": "30",
        "label": "edzés",
    }
    assert result.user_message == "Setting an alarm for 06:30."


async def test_a_long_timer_is_spoken_in_hours_and_minutes() -> None:
    result = await brain(timer("5400"), _Tools()).handle("timer", context("hu"))

    assert result.user_message == "Beállítom az időzítőt: 1 óra 30 perc."


async def test_streaming_takes_the_same_path() -> None:
    events = [e async for e in brain(timer("90"), _Tools()).stream("timer", context("en"))]

    assert events[0].type is EventType.DEVICE_ACTION
    assert events[-1].type is EventType.RESPONSE_COMPLETED
    assert "".join(e.payload.get("text", "") for e in events) == "Setting a timer for 1 min 30 s."


async def test_a_malformed_clock_never_reaches_the_phone() -> None:
    """Even if bad values got past the extractor, the orchestrator re-checks."""
    for bad in (timer("0"), timer("ten"), alarm("24", "0"), alarm("6", "60"), alarm("x", "0")):
        result = await brain(bad, _Tools()).handle("clock", context("en"))

        assert EventType.DEVICE_ACTION not in [e.type for e in result.events]
