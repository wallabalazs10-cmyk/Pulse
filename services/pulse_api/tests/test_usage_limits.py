"""The daily allowance (beta).

A person gets a fixed number of actions per UTC day -- messages and spoken
utterances on one count, files on another. These tests are about what happens
at the edges of that:

* the counter allows exactly the limit and refuses the next one;
* the kinds are counted apart, and a limit of 0 means no limit;
* a fault in the counter lets the request through instead of locking people out;
* the HTTP routes refuse with 429 before doing any work, with a ``Retry-After``;
* a spoken turn says the limit is reached rather than ending the voice session;
* the interpreter refuses an utterance the same way.

The SQL itself (atomic increment, row level security) needs a real database and
is covered where ``TEST_DATABASE_URL`` is set; here the database is a double
with the same contract.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from app.api.dependencies import get_conversation_service, get_current_user_id
from app.brain.events import BrainEvent, EventType
from app.common.config import Settings, get_settings
from app.conversation.errors import ConversationNotFoundError
from app.language.messages import message
from app.usage.limits import (
    DAILY_LIMIT_CODE,
    DAILY_LIMIT_MESSAGE,
    UsageDecision,
    UsageKind,
    UsageLimiter,
    seconds_until_utc_midnight,
)
from app.voice.interpreter import InterpreterSettings, InterpreterTurn
from app.voice.turn import VoiceTurn
from fastapi.testclient import TestClient

from tests.test_voice_interpreter import SESSION, FakeGateway
from tests.test_voice_interpreter import FakeTTS as InterpreterTTS
from tests.test_voice_turn import (
    CONVERSATION,
    REPLY,
    USER,
    FakeConversations,
    FakeTTS,
    completed_stream,
)

NOON = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------
class FakeSession:
    """Answers the limiter's one statement the way the database does."""

    def __init__(self, database: FakeDatabase) -> None:
        self._database = database

    async def fetchrow(self, query: str, kind: str, limit: int) -> dict[str, int] | None:
        assert "usage_daily" in query
        used = self._database.counts.get(kind, 0)
        self._database.statements += 1
        if used >= limit:
            return None
        self._database.counts[kind] = used + 1
        return {"used": used + 1}


class FakeDatabase:
    def __init__(self, *, fails: bool = False) -> None:
        self.counts: dict[str, int] = {}
        self.statements = 0
        self.fails = fails

    @asynccontextmanager
    async def authenticated_session(self, user_id: UUID | None) -> AsyncIterator[FakeSession]:
        if self.fails:
            raise ConnectionError("the database is away")
        yield FakeSession(self)


def settings(turns: int = 3, documents: int = 2) -> Settings:
    return Settings(_env_file=None, usage_daily_turns=turns, usage_daily_documents=documents)


def limiter(database: FakeDatabase | None, **limits: int) -> UsageLimiter:
    return UsageLimiter(database, settings(**limits), clock=lambda: NOON)  # type: ignore[arg-type]


class SpentUsage:
    """A person whose day is used up."""

    def __init__(self, *, allowed: bool = False) -> None:
        self.allowed = allowed
        self.consumed: list[UsageKind] = []

    async def consume(self, kind: UsageKind) -> Any:
        self.consumed.append(kind)
        return UsageDecision(self.allowed, kind, 1, 1, retry_after_seconds=60)


# ---------------------------------------------------------------------------
# The counter
# ---------------------------------------------------------------------------
def test_the_defaults_are_the_agreed_beta_limits() -> None:
    defaults = Settings(_env_file=None)

    assert defaults.usage_daily_turns == 100
    assert defaults.usage_daily_documents == 10


async def test_exactly_the_limit_is_allowed_and_the_next_is_not() -> None:
    database = FakeDatabase()
    counter = limiter(database, turns=3)

    decisions = [await counter.consume(USER, UsageKind.TURN) for _ in range(4)]

    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.used for d in decisions[:3]] == [1, 2, 3]
    assert decisions[3].limit == 3
    assert database.counts == {"turn": 3}


async def test_a_refusal_says_when_to_come_back() -> None:
    counter = limiter(FakeDatabase(), turns=1)
    await counter.consume(USER, UsageKind.TURN)

    refused = await counter.consume(USER, UsageKind.TURN)

    assert refused.allowed is False
    assert refused.retry_after_seconds == 12 * 3600 + 1


async def test_messages_and_files_are_counted_apart() -> None:
    database = FakeDatabase()
    counter = limiter(database, turns=1, documents=1)

    turn = await counter.consume(USER, UsageKind.TURN)
    document = await counter.consume(USER, UsageKind.DOCUMENT)
    second_turn = await counter.consume(USER, UsageKind.TURN)

    assert (turn.allowed, document.allowed, second_turn.allowed) == (True, True, False)
    assert database.counts == {"turn": 1, "document": 1}


async def test_a_limit_of_zero_means_no_limit_and_no_database_work() -> None:
    database = FakeDatabase()
    counter = limiter(database, turns=0, documents=0)

    results = [await counter.consume(USER, UsageKind.TURN) for _ in range(5)]
    results.append(await counter.consume(USER, UsageKind.DOCUMENT))

    assert all(r.allowed for r in results)
    assert database.statements == 0


async def test_without_a_database_nothing_is_counted() -> None:
    decision = await limiter(None).consume(USER, UsageKind.TURN)

    assert decision.allowed is True


async def test_a_fault_in_the_counter_lets_the_request_through(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The application's logger does not propagate; let the capture see it.
    monkeypatch.setattr(logging.getLogger("pulse-api"), "propagate", True)
    counter = limiter(FakeDatabase(fails=True))

    with caplog.at_level("WARNING", logger="pulse-api"):
        decision = await counter.consume(USER, UsageKind.TURN)

    assert decision.allowed is True
    assert any("usage.check_failed" in record.getMessage() for record in caplog.records)
    # Only the kind of use is logged; nobody's id.
    assert str(USER) not in caplog.text


async def test_a_handle_bound_to_one_person_counts_for_them() -> None:
    database = FakeDatabase()
    handle = limiter(database, turns=1).for_user(USER)

    first = await handle.consume(UsageKind.TURN)
    second = await handle.consume(UsageKind.TURN)

    assert (first.allowed, second.allowed) == (True, False)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC), 12 * 3600 + 1),
        (datetime(2026, 11, 28, 23, 59, 59, tzinfo=UTC), 2),
        (datetime(2026, 11, 28, 0, 0, 0, tzinfo=UTC), 24 * 3600 + 1),
    ],
)
def test_the_day_turns_over_at_utc_midnight(moment: datetime, expected: int) -> None:
    assert seconds_until_utc_midnight(moment) == expected


# ---------------------------------------------------------------------------
# The HTTP routes
# ---------------------------------------------------------------------------
GATED = [
    ("POST", f"/v1/conversations/{CONVERSATION}/turns", {"text": "hello"}, "turn"),
    ("POST", f"/v1/conversations/{CONVERSATION}/turns/stream", {"text": "hello"}, "turn"),
    ("POST", "/v1/documents/ask", None, "document"),
    ("POST", "/v1/documents", None, "document"),
    ("POST", f"/v1/documents/{CONVERSATION}/ask", {"question": "what?"}, "document"),
]


class NoSuchConversation:
    """A conversation service that finds nothing: what is left of a request once
    it has got past the allowance."""

    async def run_turn(self, *args: Any, **kwargs: Any) -> Any:
        raise ConversationNotFoundError(str(CONVERSATION))


@pytest.fixture
def signed_in(client: TestClient) -> TestClient:
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[get_current_user_id] = lambda: USER
    overrides[get_conversation_service] = lambda: NoSuchConversation()
    return client


@pytest.mark.parametrize(("method", "path", "body", "kind"), GATED)
def test_a_spent_day_is_refused_with_429_before_any_work(
    signed_in: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    body: dict[str, str] | None,
    kind: str,
) -> None:
    monkeypatch.setenv("USAGE_DAILY_TURNS", "1")
    monkeypatch.setenv("USAGE_DAILY_DOCUMENTS", "1")
    get_settings.cache_clear()
    database = FakeDatabase()
    database.counts = {"turn": 1, "document": 1}
    signed_in.app.state.database = database  # type: ignore[attr-defined]

    response = signed_in.request(method, path, json=body)

    assert response.status_code == 429
    assert response.json() == {
        "detail": {"error": DAILY_LIMIT_CODE, "message": DAILY_LIMIT_MESSAGE, "kind": kind}
    }
    assert int(response.headers["Retry-After"]) >= 1


def test_the_counter_stops_exactly_at_the_limit_over_http(
    signed_in: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("USAGE_DAILY_TURNS", "2")
    get_settings.cache_clear()
    signed_in.app.state.database = FakeDatabase()  # type: ignore[attr-defined]
    path = f"/v1/conversations/{CONVERSATION}/turns"

    codes = [signed_in.post(path, json={"text": "hello"}).status_code for _ in range(3)]

    # The first two get past the allowance and meet the handler (which finds no
    # such conversation); only the third is stopped by the allowance.
    assert codes == [404, 404, 429]


def test_a_missing_database_does_not_turn_a_request_into_an_error(
    signed_in: TestClient,
) -> None:
    signed_in.app.state.database = None  # type: ignore[attr-defined]

    response = signed_in.post(f"/v1/conversations/{CONVERSATION}/turns", json={"text": "hello"})

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Voice
# ---------------------------------------------------------------------------
def voice_turn(usage: SpentUsage | None, conversations: FakeConversations, tts: FakeTTS) -> VoiceTurn:
    return VoiceTurn(
        conversations,  # type: ignore[arg-type]
        tts,
        USER,
        conversation_id=CONVERSATION,
        usage=usage,  # type: ignore[arg-type]
    )


async def spoken(turn: VoiceTurn, language: str) -> list[Any]:
    return [item async for item in turn.respond("what time is it", language=language)]


async def test_a_spoken_turn_over_the_limit_is_answered_aloud_not_as_an_error() -> None:
    conversations = FakeConversations(*completed_stream())
    tts = FakeTTS()

    items = await spoken(voice_turn(SpentUsage(), conversations, tts), "en")

    types = [i.type for i in items if isinstance(i, BrainEvent)]
    assert EventType.ERROR not in types
    assert types[:3] == [
        EventType.RESPONSE_STARTED,
        EventType.TEXT_DELTA,
        EventType.RESPONSE_COMPLETED,
    ]
    assert tts.texts == [message("daily_limit_reached", "en")]
    assert conversations.requests == []


async def test_the_spoken_refusal_follows_the_language_of_the_turn() -> None:
    tts = FakeTTS()

    await spoken(voice_turn(SpentUsage(), FakeConversations(*completed_stream()), tts), "hu")

    assert tts.texts == [message("daily_limit_reached", "hu")]
    assert tts.texts[0] != message("daily_limit_reached", "en")


async def test_a_spoken_turn_within_the_limit_goes_through_and_is_counted() -> None:
    conversations = FakeConversations(*completed_stream())
    tts = FakeTTS()
    usage = SpentUsage(allowed=True)

    await spoken(voice_turn(usage, conversations, tts), "en")

    assert usage.consumed == [UsageKind.TURN]
    assert len(conversations.requests) == 1
    assert tts.texts == [REPLY]


async def test_a_voice_turn_without_an_allowance_is_unchanged() -> None:
    conversations = FakeConversations(*completed_stream())
    tts = FakeTTS()

    await spoken(voice_turn(None, conversations, tts), "en")

    assert len(conversations.requests) == 1


async def test_an_interpreter_utterance_over_the_limit_is_refused_without_translating() -> None:
    gateway = FakeGateway()
    usage = SpentUsage()
    turn = InterpreterTurn(
        gateway,  # type: ignore[arg-type]
        InterpreterTTS(),  # type: ignore[arg-type]
        InterpreterSettings(self_language="hu", partner_language="de", speak=True),
        session_id=SESSION,
        usage=usage,  # type: ignore[arg-type]
    )

    items = [item async for item in turn.respond("Jó napot", language="hu", source_language="hu")]

    errors = [i for i in items if isinstance(i, BrainEvent) and i.type is EventType.ERROR]
    assert [e.payload["message"] for e in errors] == [message("daily_limit_reached", "hu")]
    assert gateway.requests == []
    assert usage.consumed == [UsageKind.TURN]
