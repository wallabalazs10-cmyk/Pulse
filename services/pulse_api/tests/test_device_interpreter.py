"""Starting the interpreter by voice or text (M13.3).

Same shape as a timer or "open Spotify": the extractor keeps ACTION only for a
request it can act on, the orchestrator emits one ``device_action`` event and a
deterministic localised reply, no server tool runs, and nothing is confirmed
first -- it opens Pulse's own screen, which asks for the microphone itself.
Languages ride along as two-letter codes, and only ones Pulse can interpret.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from app.brain.events import EventType
from app.brain.intent import (
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_PARTNER_LANGUAGE_KIND,
    DEVICE_SECONDS_KIND,
    DEVICE_SELF_LANGUAGE_KIND,
    START_INTERPRETER_ACTION,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.states import BrainState
from app.conversation.extraction import (
    EXTRACTION_PROMPT,
    INTENT_SCHEMA,
    _intent_from,
    default_intent,
)
from app.permissions.capabilities import Capability, PermissionDecision, PermissionState, evaluate

START = Entity(DEVICE_ACTION_KIND, START_INTERPRETER_ACTION)


def extract(interpreter: Any, **more: Any) -> Intent:
    document: dict[str, Any] = {
        "request_types": ["ACTION"],
        "confidence": "HIGH",
        "interpreter": interpreter,
        **more,
    }
    return _intent_from(document, default_intent("x"))


def acted(intent: Intent) -> bool:
    return RequestType.ACTION in intent.request_types


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------
def test_the_schema_offers_the_interpreter_with_its_two_languages() -> None:
    interpreter = INTENT_SCHEMA["properties"]["interpreter"]

    assert set(interpreter["properties"]) == {"self_language", "partner_language"}
    assert interpreter["additionalProperties"] is False
    assert "interpreter" in EXTRACTION_PROMPT


def test_the_prompt_keeps_a_one_off_translation_apart_from_the_interpreter() -> None:
    """Translating one sentence must not open the microphone."""
    assert "Saying or translating one sentence is not starting it" in EXTRACTION_PROMPT


def test_both_languages_become_entities() -> None:
    intent = extract({"self_language": "hu", "partner_language": "en"})

    assert acted(intent)
    assert intent.entities == (
        START,
        Entity(DEVICE_SELF_LANGUAGE_KIND, "hu"),
        Entity(DEVICE_PARTNER_LANGUAGE_KIND, "en"),
    )


def test_an_empty_object_is_a_request_with_no_language_named() -> None:
    intent = extract({})

    assert acted(intent)
    assert intent.entities == (START,)


def test_a_language_tag_is_reduced_to_its_primary_code() -> None:
    intent = extract({"self_language": " HU-hu ", "partner_language": "en_GB"})

    assert Entity(DEVICE_SELF_LANGUAGE_KIND, "hu") in intent.entities
    assert Entity(DEVICE_PARTNER_LANGUAGE_KIND, "en") in intent.entities


@pytest.mark.parametrize("value", ["English", "xx", "", "   ", 7, None, ["en"], True])
def test_a_language_that_is_not_one_pulse_can_interpret_is_dropped(value: Any) -> None:
    intent = extract({"self_language": "hu", "partner_language": value})

    assert intent.entities == (START, Entity(DEVICE_SELF_LANGUAGE_KIND, "hu"))


def test_the_same_language_twice_keeps_only_the_first() -> None:
    intent = extract({"self_language": "hu", "partner_language": "hu"})

    assert intent.entities == (START, Entity(DEVICE_SELF_LANGUAGE_KIND, "hu"))


@pytest.mark.parametrize("raw", [None, "yes", ["en"], 3, True])
def test_anything_that_is_not_an_object_is_not_a_request(raw: Any) -> None:
    intent = extract(raw)

    assert not acted(intent)
    assert intent.entities == ()


def test_the_interpreter_wins_over_an_app_the_model_also_filled_in() -> None:
    intent = extract({"partner_language": "en"}, action={"app": "tolmács"})

    assert Entity(DEVICE_APP_KIND, "tolmács") not in intent.entities
    assert START in intent.entities


def test_a_clock_wins_over_the_interpreter() -> None:
    intent = extract({}, clock={"kind": "set_timer", "seconds": 60})

    assert START not in intent.entities
    assert Entity(DEVICE_SECONDS_KIND, "60") in intent.entities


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


def interpreter_intent(own: str | None = None, other: str | None = None) -> Intent:
    entities = [START]
    if own is not None:
        entities.append(Entity(DEVICE_SELF_LANGUAGE_KIND, own))
    if other is not None:
        entities.append(Entity(DEVICE_PARTNER_LANGUAGE_KIND, other))
    return Intent(
        goal="interpreter",
        request_types=(RequestType.ACTION,),
        entities=tuple(entities),
        confidence=Confidence.HIGH,
    )


def context(language: str | None = None) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), language=language)


def brain(intent: Intent, tools: _Tools | None = None) -> BrainOrchestrator:
    return BrainOrchestrator(
        _Permissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=_Extractor(intent), tools=tools or _Tools()),
    )


async def test_the_phone_is_asked_to_open_the_interpreter_without_confirmation() -> None:
    tools = _Tools()
    result = await brain(interpreter_intent("hu", "en"), tools).handle("tolmács", context("hu"))

    assert result.succeeded
    assert result.final_state is BrainState.COMPLETE
    assert tools.calls == []
    actions = [e for e in result.events if e.type is EventType.DEVICE_ACTION]
    assert len(actions) == 1
    assert actions[0].payload == {
        "action": START_INTERPRETER_ACTION,
        "self_language": "hu",
        "partner_language": "en",
    }
    assert result.user_message == "Megnyitom a tolmácsot."


async def test_with_no_language_named_only_the_action_is_sent() -> None:
    result = await brain(interpreter_intent(), _Tools()).handle("interpreter", context("en"))

    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload == {"action": START_INTERPRETER_ACTION}
    assert result.user_message == "Opening the interpreter."


async def test_streaming_takes_the_same_path() -> None:
    events = [
        e async for e in brain(interpreter_intent(None, "de"), _Tools()).stream("x", context("en"))
    ]

    assert events[0].type is EventType.DEVICE_ACTION
    assert events[0].payload["partner_language"] == "de"
    assert events[-1].type is EventType.RESPONSE_COMPLETED
    assert "".join(e.payload.get("text", "") for e in events) == "Opening the interpreter."


async def test_a_language_pulse_cannot_interpret_never_reaches_the_phone() -> None:
    """Even if a bad code got past the extractor, the orchestrator re-checks."""
    result = await brain(interpreter_intent("hu", "xx"), _Tools()).handle("x", context("en"))

    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload["self_language"] == "hu"
    assert "partner_language" not in action.payload


async def test_two_identical_languages_send_only_the_first() -> None:
    result = await brain(interpreter_intent("hu", "hu"), _Tools()).handle("x", context("en"))

    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload["self_language"] == "hu"
    assert "partner_language" not in action.payload
