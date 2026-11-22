"""M12.3: "call Mom" / "text Anna" -- HIGH risk, confirmed on the device.

The extractor keeps COMMUNICATION only when it is actionable (a kind, someone
to reach, and text for a message); routing demands CONTACTS and rates it
HIGH; the orchestrator emits one ``device_action`` carrying
``requires_confirmation`` and answers with a question, never "calling"; a
half-filled request, a low-confidence one or a denied permission all stop
before any event reaches the phone.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from app.brain import routing
from app.brain.events import EventType
from app.brain.intent import (
    CALL_ACTION,
    DEVICE_ACTION_KIND,
    DEVICE_CONTACT_KIND,
    DEVICE_NUMBER_KIND,
    DEVICE_TEXT_KIND,
    SEND_MESSAGE_ACTION,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
    RiskLevel,
)
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.routing import BrainCapability
from app.brain.states import BrainState
from app.conversation.extraction import (
    EXTRACTION_PROMPT,
    INTENT_SCHEMA,
    PERMITTED_REQUEST_TYPES,
    _intent_from,
    default_intent,
)
from app.permissions.capabilities import Capability, PermissionDecision, PermissionState, evaluate

# ---------------------------------------------------------------------------
# Extraction and routing
# ---------------------------------------------------------------------------


def _document(**communication: Any) -> dict[str, Any]:
    return {
        "request_types": ["COMMUNICATION"],
        "confidence": "HIGH",
        "communication": communication,
    }


def test_communication_is_offered_with_its_fields() -> None:
    assert RequestType.COMMUNICATION in PERMITTED_REQUEST_TYPES
    fields = INTENT_SCHEMA["properties"]["communication"]["properties"]
    assert set(fields) == {"kind", "contact", "number", "text"}
    assert CALL_ACTION in fields["kind"]["enum"]
    assert SEND_MESSAGE_ACTION in fields["kind"]["enum"]


def test_a_call_to_a_contact_becomes_device_entities() -> None:
    intent = _intent_from(_document(kind="call", contact="  anya "), default_intent("hívd"))

    assert intent.request_types == (RequestType.COMMUNICATION,)
    assert intent.entities == (
        Entity(DEVICE_ACTION_KIND, CALL_ACTION),
        Entity(DEVICE_CONTACT_KIND, "anya"),
    )


def test_a_message_carries_its_text_and_a_number_is_kept_only_when_it_looks_like_one() -> None:
    intent = _intent_from(
        _document(kind="send_message", contact="Peti", number="+36 30 123 4567", text=" késem "),
        default_intent("írj"),
    )
    assert intent.entities == (
        Entity(DEVICE_ACTION_KIND, SEND_MESSAGE_ACTION),
        Entity(DEVICE_CONTACT_KIND, "Peti"),
        Entity(DEVICE_NUMBER_KIND, "+36 30 123 4567"),
        Entity(DEVICE_TEXT_KIND, "késem"),
    )

    intent = _intent_from(_document(kind="call", number="call me maybe"), default_intent("x"))
    assert intent.request_types == (RequestType.CONVERSATION,)


@pytest.mark.parametrize(
    "communication",
    [
        None,
        {},
        {"kind": "fax", "contact": "anya"},
        {"kind": "call"},
        {"kind": "call", "contact": "   "},
        {"kind": "send_message", "contact": "anya"},
        {"kind": "send_message", "contact": "anya", "text": ""},
        {"kind": "call", "contact": "x" * 81},
    ],
)
def test_an_unactionable_request_is_dropped(communication: object) -> None:
    document = _document()
    document["communication"] = communication
    document["request_types"] = ["COMMUNICATION", "CONVERSATION"]
    intent = _intent_from(document, default_intent("do something"))

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.entities == ()


@pytest.mark.parametrize("pronoun", ["him", "Her", "THEM", "őt", "Neki", "someone", " him. "])
def test_a_call_or_message_aimed_at_a_pronoun_asks_who(pronoun: str) -> None:
    """"Call him" names nobody: the turn asks back, it never calls."""
    for kind, extra in (("call", {}), ("send_message", {"text": "késem"})):
        document = _document(kind=kind, contact=pronoun, **extra)
        document["request_types"] = ["COMMUNICATION", "CONVERSATION"]
        intent = _intent_from(document, default_intent("call him"))

        assert intent.request_types == (RequestType.CLARIFICATION,)
        assert intent.entities == ()


def test_a_pronoun_with_a_real_number_is_still_a_call() -> None:
    intent = _intent_from(
        _document(kind="call", contact="him", number="+36 30 123 4567"),
        default_intent("x"),
    )

    assert intent.request_types == (RequestType.COMMUNICATION,)
    assert Entity(DEVICE_NUMBER_KIND, "+36 30 123 4567") in intent.entities


@pytest.mark.parametrize("name", ["Peti", "Hímes Zoltán", "Itt Ica", "anyukám"])
def test_a_real_name_is_not_mistaken_for_a_pronoun(name: str) -> None:
    intent = _intent_from(_document(kind="call", contact=name), default_intent("x"))

    assert intent.request_types == (RequestType.COMMUNICATION,)
    assert Entity(DEVICE_CONTACT_KIND, name) in intent.entities


def test_the_prompt_teaches_endings_imperatives_pronouns_and_mixed_language() -> None:
    for rule in ("base form", "imperatives and case endings", "A pronoun is not a contact"):
        assert rule in EXTRACTION_PROMPT
    assert "mix languages" in EXTRACTION_PROMPT


def test_communication_routes_to_the_device_as_high_risk_with_contacts() -> None:
    rule = routing.resolve(Intent(request_types=(RequestType.COMMUNICATION,)))

    assert BrainCapability.DEVICE_ACTION in rule.capabilities
    assert BrainCapability.TOOLS not in rule.capabilities
    assert rule.permissions == frozenset({Capability.CONTACTS})
    assert rule.risk is RiskLevel.HIGH
    assert Intent(request_types=(RequestType.COMMUNICATION,)).is_write()


# ---------------------------------------------------------------------------
# The orchestrator
# ---------------------------------------------------------------------------
class _Permissions:
    def __init__(self, granted: bool = True) -> None:
        self._granted = granted

    async def check(self, capability: Capability, scope: Any = None) -> PermissionDecision:
        return evaluate(capability, PermissionState.ALWAYS if self._granted else None)


class _Extractor:
    def __init__(self, intent: Intent) -> None:
        self._intent = intent

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        return self._intent


class _RecordingTools:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        self.calls.append(tool_id)
        return {}

    async def verify(self, tool_id: str, result: dict[str, Any], context: ExecutionContext) -> bool:
        self.calls.append(f"verify:{tool_id}")
        return True


def _call(contact: str | None = "Anya", number: str | None = None) -> Intent:
    entities = [Entity(DEVICE_ACTION_KIND, CALL_ACTION)]
    if contact:
        entities.append(Entity(DEVICE_CONTACT_KIND, contact))
    if number:
        entities.append(Entity(DEVICE_NUMBER_KIND, number))
    return Intent(
        goal="call",
        request_types=(RequestType.COMMUNICATION,),
        entities=tuple(entities),
        confidence=Confidence.HIGH,
    )


def _message(text: str | None = "késem") -> Intent:
    entities = [
        Entity(DEVICE_ACTION_KIND, SEND_MESSAGE_ACTION),
        Entity(DEVICE_CONTACT_KIND, "Peti"),
    ]
    if text:
        entities.append(Entity(DEVICE_TEXT_KIND, text))
    return Intent(
        goal="text",
        request_types=(RequestType.COMMUNICATION,),
        entities=tuple(entities),
        confidence=Confidence.HIGH,
    )


def _context(language: str | None = None) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), language=language)


def _brain(intent: Intent, tools: _RecordingTools, *, granted: bool = True) -> BrainOrchestrator:
    return BrainOrchestrator(
        _Permissions(granted),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=_Extractor(intent), tools=tools),
    )


async def test_a_call_asks_the_device_to_confirm_and_asks_the_person() -> None:
    tools = _RecordingTools()
    result = await _brain(_call(), tools).handle("hívd fel anyát", _context("hu"))

    assert result.succeeded
    assert tools.calls == []
    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload == {
        "action": CALL_ACTION,
        "contact": "Anya",
        "requires_confirmation": True,
    }
    assert result.user_message == "Felhívjam: Anya?"
    assert "DEVICE_ACTION_CONFIRMATION_ON_DEVICE" in result.trace.rationale_codes()


async def test_a_message_carries_the_text_and_asks_in_english_by_default() -> None:
    result = await _brain(_message(), _RecordingTools()).handle("text Peti", _context())

    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload == {
        "action": SEND_MESSAGE_ACTION,
        "contact": "Peti",
        "text": "késem",
        "requires_confirmation": True,
    }
    assert result.user_message == 'Send this to Peti: "késem"?'


async def test_a_number_without_a_contact_is_the_target() -> None:
    brain = _brain(_call(contact=None, number="+36301234567"), _RecordingTools())
    result = await brain.handle("call", _context())

    assert result.user_message == "Call +36301234567?"


async def test_without_the_contacts_permission_nothing_reaches_the_phone() -> None:
    tools = _RecordingTools()
    result = await _brain(_call(), tools, granted=False).handle("hívd fel anyát", _context())

    # A permission explanation is a complete, honest answer, not a failure.
    assert Capability.CONTACTS in result.missing_permissions
    assert EventType.DEVICE_ACTION not in [e.type for e in result.events]


async def test_a_half_filled_request_stops_for_confirmation() -> None:
    """A message with no text cannot be put to the person; the old stop applies."""
    tools = _RecordingTools()
    result = await _brain(_message(text=None), tools).handle("írj Petinek", _context())

    assert result.final_state is BrainState.CLARIFICATION
    assert EventType.DEVICE_ACTION not in [e.type for e in result.events]


async def test_low_confidence_blocks_a_call() -> None:
    intent = Intent(
        goal="call",
        request_types=(RequestType.COMMUNICATION,),
        entities=(Entity(DEVICE_ACTION_KIND, CALL_ACTION), Entity(DEVICE_CONTACT_KIND, "Anya")),
        confidence=Confidence.LOW,
    )
    result = await _brain(intent, _RecordingTools()).handle("call someone", _context())

    assert result.succeeded is False
    assert EventType.DEVICE_ACTION not in [e.type for e in result.events]


async def test_streaming_takes_the_same_path() -> None:
    events = [e async for e in _brain(_call(), _RecordingTools()).stream("call", _context())]

    assert events[0].type is EventType.DEVICE_ACTION
    assert events[0].payload["requires_confirmation"] is True
    assert "".join(e.payload.get("text", "") for e in events) == "Call Anya?"
