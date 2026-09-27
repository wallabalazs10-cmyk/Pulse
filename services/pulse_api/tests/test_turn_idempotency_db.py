"""M8.1 on PostgreSQL -- a turn saves its memory once, and a replay completes the turn.

Requires ``TEST_DATABASE_URL`` (a disposable local database); skipped otherwise.
Reuses the M7.2 write-pipeline harness: the scripted extraction document, the
real orchestrator through ``ConversationService``, and the RLS-scoped readers.

What is proven:

* the same turn executed twice through the Brain saves exactly one memory and
  answers ``Saved:`` both times (get-then-create under the turn-keyed id);
* D1 -- a completed turn replayed by ``turn_id`` streams the stored reply
  back with no model call, no second memory and the same assistant turn;
* D2' -- a turn cut off after its save but before its reply is completed on
  replay from the turn-keyed memory: deterministic ``Saved:`` reply, no model
  call, exactly one assistant turn persisted;
* fallback -- a turn whose first run got nowhere is run again on replay, and
  the write is still turn-idempotent: one memory, one reply;
* two different turns with identical text are two memories; two users with
  identical text are two isolated memories;
* the direct tool route (no turn) is unchanged; a foreign or non-user turn id
  is still refused as already sent.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.brain.events import BrainEvent, EventType
from app.brain.intent import ExecutionContext
from app.brain.states import BrainState
from app.common.config import Settings
from app.common.database import Database
from app.conversation.completion import TurnCompletion
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE
from app.conversation.service import ConversationService, TurnRequest
from app.memory.errors import MemoryNotFoundError
from app.memory.repository import Memory, MemoryRepository
from app.model_gateway.contracts import ModelRequest
from app.tools.builtin.memory_save import MemorySaveTool, turn_memory_id
from tests.test_first_tool_db import _user
from tests.test_memory_write_pipeline_db import (
    DOCUMENT,
    SAVED,
    TEXT,
    TITLE,
    ScriptedModelGateway,
    brain,
    memories_of,
    revisions_of,
    service,
    statuses,
    text,
)
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed turn idempotency tests skipped",
)


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
class BrokenModelGateway(ScriptedModelGateway):
    """A first run that gets nowhere: the extractor itself fails."""

    async def structured_output(self, request: ModelRequest, schema: dict[str, Any]) -> Any:
        self.structured_calls += 1
        raise RuntimeError("provider detail that must stay in the log")


def turn_context(user_id: UUID, turn_id: UUID) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=user_id, turn_id=turn_id)


async def turns_of(
    conversations: ConversationService, user_id: UUID, conversation_id: UUID
) -> list[tuple[str, str]]:
    turns = await conversations.list_turns(user_id, conversation_id)
    return [(t.role, t.content) for t in turns]


async def stream(
    conversations: ConversationService, user_id: UUID, request: TurnRequest
) -> list[BrainEvent]:
    return [e async for e in conversations.stream_turn(user_id, request)]


async def stream_until_saved(
    conversations: ConversationService, user_id: UUID, request: TurnRequest
) -> None:
    """Consume the stream only until the tool reports completion, then drop it.

    This is the cut-off the milestone exists for: the memory has committed,
    the reply has not been persisted, and the client saw no completion.
    """
    events = conversations.stream_turn(user_id, request)
    # The service declares an AsyncIterator; the object is the async generator
    # behind it, and closing it is what delivers the GeneratorExit the service
    # treats as a disconnect. Checked, not assumed.
    assert isinstance(events, AsyncGenerator)
    try:
        async for event in events:
            if event.type is EventType.TOOL_STATUS and event.payload.get("status") == "completed":
                break
    finally:
        await events.aclose()


def replayed(events: list[BrainEvent]) -> bool:
    return any(
        e.type is EventType.RESPONSE_STARTED and bool(e.payload.get("replayed")) for e in events
    )


# ---------------------------------------------------------------------------
# The same turn, executed twice, saves once
# ---------------------------------------------------------------------------
async def test_the_same_turn_executed_twice_saves_exactly_one_memory(database: Database) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    turn_id = uuid4()

    first = await brain(database, model, user_id).handle(TEXT, turn_context(user_id, turn_id))
    second = await brain(database, model, user_id).handle(TEXT, turn_context(user_id, turn_id))

    assert first.final_state is second.final_state is BrainState.COMPLETE
    assert text(first.events) == text(second.events) == SAVED
    assert statuses(second.events) == ["started", "completed"]
    [memory] = await memories_of(database, user_id)
    assert memory.id == turn_memory_id(turn_id)
    assert memory.title == TITLE
    assert await revisions_of(database, user_id) == 1  # the second run wrote nothing


async def test_the_same_turn_with_different_content_is_refused_not_duplicated(
    database: Database,
) -> None:
    user_id = await _user(database)
    turn_id = uuid4()
    await brain(database, ScriptedModelGateway(DOCUMENT), user_id).handle(
        TEXT, turn_context(user_id, turn_id)
    )
    other_document = {**DOCUMENT, "memory": {**DOCUMENT["memory"], "title": "valami más"}}

    result = await brain(database, ScriptedModelGateway(other_document), user_id).handle(
        TEXT, turn_context(user_id, turn_id)
    )

    assert result.final_state is BrainState.FAILURE
    [failure] = [e for e in result.events if e.type is EventType.ERROR]
    assert failure.payload["code"] == "TOOL_FAILED"
    [memory] = await memories_of(database, user_id)
    assert memory.title == TITLE  # the first save stands; nothing was overwritten


# ---------------------------------------------------------------------------
# D1: a completed turn replays its stored reply
# ---------------------------------------------------------------------------
async def test_a_completed_turn_replays_the_stored_reply_without_a_model_call(
    database: Database,
) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    conversations = service(database, model)
    conversation = await conversations.create_conversation(user_id)
    turn_id = uuid4()
    request = TurnRequest(conversation_id=conversation.id, text=TEXT, turn_id=turn_id)

    first = await stream(conversations, user_id, request)
    assert text(first) == SAVED and not replayed(first)
    assert model.structured_calls == 1

    again = await stream(conversations, user_id, request)

    assert replayed(again)
    assert text(again) == SAVED
    assert [e.type for e in again][-1] is EventType.RESPONSE_COMPLETED
    assert model.structured_calls == 1 and model.stream_calls == 0  # no model call at all
    assert await turns_of(conversations, user_id, conversation.id) == [
        (USER_ROLE, TEXT),
        (ASSISTANT_ROLE, SAVED),
    ]
    assert len(await memories_of(database, user_id)) == 1
    async with database.authenticated_session(user_id) as session:
        assistant = await session.fetchval(
            "select id from conversation_turns where conversation_id = $1 and role = $2",
            conversation.id,
            ASSISTANT_ROLE,
        )
    assert assistant == TurnCompletion().assistant_turn_id(turn_id)  # stable, user-turn anchored


# ---------------------------------------------------------------------------
# D2': cut off after the save -> the reply is reconstructed, not regenerated
# ---------------------------------------------------------------------------
async def test_a_turn_cut_off_after_its_save_is_completed_from_the_memory(
    database: Database,
) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    conversations = service(database, model)
    conversation = await conversations.create_conversation(user_id)
    turn_id = uuid4()
    request = TurnRequest(conversation_id=conversation.id, text=TEXT, turn_id=turn_id)

    await stream_until_saved(conversations, user_id, request)
    # The state the milestone is about: memory committed, no reply stored.
    [memory] = await memories_of(database, user_id)
    assert memory.id == turn_memory_id(turn_id)
    assert await turns_of(conversations, user_id, conversation.id) == [(USER_ROLE, TEXT)]

    again = await stream(conversations, user_id, request)

    assert replayed(again)
    assert text(again) == SAVED  # reconstructed from the memory's title
    assert model.structured_calls == 1 and model.stream_calls == 0
    assert await turns_of(conversations, user_id, conversation.id) == [
        (USER_ROLE, TEXT),
        (ASSISTANT_ROLE, SAVED),
    ]
    assert len(await memories_of(database, user_id)) == 1

    # And from now on it is D1.
    third = await stream(conversations, user_id, request)
    assert replayed(third) and text(third) == SAVED
    assert model.structured_calls == 1
    assert len(await turns_of(conversations, user_id, conversation.id)) == 2


# ---------------------------------------------------------------------------
# Fallback: nothing to recover -> the Brain runs again, still idempotently
# ---------------------------------------------------------------------------
async def test_a_turn_that_got_nowhere_is_run_again_on_replay(database: Database) -> None:
    user_id = await _user(database)
    conversation_id: UUID
    turn_id = uuid4()

    broken = BrokenModelGateway(DOCUMENT)
    first_service = service(database, broken)
    conversation = await first_service.create_conversation(user_id)
    conversation_id = conversation.id
    request = TurnRequest(conversation_id=conversation_id, text=TEXT, turn_id=turn_id)
    first = await stream(first_service, user_id, request)
    assert [e.type for e in first][-1] is EventType.ERROR
    assert await memories_of(database, user_id) == []
    assert await turns_of(first_service, user_id, conversation_id) == [(USER_ROLE, TEXT)]

    working = ScriptedModelGateway(DOCUMENT)
    conversations = service(database, working)
    again = await stream(conversations, user_id, request)

    assert not replayed(again)  # a real run, not a recovered one
    assert text(again) == SAVED
    assert working.structured_calls == 1
    [memory] = await memories_of(database, user_id)
    assert memory.id == turn_memory_id(turn_id)
    assert await turns_of(conversations, user_id, conversation_id) == [
        (USER_ROLE, TEXT),
        (ASSISTANT_ROLE, SAVED),
    ]  # one user turn (not a second one), one reply


# ---------------------------------------------------------------------------
# Different turns, different users
# ---------------------------------------------------------------------------
async def test_two_different_turns_with_the_same_text_are_two_memories(
    database: Database,
) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    conversations = service(database, model)
    conversation = await conversations.create_conversation(user_id)

    for _ in range(2):
        events = await stream(
            conversations, user_id, TurnRequest(conversation_id=conversation.id, text=TEXT)
        )
        assert text(events) == SAVED

    memories = await memories_of(database, user_id)
    assert len(memories) == 2 and len({m.id for m in memories}) == 2
    assert len(await turns_of(conversations, user_id, conversation.id)) == 4


async def test_two_users_with_the_same_text_get_isolated_memories(database: Database) -> None:
    alice = await _user(database)
    bob = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    turn_a, turn_b = uuid4(), uuid4()

    await brain(database, model, alice).handle(TEXT, turn_context(alice, turn_a))
    await brain(database, model, bob).handle(TEXT, turn_context(bob, turn_b))

    [mine] = await memories_of(database, alice)
    [theirs] = await memories_of(database, bob)
    assert mine.id == turn_memory_id(turn_a) and theirs.id == turn_memory_id(turn_b)
    assert mine.id != theirs.id
    async with database.authenticated_session(alice) as session:
        assert await session.fetchval("select count(*) from memories") == 1  # RLS: only mine
        with pytest.raises(MemoryNotFoundError):
            await MemoryRepository(session).get(theirs.id)


# ---------------------------------------------------------------------------
# Unchanged: no turn, and a turn id that cannot be this request's
# ---------------------------------------------------------------------------
async def test_the_direct_tool_path_without_a_turn_is_unchanged(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        tool = MemorySaveTool(session)
        no_turn = ExecutionContext(request_id=uuid4(), user_id=user_id)
        first = await tool.run({"title": TITLE}, no_turn)
        second = await tool.run({"title": TITLE}, no_turn)

    memories: list[Memory] = await memories_of(database, user_id)
    assert len(memories) == 2  # two saves, two memories: exactly as before M8.1
    assert first["memory_id"] != second["memory_id"]
    assert UUID(first["memory_id"]) != turn_memory_id(no_turn.request_id)


async def test_a_reply_id_or_foreign_turn_id_is_still_refused(database: Database) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    conversations = service(database, model)
    conversation = await conversations.create_conversation(user_id)
    other_conversation = await conversations.create_conversation(user_id)
    turn_id = uuid4()
    original = TurnRequest(conversation_id=conversation.id, text=TEXT, turn_id=turn_id)
    await stream(conversations, user_id, original)

    as_reply = TurnRequest(
        conversation_id=conversation.id,
        text=TEXT,
        turn_id=TurnCompletion().assistant_turn_id(turn_id),
    )
    elsewhere = TurnRequest(conversation_id=other_conversation.id, text=TEXT, turn_id=turn_id)
    for request in (as_reply, elsewhere):
        events = await stream(conversations, user_id, request)
        [only] = events
        assert only.type is EventType.ERROR
        assert only.payload["code"] == "VALIDATION_ERROR"
        assert "turn_id" in only.payload
    assert model.structured_calls == 1
    assert len(await memories_of(database, user_id)) == 1
