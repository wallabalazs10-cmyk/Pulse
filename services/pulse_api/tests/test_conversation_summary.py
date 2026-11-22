"""M11: "summarise my conversation / notes" -- the conversation read behind it.

Covers the routing rule, the extractor's SUMMARY window entity, the port's
reading/windowing/fencing, its map step (condense via the model, truncate
without one), the empty and failure notes in the person's language, and the
orchestrator wiring that puts the excerpts into ``GatheredInformation``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from app.brain import routing
from app.brain.intent import Entity, ExecutionContext, Intent, RequestType, RiskLevel
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.ports import GatheredInformation
from app.brain.routing import BrainCapability
from app.common.database import Database
from app.conversation.brain_port import (
    OMITTED_NOTE,
    BrainConversationPort,
    Excerpt,
    render,
    truncate_to,
    window_days,
)
from app.conversation.extraction import (
    INTENT_SCHEMA,
    MAX_SUMMARY_WINDOW_DAYS,
    PERMITTED_REQUEST_TYPES,
    SUMMARY_WINDOW_KIND,
    _intent_from,
    default_intent,
)
from app.conversation.generation import _build_system_prompt
from app.conversation.repository import Conversation, Turn
from app.model_gateway.contracts import FinishReason, ModelRequest, ModelResponse
from app.model_gateway.gateway import ModelGateway
from app.permissions.capabilities import Capability, PermissionDecision, PermissionState, evaluate
from app.security.injection import FENCE_CLOSE, FENCE_OPEN, UntrustedSource

NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)
USER = uuid4()


# ---------------------------------------------------------------------------
# Routing and extraction
# ---------------------------------------------------------------------------
def test_summary_routes_to_both_reads_without_a_permission() -> None:
    rule = routing.resolve(Intent(request_types=(RequestType.SUMMARY,)))

    assert BrainCapability.CONVERSATION_READ in rule.capabilities
    assert BrainCapability.MEMORY_READ in rule.capabilities
    assert BrainCapability.CONTEXT in rule.capabilities
    assert rule.permissions == frozenset()
    assert rule.risk is RiskLevel.LOW


def test_summary_is_offered_to_the_extractor() -> None:
    assert RequestType.SUMMARY in PERMITTED_REQUEST_TYPES
    assert "SUMMARY" in INTENT_SCHEMA["properties"]["request_types"]["items"]["enum"]
    window = INTENT_SCHEMA["properties"]["summary"]["properties"]["window_days"]
    assert window["type"] == "integer"
    assert str(MAX_SUMMARY_WINDOW_DAYS) in window["description"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"window_days": 7}, ("7",)),
        ({"window_days": 1}, ("1",)),
        ({"window_days": 0}, ()),
        ({"window_days": 8}, ()),
        ({"window_days": True}, ()),
        ({"window_days": "3"}, ()),
        ({"window_days": None}, ()),
        (None, ()),
    ],
)
def test_the_window_entity_is_clamped_to_the_permitted_range(
    raw: object, expected: tuple[str, ...]
) -> None:
    document = {"request_types": ["SUMMARY"], "confidence": "HIGH", "summary": raw}
    intent = _intent_from(document, default_intent("foglald össze"))

    assert intent.request_types == (RequestType.SUMMARY,)
    assert tuple(e.value for e in intent.entities if e.kind == SUMMARY_WINDOW_KIND) == expected


def test_window_days_defaults_to_one_and_clamps() -> None:
    assert window_days(Intent()) == 1
    assert window_days(Intent(entities=(Entity(SUMMARY_WINDOW_KIND, "5"),))) == 5
    assert window_days(Intent(entities=(Entity(SUMMARY_WINDOW_KIND, "99"),))) == 7
    assert window_days(Intent(entities=(Entity(SUMMARY_WINDOW_KIND, "x"),))) == 1


# ---------------------------------------------------------------------------
# Rendering and truncation
# ---------------------------------------------------------------------------
def _conversation(title: str | None, last: datetime) -> Conversation:
    return Conversation(id=uuid4(), title=title, started_at=last, last_activity_at=last)


def _turn(conversation: Conversation, role: str, content: str, at: datetime) -> Turn:
    return Turn(
        id=uuid4(),
        conversation_id=conversation.id,
        role=role,
        content=content,
        language=None,
        created_at=at,
    )


def test_render_is_a_plain_transcript() -> None:
    conversation = _conversation("Trip", NOW)
    text = render(
        Excerpt(
            conversation,
            (
                _turn(conversation, "user", "Let's go to Rome", NOW),
                _turn(conversation, "assistant", "Rome it is.", NOW),
            ),
        )
    )

    assert text == "Conversation: Trip (2026-10-08)\nPerson: Let's go to Rome\nPulse: Rome it is."


def test_truncation_keeps_the_newest_turns_and_says_so() -> None:
    lines = [f"Person: line {i} " + "x" * 40 for i in range(50)]
    text = "Conversation: Long (2026-10-08)\n" + "\n".join(lines)

    kept = truncate_to(text, 120)

    assert kept.splitlines()[0] == "Conversation: Long (2026-10-08)"
    assert kept.splitlines()[1] == OMITTED_NOTE
    assert kept.splitlines()[-1].startswith("Person: line 49")
    assert "line 0 " not in kept
    assert truncate_to("short", 100) == "short"


# ---------------------------------------------------------------------------
# The port, against a fake RLS session
# ---------------------------------------------------------------------------
class _Session:
    """Answers the two repository queries the port issues, from in-memory rows."""

    def __init__(self, conversations: list[Conversation], turns: list[Turn]) -> None:
        self.user_id = USER
        self._conversations = conversations
        self._turns = turns

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        assert "from conversations where id" in query
        for c in self._conversations:
            if c.id == args[0]:
                return _row(c)
        return None

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        if "from conversations" in query:
            ordered = sorted(self._conversations, key=lambda c: c.last_activity_at, reverse=True)
            return [_row(c) for c in ordered[: args[0]]]
        assert "from conversation_turns" in query
        mine = (t for t in self._turns if t.conversation_id == args[0])
        turns = sorted(mine, key=lambda t: t.created_at)
        return [_row(t) for t in turns[: args[1]]]


def _row(record: Conversation | Turn) -> dict[str, Any]:
    return {f.name: getattr(record, f.name) for f in fields(record)}


class _Database:
    def __init__(self, session: _Session, *, fail: bool = False) -> None:
        self._session = session
        self._fail = fail
        self.opened_for: list[UUID | None] = []

    @asynccontextmanager
    async def authenticated_session(self, user_id: UUID | None) -> AsyncIterator[_Session]:
        self.opened_for.append(user_id)
        if self._fail:
            raise RuntimeError("database down")
        yield self._session


class _Gateway:
    def __init__(self, *, text: str = "a digest", fail: bool = False) -> None:
        self.requests: list[ModelRequest] = []
        self._text = text
        self._fail = fail

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self._fail:
            raise RuntimeError("model down")
        return ModelResponse(text=self._text, model_id="fake", finish_reason=FinishReason.COMPLETE)


def _port(
    conversations: list[Conversation],
    turns: list[Turn],
    *,
    gateway: _Gateway | None = None,
    budget: int = 6_000,
    fail: bool = False,
) -> tuple[BrainConversationPort, _Database]:
    database = _Database(_Session(conversations, turns), fail=fail)
    port = BrainConversationPort(
        cast(Database, database),
        USER,
        cast(ModelGateway, gateway) if gateway is not None else None,
        budget_tokens=budget,
        clock=lambda: NOW,
    )
    return port, database


def _context(language: str | None = None, turn_id: UUID | None = None) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=USER, language=language, turn_id=turn_id)


def _intent(days: int | None = None) -> Intent:
    entities = (Entity(SUMMARY_WINDOW_KIND, str(days)),) if days else ()
    return Intent(goal="foglald össze", request_types=(RequestType.SUMMARY,), entities=entities)


async def test_recent_turns_are_fenced_oldest_conversation_first() -> None:
    old = _conversation("Old", NOW - timedelta(days=3))
    new = _conversation("New", NOW - timedelta(hours=1))
    turns = [
        _turn(old, "user", "about the trip", NOW - timedelta(days=3)),
        _turn(new, "user", "about the budget", NOW - timedelta(hours=1)),
        _turn(new, "assistant", "noted", NOW - timedelta(hours=1)),
    ]
    port, database = _port([old, new], turns)

    items = await port.summarise(_intent(7), _context())

    assert database.opened_for == [USER]
    assert len(items) == 2
    opening = f"{FENCE_OPEN} source={UntrustedSource.CONVERSATION.value}"
    assert all(i.startswith(opening) for i in items)
    assert all(i.endswith(FENCE_CLOSE) for i in items)
    assert "Conversation: Old" in items[0] and "about the trip" in items[0]
    assert "Conversation: New" in items[1] and "Pulse: noted" in items[1]


async def test_the_window_excludes_older_turns_and_the_current_request() -> None:
    conversation = _conversation("Mixed", NOW)
    current = _turn(conversation, "user", "summarise today please", NOW)
    turns = [
        _turn(conversation, "user", "yesterday's thing", NOW - timedelta(days=1, hours=1)),
        _turn(conversation, "user", "today's thing", NOW - timedelta(hours=2)),
        current,
    ]
    port, _ = _port([conversation], turns)

    items = await port.summarise(_intent(1), _context(turn_id=current.id))

    assert len(items) == 1
    assert "today's thing" in items[0]
    assert "yesterday's thing" not in items[0]
    assert "summarise today please" not in items[0]


async def test_nothing_in_the_window_is_said_in_the_persons_language() -> None:
    conversation = _conversation("Stale", NOW - timedelta(days=10))
    turns = [_turn(conversation, "user", "long ago", NOW - timedelta(days=10))]
    port, _ = _port([conversation], turns)

    assert await port.summarise(_intent(2), _context("hu")) == (
        "Az elmúlt 2 napból nincs összefoglalható beszélgetés a Pulse-szal.",
    )
    assert await port.summarise(_intent(2), _context()) == (
        "There are no conversations with Pulse in the last 2 day(s) to summarise.",
    )


async def test_a_database_failure_degrades_to_a_note() -> None:
    port, _ = _port([], [], fail=True)

    items = await port.summarise(_intent(), _context("hu"))

    assert items == ("A korábbi beszélgetéseket most nem sikerült elolvasni.",)


async def test_a_long_conversation_is_condensed_by_the_model() -> None:
    conversation = _conversation("Long", NOW)
    turns = [
        _turn(conversation, "user", f"point {i} " + "detail " * 30, NOW - timedelta(minutes=i))
        for i in range(40)
    ]
    gateway = _Gateway(text="They went through forty points.")
    port, _ = _port([conversation], turns, gateway=gateway, budget=400)

    items = await port.summarise(_intent(1), _context("hu"))

    assert len(gateway.requests) == 1
    request = gateway.requests[0]
    assert request.system is not None and "hu" in request.system
    assert request.messages[0].content.startswith(FENCE_OPEN)
    assert len(items) == 1
    assert "They went through forty points." in items[0]
    assert "Conversation: Long" in items[0]
    assert "point 39" not in items[0]


async def test_without_a_model_the_newest_turns_are_kept() -> None:
    conversation = _conversation("Long", NOW)
    turns = [
        _turn(conversation, "user", f"point {i} " + "detail " * 30, NOW - timedelta(minutes=40 - i))
        for i in range(40)
    ]
    port, _ = _port([conversation], turns, gateway=None, budget=400)

    items = await port.summarise(_intent(1), _context())

    assert OMITTED_NOTE in items[0]
    assert "point 39" in items[0]
    assert "point 0 " not in items[0]


async def test_a_failing_model_falls_back_to_truncation() -> None:
    conversation = _conversation("Long", NOW)
    turns = [
        _turn(conversation, "user", f"point {i} " + "detail " * 30, NOW - timedelta(minutes=40 - i))
        for i in range(40)
    ]
    port, _ = _port([conversation], turns, gateway=_Gateway(fail=True), budget=400)

    items = await port.summarise(_intent(1), _context())

    assert OMITTED_NOTE in items[0]
    assert "point 39" in items[0]


async def test_over_budget_the_oldest_conversations_are_dropped_and_counted() -> None:
    conversations = [_conversation(f"C{i}", NOW - timedelta(hours=i)) for i in range(4)]
    turns = [_turn(c, "user", "word " * 100, c.last_activity_at) for c in conversations]
    port, _ = _port(conversations, turns, gateway=None, budget=200)

    items = await port.summarise(_intent(1), _context())

    assert items[-1].endswith("older conversation(s) left out to fit the budget.)")
    assert "Conversation: C0" in items[-2]  # the newest survives


# ---------------------------------------------------------------------------
# Orchestrator wiring and the response prompt
# ---------------------------------------------------------------------------
class _Permissions:
    async def check(self, capability: Capability, scope: Any = None) -> PermissionDecision:
        return evaluate(capability, PermissionState.ALWAYS)


class _Extractor:
    def __init__(self, intent: Intent) -> None:
        self._intent = intent

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        return self._intent


class _RecordingPort:
    def __init__(self) -> None:
        self.calls = 0

    async def summarise(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        self.calls += 1
        return ("an excerpt",)


async def test_a_summary_request_gathers_conversation_excerpts() -> None:
    port = _RecordingPort()
    brain = BrainOrchestrator(
        _Permissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=_Extractor(_intent(3)), conversation=port),
    )

    result = await brain.handle("mi volt a lényeg?", _context())

    assert port.calls == 1
    assert result.information is not None
    assert result.information.conversation == ("an excerpt",)
    assert "conversation" in result.information.sources


async def test_a_plain_conversation_never_reads_old_conversations() -> None:
    port = _RecordingPort()
    brain = BrainOrchestrator(
        _Permissions(),  # type: ignore[arg-type]
        BrainPorts(conversation=port),
    )

    await brain.handle("szia", _context())

    assert port.calls == 0


def test_the_response_prompt_carries_the_excerpts() -> None:
    prompt = _build_system_prompt(GatheredInformation(conversation=("an excerpt",)))

    assert "Excerpts of this person's recent conversations with you:" in prompt
    assert "- an excerpt" in prompt
