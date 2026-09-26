"""The explicit memory write, end to end, against PostgreSQL (M7.2 Step 4).

Everything below the model is real: the conversation service builds the Brain
exactly as a turn does (``ConversationService._build_brain``), so the run goes

    ModelIntentExtractor -> BrainOrchestrator -> _SessionScopedPermissions
    -> _SessionScopedToolPort -> authenticated_session(user_id)
    -> ToolGateway -> PermissionCenter -> memory.save -> PostgreSQL

The only stand-in is the model gateway, which returns a scripted structured
document for extraction and counts any attempt to generate a reply. No
external API is called.

Uses the disposable database from ``TEST_DATABASE_URL`` and the same harness
as the other ``*_db.py`` modules: migrations are re-applied for this module,
``_assert_disposable`` refuses anything that is not a local or ``test``
database, and every test creates its own users so row counts are exact.
"""

from __future__ import annotations

import asyncio
import copy
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.brain.errors import ToolFailed
from app.brain.events import BrainEvent, ErrorCode, EventType
from app.brain.intent import ExecutionContext, RequestType
from app.brain.orchestrator import BrainOrchestrator
from app.brain.states import BrainState
from app.common.config import Settings
from app.common.database import Database
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE
from app.conversation.service import ConversationService, TurnRequest, _SessionScopedToolPort
from app.memory.errors import MemoryNotFoundError
from app.memory.repository import Memory, MemoryCategory, MemoryRepository, MemorySource
from app.model_gateway.contracts import ModelRequest
from app.permissions.capabilities import Capability
from app.tools.builtin.memory_save import MemorySaveTool
from tests.test_first_tool_db import _user
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed pipeline tests skipped",
)

TEXT = "Jegyezd meg, hogy szeretem a teát."
TITLE = "szeretem a teát"
SUMMARY = "főleg a zöld teát"
SAVED = f"Saved: {TITLE}"

#: The structured document the extractor receives -- the Step 3 contract.
DOCUMENT: dict[str, Any] = {
    "request_types": ["MEMORY_UPDATE"],
    "confidence": "HIGH",
    "memory": {"title": TITLE, "summary": SUMMARY, "category": "PREFERENCE"},
}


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


class ScriptedModelGateway:
    """Stands in for the model gateway and nothing else.

    ``structured_output`` returns the scripted extraction. ``stream_events`` is
    the reply generator's call: a verified save answers deterministically, so
    any call to it is a second model call and is counted.
    """

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.structured_calls = 0
        self.stream_calls = 0
        self.reply: list[BrainEvent] = []

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        self.structured_calls += 1
        return copy.deepcopy(self.document)

    async def stream_events(
        self, request: ModelRequest, trace_id: str, *, response_mode: str = "TEXT"
    ) -> AsyncIterator[BrainEvent]:
        self.stream_calls += 1
        for event in self.reply:
            yield event


def service(database: Database, model: ScriptedModelGateway) -> ConversationService:
    return ConversationService(database, model)  # type: ignore[arg-type]


def brain(database: Database, model: ScriptedModelGateway, user_id: UUID) -> BrainOrchestrator:
    """The orchestrator a real turn gets, for ``user_id``."""
    orchestrator = service(database, model)._build_brain(user_id, [])
    assert isinstance(orchestrator._ports.tools, _SessionScopedToolPort)
    return orchestrator


def context(user_id: UUID) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=user_id)


def statuses(events: list[BrainEvent] | tuple[BrainEvent, ...]) -> list[str]:
    return [str(e.payload["status"]) for e in events if e.type is EventType.TOOL_STATUS]


def text(events: list[BrainEvent] | tuple[BrainEvent, ...]) -> str:
    return "".join(str(e.payload["text"]) for e in events if e.type is EventType.TEXT_DELTA)


async def memories_of(database: Database, user_id: UUID) -> list[Memory]:
    """The user's memories, read under RLS as that user, tombstones included."""
    async with database.authenticated_session(user_id) as session:
        return await MemoryRepository(session).list_memories(include_deleted=True)


async def revisions_of(database: Database, user_id: UUID) -> int:
    async with database.authenticated_session(user_id) as session:
        return int(await session.fetchval("select count(*) from memory_revisions") or 0)


async def assert_the_saved_memory(database: Database, user_id: UUID) -> None:
    [memory] = await memories_of(database, user_id)
    assert memory.title == TITLE
    assert memory.summary == SUMMARY
    assert memory.category is MemoryCategory.PREFERENCE
    assert memory.source_type is MemorySource.EXPLICIT
    assert memory.deleted_at is None
    async with database.authenticated_session(user_id) as session:
        owner = await session.fetchval("select user_id from memories where id = $1", memory.id)
    assert owner == user_id


# ---------------------------------------------------------------------------
# The real pipeline saves exactly one memory
# ---------------------------------------------------------------------------
async def test_handle_saves_the_memory_in_postgres(database: Database) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)

    result = await brain(database, model, user_id).handle(TEXT, context(user_id))

    assert result.intent is not None
    assert result.intent.request_types == (RequestType.MEMORY_UPDATE,)
    assert result.final_state is BrainState.COMPLETE
    assert result.user_message == SAVED
    assert text(result.events) == SAVED
    assert statuses(result.events) == ["started", "completed"]
    assert [e.type for e in result.events][-1] is EventType.RESPONSE_COMPLETED
    assert model.structured_calls == 1
    assert model.stream_calls == 0
    await assert_the_saved_memory(database, user_id)
    assert await revisions_of(database, user_id) == 1


async def test_stream_saves_the_memory_in_postgres(database: Database) -> None:
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)

    events = [e async for e in brain(database, model, user_id).stream(TEXT, context(user_id))]

    assert text(events) == SAVED
    assert statuses(events) == ["started", "completed"]
    assert [e.type for e in events].count(EventType.RESPONSE_COMPLETED) == 1
    assert [e.type for e in events][-1] is EventType.RESPONSE_COMPLETED
    assert not [e for e in events if e.type is EventType.ERROR]
    assert model.stream_calls == 0
    await assert_the_saved_memory(database, user_id)


async def test_a_full_turn_saves_the_memory_and_persists_the_reply(database: Database) -> None:
    """Through ``ConversationService.stream_turn``: the user turn, the memory
    and the assistant turn all land, and the reply stored is the one shown."""
    user_id = await _user(database)
    model = ScriptedModelGateway(DOCUMENT)
    conversations = service(database, model)
    conversation = await conversations.create_conversation(user_id)

    request = TurnRequest(conversation_id=conversation.id, text=TEXT)

    events = [e async for e in conversations.stream_turn(user_id, request)]

    assert text(events) == SAVED
    assert model.stream_calls == 0
    await assert_the_saved_memory(database, user_id)
    turns = await conversations.list_turns(user_id, conversation.id)
    assert [(t.role, t.content) for t in turns] == [(USER_ROLE, TEXT), (ASSISTANT_ROLE, SAVED)]


# ---------------------------------------------------------------------------
# Permission
# ---------------------------------------------------------------------------
async def test_without_the_permission_nothing_runs_and_nothing_is_saved(
    database: Database,
) -> None:
    user_id = await _user(database, memory=False)
    model = ScriptedModelGateway(DOCUMENT)

    result = await brain(database, model, user_id).handle(TEXT, context(user_id))

    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert EventType.TOOL_STATUS not in [e.type for e in result.events]
    assert await memories_of(database, user_id) == []


async def test_the_session_scoped_port_enforces_the_gateway_permission(
    database: Database,
) -> None:
    """The gateway's own PermissionCenter check, reached through the same
    session-scoped port a turn uses -- independent of the Brain's gate."""
    user_id = await _user(database, memory=False)
    port = _SessionScopedToolPort(database, user_id)

    with pytest.raises(ToolFailed) as refused:
        await port.execute("memory.save", {"title": TITLE}, context(user_id))

    assert refused.value.failed_step == "permission"
    assert await memories_of(database, user_id) == []


# ---------------------------------------------------------------------------
# Ownership
# ---------------------------------------------------------------------------
async def test_the_saved_memory_is_invisible_to_another_user(database: Database) -> None:
    owner = await _user(database)
    other = await _user(database)

    await brain(database, ScriptedModelGateway(DOCUMENT), owner).handle(TEXT, context(owner))
    [memory] = await memories_of(database, owner)

    async with database.authenticated_session(owner) as session:
        assert (await MemoryRepository(session).get(memory.id)).title == TITLE
    async with database.authenticated_session(other) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryRepository(session).get(memory.id)
        assert await MemoryRepository(session).count(include_deleted=True) == 0


# ---------------------------------------------------------------------------
# A failed write leaves nothing behind
# ---------------------------------------------------------------------------
async def test_a_failure_after_the_insert_rolls_the_whole_write_back(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memory row is written, then the revision insert fails. The refusal
    is raised inside the port's transaction, so both are rolled back."""
    user_id = await _user(database)
    seen_inside: list[int] = []

    async def failing_revision(self: MemoryRepository, *args: Any, **kwargs: Any) -> None:
        seen_inside.append(int(await self._session.fetchval("select count(*) from memories")))
        raise RuntimeError("revision insert failed: internal detail")

    monkeypatch.setattr(MemoryRepository, "_append_revision", failing_revision)

    result = await brain(database, ScriptedModelGateway(DOCUMENT), user_id).handle(
        TEXT, context(user_id)
    )

    assert seen_inside == [1]
    assert result.final_state is BrainState.FAILURE
    [failure] = [e for e in result.events if e.type is EventType.ERROR]
    assert failure.payload["code"] == ErrorCode.TOOL_FAILED.value
    assert "internal detail" not in str([e.payload for e in result.events])
    assert statuses(result.events) == ["started", "failed"]
    assert EventType.RESPONSE_COMPLETED not in [e.type for e in result.events]
    assert await memories_of(database, user_id) == []
    assert await revisions_of(database, user_id) == 0


async def test_an_unverified_write_is_rolled_back(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The insert and revision succeed, verification says no. The gateway
    refuses, the port raises inside its transaction, and nothing persists."""
    user_id = await _user(database)

    async def never_verified(self: MemorySaveTool, *args: Any, **kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(MemorySaveTool, "verify", never_verified)

    result = await brain(database, ScriptedModelGateway(DOCUMENT), user_id).handle(
        TEXT, context(user_id)
    )

    assert result.final_state is BrainState.FAILURE
    [failure] = [e for e in result.events if e.type is EventType.ERROR]
    assert failure.payload["code"] == ErrorCode.TOOL_FAILED.value
    assert failure.payload["message"] == "The action ran but I couldn't confirm it worked."
    assert EventType.RESPONSE_COMPLETED not in [e.type for e in result.events]
    assert await memories_of(database, user_id) == []
    assert await revisions_of(database, user_id) == 0
