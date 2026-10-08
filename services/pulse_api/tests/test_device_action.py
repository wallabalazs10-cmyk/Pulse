"""M12.2: "open Spotify" -- an action the phone performs, not the server.

The extractor keeps ACTION only when an app was named; routing sends it to
``device.action`` with no Pulse permission; the orchestrator emits one
``device_action`` event and a deterministic, localised reply, runs no server
tool and claims no verification of its own; the SSE encoder carries the new
event unchanged.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.api.sse import encode
from app.brain import routing
from app.brain.events import EventType, device_action
from app.brain.intent import (
    DEVICE_APP_KIND,
    OPEN_APP_ACTION,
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
    INTENT_SCHEMA,
    MAX_APP_NAME_LENGTH,
    PERMITTED_REQUEST_TYPES,
    _intent_from,
    default_intent,
)
from app.permissions.capabilities import Capability, PermissionDecision, PermissionState, evaluate

# ---------------------------------------------------------------------------
# Extraction and routing
# ---------------------------------------------------------------------------


def test_action_is_offered_and_needs_an_app() -> None:
    assert RequestType.ACTION in PERMITTED_REQUEST_TYPES
    assert "ACTION" in INTENT_SCHEMA["properties"]["request_types"]["items"]["enum"]
    assert INTENT_SCHEMA["properties"]["action"]["properties"]["app"]["maxLength"] == (
        MAX_APP_NAME_LENGTH
    )


def test_a_named_app_becomes_a_device_entity() -> None:
    document = {
        "request_types": ["ACTION"],
        "confidence": "HIGH",
        "action": {"app": "  Spotify  "},
    }
    intent = _intent_from(document, default_intent("nyisd meg a spotify-t"))

    assert intent.request_types == (RequestType.ACTION,)
    assert intent.entities == (Entity(DEVICE_APP_KIND, "Spotify"),)


def test_an_action_without_an_app_is_dropped() -> None:
    for action in (None, {}, {"app": None}, {"app": "   "}, {"app": 3}, {"app": "x" * 81}):
        document: dict[str, Any] = {
            "request_types": ["ACTION", "CONVERSATION"],
            "confidence": "HIGH",
            "action": action,
        }
        intent = _intent_from(document, default_intent("do something"))
        assert intent.request_types == (RequestType.CONVERSATION,), action
        assert intent.entities == ()


def test_action_routes_to_the_device_without_a_permission() -> None:
    rule = routing.resolve(Intent(request_types=(RequestType.ACTION,)))

    assert BrainCapability.DEVICE_ACTION in rule.capabilities
    assert BrainCapability.TOOLS not in rule.capabilities
    assert rule.permissions == frozenset()
    assert rule.risk is RiskLevel.MEDIUM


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


def _intent(app: str | None = "Spotify", confidence: Confidence = Confidence.HIGH) -> Intent:
    entities = (Entity(DEVICE_APP_KIND, app),) if app else ()
    return Intent(
        goal="open spotify",
        request_types=(RequestType.ACTION,),
        entities=entities,
        confidence=confidence,
    )


def _context(language: str | None = None) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), language=language)


def _brain(intent: Intent, tools: _RecordingTools) -> BrainOrchestrator:
    return BrainOrchestrator(
        _Permissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=_Extractor(intent), tools=tools),
    )


async def test_opening_an_app_emits_one_device_action_and_a_reply() -> None:
    tools = _RecordingTools()
    result = await _brain(_intent(), tools).handle("nyisd meg a spotify-t", _context("hu"))

    assert result.succeeded
    assert result.final_state is BrainState.COMPLETE
    assert tools.calls == []
    types = [e.type for e in result.events]
    assert types.count(EventType.DEVICE_ACTION) == 1
    assert EventType.TOOL_STATUS not in types
    action = next(e for e in result.events if e.type is EventType.DEVICE_ACTION)
    assert action.payload == {"action": OPEN_APP_ACTION, "app": "Spotify"}
    assert result.user_message == "Megnyitom: Spotify."
    assert types.index(EventType.DEVICE_ACTION) < types.index(EventType.TEXT_DELTA)
    codes = result.trace.rationale_codes()
    assert "DEVICE_ACTION_REQUESTED" in codes
    assert "DEVICE_ACTION_VERIFIED_ON_DEVICE" in codes


async def test_the_reply_defaults_to_english() -> None:
    result = await _brain(_intent(), _RecordingTools()).handle("open spotify", _context())

    assert result.user_message == "Opening Spotify."


async def test_streaming_takes_the_same_path() -> None:
    tools = _RecordingTools()
    events = [e async for e in _brain(_intent(), tools).stream("open spotify", _context())]

    types = [e.type for e in events]
    assert tools.calls == []
    assert types[0] is EventType.DEVICE_ACTION
    assert EventType.RESPONSE_STARTED in types
    assert EventType.RESPONSE_COMPLETED is types[-1]
    assert "".join(e.payload.get("text", "") for e in events) == "Opening Spotify."


async def test_an_action_without_an_app_still_stops_for_confirmation() -> None:
    """The pre-M12.2 behaviour for a bare ACTION: no event, no reply, a stop."""
    tools = _RecordingTools()
    result = await _brain(_intent(app=None), tools).handle("turn on the lights", _context())

    assert result.final_state is BrainState.CLARIFICATION
    assert result.succeeded is False
    assert tools.calls == []
    assert EventType.DEVICE_ACTION not in [e.type for e in result.events]


async def test_an_app_next_to_a_memory_write_does_not_half_run() -> None:
    """Mixed writes stop (the existing rule); the phone is not asked either."""
    tools = _RecordingTools()
    intent = Intent(
        goal="remember and open",
        request_types=(RequestType.MEMORY_UPDATE, RequestType.ACTION),
        entities=(Entity("memory.title", "tea"), Entity(DEVICE_APP_KIND, "Spotify")),
        confidence=Confidence.HIGH,
    )

    result = await _brain(intent, tools).handle("remember tea and open spotify", _context())

    assert result.final_state is BrainState.CLARIFICATION
    assert tools.calls == []
    assert EventType.DEVICE_ACTION not in [e.type for e in result.events]


async def test_low_confidence_blocks_opening_an_app() -> None:
    result = await _brain(_intent(confidence=Confidence.LOW), _RecordingTools()).handle(
        "open something", _context()
    )

    assert result.succeeded is False
    assert EventType.DEVICE_ACTION not in [e.type for e in result.events]


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------
def test_the_event_crosses_sse_unchanged() -> None:
    frame = encode(device_action("t-1", action=OPEN_APP_ACTION, app="Spotify"))

    data = '{"trace_id":"t-1","action":"open_app","app":"Spotify"}'
    assert frame == f"event: device_action\ndata: {data}\n\n"
