"""Brain <- Tools wiring (M7.1).

The conversation service must hand the Brain a tool port that reaches the
Tool Gateway, not the null port that reports tools as unimplemented. Nothing
here executes a real tool: the orchestrator has no write path yet, and the
extractor does not emit write intents. What is proven is the wiring itself --
the port is present without any external dependency, it opens one short-lived
session per call like the permission port does, and every call goes through
the gateway's pipeline rather than reaching an executor directly.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.brain.errors import ToolFailed
from app.brain.events import ErrorCode
from app.brain.intent import ExecutionContext
from app.brain.ports import NullToolPort, ToolPort
from app.conversation.service import ConversationService, _SessionScopedToolPort

USER = UUID("11111111-1111-4111-8111-111111111111")


class FakeSession:
    """Never queried: an unregistered tool is refused before any I/O."""


class FakeDatabase:
    def __init__(self) -> None:
        self.opened = 0
        self.closed = 0
        self.users: list[Any] = []

    @asynccontextmanager
    async def authenticated_session(self, user_id: Any) -> Any:
        self.opened += 1
        self.users.append(user_id)
        try:
            yield FakeSession()
        finally:
            self.closed += 1


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=USER)


# ---------------------------------------------------------------------------
# The port is wired
# ---------------------------------------------------------------------------
def test_the_service_supplies_a_real_tool_port() -> None:
    service = ConversationService(FakeDatabase(), None)  # type: ignore[arg-type]

    brain = service._build_brain(USER, [])

    port = brain._ports.tools
    assert isinstance(port, _SessionScopedToolPort)
    assert not isinstance(port, NullToolPort)
    assert isinstance(port, ToolPort)


def test_the_tool_port_needs_no_embeddings_or_knowledge() -> None:
    """Tools are built from the caller's session alone, so an absent embedding
    or knowledge gateway must not withhold them."""
    service = ConversationService(FakeDatabase(), None, None, None)  # type: ignore[arg-type]

    brain = service._build_brain(USER, [])

    assert isinstance(brain._ports.tools, _SessionScopedToolPort)


def test_the_tool_port_is_bound_to_the_calling_user() -> None:
    database = FakeDatabase()
    service = ConversationService(database, None)  # type: ignore[arg-type]

    port = service._build_brain(USER, [])._ports.tools

    assert port._user_id == USER  # type: ignore[attr-defined]
    assert port._database is database  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Every call goes through the gateway, on its own short-lived session
# ---------------------------------------------------------------------------
async def test_execute_opens_one_session_and_goes_through_the_gateway() -> None:
    """An unregistered tool is refused by the gateway's resolution step and the
    port raises ``ToolFailed``, exactly as ``BrainToolPort`` does. No executor
    is reached and the session is released when the call returns."""
    database = FakeDatabase()
    port = _SessionScopedToolPort(database, USER)  # type: ignore[arg-type]

    with pytest.raises(ToolFailed) as refused:
        await port.execute("not.a.tool", {}, context())

    assert "isn't available" in refused.value.user_message
    assert refused.value.code is ErrorCode.TOOL_FAILED
    assert refused.value.failed_step == "resolution"
    assert database.opened == 1
    assert database.closed == 1
    assert database.users == [USER]


async def test_a_second_call_opens_a_second_session() -> None:
    """No session is cached across calls: a streaming turn must never hold one."""
    database = FakeDatabase()
    port = _SessionScopedToolPort(database, USER)  # type: ignore[arg-type]

    for _ in range(2):
        with pytest.raises(ToolFailed):
            await port.execute("not.a.tool", {}, context())

    assert database.opened == 2
    assert database.closed == 2


async def test_verify_reports_what_the_gateway_established() -> None:
    port = _SessionScopedToolPort(FakeDatabase(), USER)  # type: ignore[arg-type]

    assert await port.verify("memory.save", {"memory_id": "x"}, context()) is True
    assert await port.verify("memory.save", {}, context()) is False


# ---------------------------------------------------------------------------
# The null port still names the gap honestly
# ---------------------------------------------------------------------------
async def test_the_null_port_names_the_gap() -> None:
    with pytest.raises(NotImplementedError) as unimplemented:
        await NullToolPort().execute("memory.save", {}, context())

    assert str(unimplemented.value) == "Tool execution is not wired for this turn"
