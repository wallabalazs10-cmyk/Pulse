"""First safe tool against a real database (TASK 19).

Acceptance: **permission, confirmation where needed, and post-action
verification work.**

Requires ``TEST_DATABASE_URL``; skips entirely without it.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.auth.devices import ProfileRegistry
from app.brain.errors import BrainError, ToolFailed
from app.brain.events import ErrorCode
from app.brain.intent import ExecutionContext, RiskLevel
from app.common.config import Settings
from app.common.database import Database
from app.memory.repository import MemoryRepository, MemorySource
from app.memory.service import MemoryService
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.service import PermissionCenter
from app.tools.builtin.memory_save import TOOL_ID, MemorySaveTool
from app.tools.contracts import SideEffect, ToolInvocation, ToolOutcome
from app.tools.gateway import BrainToolPort, ToolGateway
from app.tools.registry import build_registry
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed tool tests skipped",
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


async def _user(database: Database, *, memory: bool = True) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        if memory:
            await PermissionCenter(session).set_state(
                Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS
            )
    return user_id


def gateway(session: object) -> ToolGateway:
    return ToolGateway(build_registry(session), PermissionCenter(session))  # type: ignore[arg-type]


def context(user_id: UUID) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=user_id)


ARGS = {"title": "Prefers tea", "category": "PREFERENCE"}


# ---------------------------------------------------------------------------
# Acceptance
# ---------------------------------------------------------------------------
async def test_the_tool_saves_a_memory_and_verifies_it(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )
        stored = await MemoryService(session).get(UUID(result.data["memory_id"]))

    assert result.outcome is ToolOutcome.SUCCESS
    assert result.verified is True
    assert result.succeeded is True
    assert stored.title == "Prefers tea"


async def test_verification_is_a_real_read_back(database: Database) -> None:
    """A verifier that always returns True is decoration.

    Deleting the memory before verification runs must make verification fail.
    """
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        tool = MemorySaveTool(session)
        created = await tool.run(ARGS, context(user_id))

        await MemoryRepository(session).delete(UUID(created["memory_id"]))

        assert await tool.verify(created, context(user_id)) is False


async def test_verification_rejects_a_mismatched_title(
    database: Database,
) -> None:
    """A row that exists with the wrong title is not the memory asked for."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        tool = MemorySaveTool(session)
        created = await tool.run(ARGS, context(user_id))

        tampered = {**created, "title": "Something else"}

        assert await tool.verify(tampered, context(user_id)) is False


async def test_verification_rejects_an_unknown_id(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        tool = MemorySaveTool(session)

        assert await tool.verify(
            {"memory_id": str(uuid4()), "title": "x"}, context(user_id)
        ) is False
        assert await tool.verify({"memory_id": "not-a-uuid"}, context(user_id)) is False


# ---------------------------------------------------------------------------
# Permission
# ---------------------------------------------------------------------------
async def test_the_tool_is_refused_without_the_capability(
    database: Database,
) -> None:
    user_id = await _user(database, memory=False)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )
        count = await MemoryRepository(session).count(include_deleted=True)

    assert result.outcome is ToolOutcome.PERMISSION_DENIED
    assert result.succeeded is False
    assert count == 0


async def test_a_paused_capability_also_refuses(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        await PermissionCenter(session).pause_all()

        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )
        count = await MemoryRepository(session).count(include_deleted=True)

    assert result.outcome is ToolOutcome.PERMISSION_DENIED
    assert count == 0


# ---------------------------------------------------------------------------
# Ownership
# ---------------------------------------------------------------------------
async def test_the_memory_belongs_to_the_invoking_user(database: Database) -> None:
    owner = await _user(database)
    other = await _user(database)

    async with database.authenticated_session(owner) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(owner)
        )
        memory_id = UUID(result.data["memory_id"])

    async with database.authenticated_session(other) as session:
        from app.memory.errors import MemoryNotFoundError

        with pytest.raises(MemoryNotFoundError):
            await MemoryService(session).get(memory_id)


async def test_a_forged_context_user_id_does_not_change_ownership(
    database: Database,
) -> None:
    """Ownership comes from the session, never from the invocation payload."""
    owner = await _user(database)
    victim = await _user(database)

    async with database.authenticated_session(owner) as session:
        # The context claims a different user; RLS still scopes the write.
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(victim)
        )
        memory_id = UUID(result.data["memory_id"])
        owned = await session.fetchval(
            "select user_id from memories where id = $1", memory_id
        )

    assert owned == owner


# ---------------------------------------------------------------------------
# The tool cannot bypass the gateway
# ---------------------------------------------------------------------------
async def test_unknown_arguments_never_reach_the_tool(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(
                tool_id=TOOL_ID, arguments={**ARGS, "user_id": str(uuid4())}
            ),
            context(user_id),
        )
        count = await MemoryRepository(session).count(include_deleted=True)

    assert result.outcome is ToolOutcome.VALIDATION_FAILED
    assert count == 0


async def test_a_missing_title_is_refused_before_execution(
    database: Database,
) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments={"category": "OTHER"}),
            context(user_id),
        )
        count = await MemoryRepository(session).count(include_deleted=True)

    assert result.outcome is ToolOutcome.VALIDATION_FAILED
    assert count == 0


async def test_an_invalid_category_is_refused(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(
                tool_id=TOOL_ID, arguments={"title": "x", "category": "ROOT"}
            ),
            context(user_id),
        )

    assert result.outcome is ToolOutcome.VALIDATION_FAILED


async def test_an_unregistered_tool_is_still_refused(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id="memory.delete_everything", arguments={}),
            context(user_id),
        )

    assert result.outcome is ToolOutcome.NOT_FOUND


# ---------------------------------------------------------------------------
# Declaration and risk
# ---------------------------------------------------------------------------
async def test_the_tool_declares_scope_permissions_risk_and_effect(
    database: Database,
) -> None:
    """Blueprint §17: all four are mandatory."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        definition = gateway(session).definitions()[0]

    assert definition.tool_id == TOOL_ID
    assert definition.scope.strip()
    assert definition.required_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert definition.risk is RiskLevel.MEDIUM
    assert definition.side_effect is SideEffect.CREATES


async def test_the_tool_does_not_require_confirmation(database: Database) -> None:
    """A save the user asked for is not a moment to interrupt them."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )

    assert result.outcome is not ToolOutcome.CONFIRMATION_REQUIRED


async def test_only_one_tool_is_registered(database: Database) -> None:
    """TASK 19 delivers the first tool, not a suite."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        assert len(gateway(session).definitions()) == 1


# ---------------------------------------------------------------------------
# Provenance and operation ids
# ---------------------------------------------------------------------------
async def test_a_tool_saved_memory_is_labelled_explicit(
    database: Database,
) -> None:
    """The user asked Pulse to remember it, through a tool call."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )
        stored = await MemoryService(session).get(UUID(result.data["memory_id"]))

    assert stored.source_type is MemorySource.EXPLICIT


async def test_a_tool_saved_memory_records_a_revision(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        result = await gateway(session).invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )
        revisions = await MemoryRepository(session).list_revisions(
            UUID(result.data["memory_id"])
        )

    assert len(revisions) == 1


async def test_each_invocation_gets_its_own_operation_id(
    database: Database,
) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        tools = gateway(session)
        first = await tools.invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )
        second = await tools.invoke(
            ToolInvocation(tool_id=TOOL_ID, arguments=ARGS), context(user_id)
        )

    assert first.operation_id != second.operation_id


# ---------------------------------------------------------------------------
# Brain port
# ---------------------------------------------------------------------------
async def test_the_brain_port_can_run_the_tool(database: Database) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        data = await BrainToolPort(gateway(session)).execute(
            TOOL_ID, ARGS, context(user_id)
        )

    assert "memory_id" in data


async def test_the_brain_port_raises_without_permission(
    database: Database,
) -> None:
    """The refusal reaches the Brain as ``ToolFailed`` -- a ``BrainError`` with
    ``TOOL_FAILED`` -- carrying the gateway's safe permission message."""
    user_id = await _user(database, memory=False)

    async with database.authenticated_session(user_id) as session:
        with pytest.raises(ToolFailed) as denied:
            await BrainToolPort(gateway(session)).execute(
                TOOL_ID, ARGS, context(user_id)
            )

    assert isinstance(denied.value, BrainError)
    assert denied.value.code is ErrorCode.TOOL_FAILED
    assert denied.value.failed_step == "permission"
    assert denied.value.tool_id == TOOL_ID
    assert denied.value.user_message == "I need permission for LONG_TERM_MEMORY to do that."
