"""Post-commit memory indexing (Closed Memory Loop), without a database.

What is proven here, on fakes:

* ``index_after_commit`` opens one session as the memory's owner, stores a
  vector of the configured width, and closes the session -- or, when the
  provider fails, stores nothing, raises nothing, and reports why;
* scheduling is fire-and-forget but tracked, so a test (or shutdown) can wait;
* the conversation follow-up schedules indexing only for ``memory.save`` and
  only after the tool's session has closed;
* ``POST /v1/memories`` indexes after the response, through the real
  dependency chain, with the vector written under the caller's session.

The database-backed counterpart is ``test_memory_loop_db.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from app.brain.errors import ToolFailed
from app.brain.intent import ExecutionContext
from app.common.database import Database
from app.conversation.service import _MemoryIndexingFollowUp, _SessionScopedToolPort
from app.embedding_gateway.contracts import (
    Embedding,
    EmbeddingBatch,
    EmbeddingCapabilities,
    EmbeddingUnavailableReason,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.indexing import (
    INDEX_BATCH_SIZE,
    IndexOutcome,
    catch_up_pending,
    index_after_commit,
    schedule_index_after_commit,
    wait_for_background_indexing,
)
from app.tools.builtin.memory_save import TOOL_ID

USER = UUID("11111111-1111-4111-8111-111111111111")
MEMORY = UUID("22222222-2222-4222-8222-222222222222")
DIMS = 1536


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class ConstantAdapter:
    """Embeds everything as the same unit vector, or fails on demand."""

    provider_id = "constant"
    is_configured = True

    def __init__(self, *, fail_with: EmbeddingUnavailableError | None = None) -> None:
        self.fail_with = fail_with
        self.calls = 0

    def capabilities(self) -> EmbeddingCapabilities:
        return EmbeddingCapabilities(provider_id="constant", model_id="constant", dimensions=DIMS)

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        vector = (1.0,) + (0.0,) * (DIMS - 1)
        return EmbeddingBatch(
            embeddings=tuple(Embedding(values=vector, model_id="constant") for _ in texts),
            model_id="constant",
        )

    async def health(self) -> bool:
        return True


def gateway(adapter: ConstantAdapter | None = None) -> EmbeddingGateway:
    return EmbeddingGateway(adapter or ConstantAdapter(), dimensions=DIMS)


def unusable_gateway() -> EmbeddingGateway:
    from app.embedding_gateway.adapter import NullEmbeddingAdapter

    return EmbeddingGateway(NullEmbeddingAdapter(), dimensions=DIMS)


class FakeSession:
    """One memory row, a shared pending backlog, and a record of every write."""

    def __init__(
        self,
        user_id: UUID,
        *,
        row: dict[str, Any] | None,
        pending: list[dict[str, Any]],
        explode: bool = False,
        explode_pending: bool = False,
    ) -> None:
        self.user_id = user_id
        self.row = row
        self.pending = pending  # shared with the database: a drain removes rows
        self.explode = explode
        self.explode_pending = explode_pending
        self.writes: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if self.explode:
            raise RuntimeError("connection detail that must stay in the log")
        return self.row

    async def execute(self, query: str, *args: Any) -> str:
        self.writes.append((query, args))
        if "set embedding" in query:
            self.pending[:] = [r for r in self.pending if r["id"] != args[1]]
        return "UPDATE 1"

    async def fetchval(self, query: str, *args: Any) -> Any:
        return len(self.pending)

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        if self.explode_pending:
            raise RuntimeError("connection detail that must stay in the log")
        limit = int(args[1]) if len(args) > 1 else len(self.pending)
        return list(self.pending[:limit])


class FakeDatabase:
    def __init__(
        self,
        *,
        row: dict[str, Any] | None = None,
        pending: list[dict[str, Any]] | None = None,
        explode: bool = False,
        explode_pending: bool = False,
    ) -> None:
        self.row = row
        self.pending = pending if pending is not None else []
        self.explode = explode
        self.explode_pending = explode_pending
        self.sessions: list[FakeSession] = []
        self.open = 0
        self.events: list[str] = []

    @asynccontextmanager
    async def authenticated_session(self, user_id: UUID) -> Any:
        session = FakeSession(
            user_id,
            row=self.row,
            pending=self.pending,
            explode=self.explode,
            explode_pending=self.explode_pending,
        )
        self.sessions.append(session)
        self.open += 1
        self.events.append("open")
        try:
            yield session
        finally:
            self.open -= 1
            self.events.append("close")


def as_db(database: FakeDatabase) -> Database:
    """The fakes satisfy the one method the code under test uses."""
    return cast(Database, database)


def memory_row() -> dict[str, Any]:
    return {"id": MEMORY, "title": "szeretem a teát", "summary": None}


def stored_vector(session: FakeSession) -> tuple[float, ...] | None:
    for query, args in session.writes:
        if "update memories set embedding" in query:
            literal = str(args[0])
            return tuple(float(v) for v in literal.strip("[]").split(","))
    return None


# ---------------------------------------------------------------------------
# index_after_commit
# ---------------------------------------------------------------------------
async def test_a_saved_memory_gets_a_vector_under_its_owners_session() -> None:
    database = FakeDatabase(row=memory_row())

    outcome = await index_after_commit(as_db(database), gateway(), USER, MEMORY)

    assert outcome is IndexOutcome.INDEXED
    session, catch_up = database.sessions  # the index, then the D6 catch-up
    assert session.user_id == USER and catch_up.user_id == USER
    assert database.open == 0
    vector = stored_vector(session)
    assert vector is not None and len(vector) == DIMS
    [(_, args)] = session.writes
    assert args[1:] == (MEMORY, USER)
    assert catch_up.writes == []  # nothing else was pending


async def test_a_provider_failure_leaves_the_memory_pending_and_never_raises() -> None:
    database = FakeDatabase(row=memory_row())
    failing = ConstantAdapter(
        fail_with=EmbeddingUnavailableError.of(
            EmbeddingUnavailableReason.QUOTA_EXHAUSTED,
            "Provider returned HTTP 429 (insufficient_quota).",
            retryable=False,
        )
    )

    outcome = await index_after_commit(as_db(database), gateway(failing), USER, MEMORY)

    assert outcome is IndexOutcome.FAILED
    [session] = database.sessions
    assert stored_vector(session) is None
    assert database.open == 0


async def test_an_unusable_gateway_skips_without_opening_a_session() -> None:
    database = FakeDatabase(row=memory_row())

    outcome = await index_after_commit(as_db(database), unusable_gateway(), USER, MEMORY)

    assert outcome is IndexOutcome.SKIPPED
    assert database.sessions == []


async def test_a_memory_that_is_gone_is_skipped_not_failed() -> None:
    database = FakeDatabase(row=None)
    adapter = ConstantAdapter()

    outcome = await index_after_commit(as_db(database), gateway(adapter), USER, MEMORY)

    assert outcome is IndexOutcome.SKIPPED
    assert adapter.calls == 0


async def test_an_unexpected_error_is_contained() -> None:
    database = FakeDatabase(row=memory_row(), explode=True)

    outcome = await index_after_commit(as_db(database), gateway(), USER, MEMORY)

    assert outcome is IndexOutcome.FAILED
    assert database.open == 0  # the session was still closed


# ---------------------------------------------------------------------------
# D6: a successful index drains the owner's backlog (CML.2)
# ---------------------------------------------------------------------------
PENDING_A = UUID("33333333-3333-4333-8333-333333333333")
PENDING_B = UUID("44444444-4444-4444-8444-444444444444")


def pending_rows() -> list[dict[str, Any]]:
    return [
        {"id": PENDING_A, "title": "a bátyám Pécsen lakik", "summary": None},
        {"id": PENDING_B, "title": "nem szeretem a kávét", "summary": "reggel sem"},
    ]


def drained_ids(session: FakeSession) -> list[UUID]:
    return [args[1] for query, args in session.writes if "set embedding" in query]


async def test_a_successful_index_drains_the_owners_pending_memories() -> None:
    database = FakeDatabase(row=memory_row(), pending=pending_rows())
    adapter = ConstantAdapter()

    outcome = await index_after_commit(as_db(database), gateway(adapter), USER, MEMORY)

    assert outcome is IndexOutcome.INDEXED
    _index_session, catch_up = database.sessions
    assert catch_up.user_id == USER  # the owner's session, not a service role
    assert drained_ids(catch_up) == [PENDING_A, PENDING_B]
    assert database.pending == []
    assert adapter.calls == 2  # one for the memory, one batch for the backlog
    assert database.open == 0


async def test_the_catch_up_is_bounded_by_the_batch_size() -> None:
    many = [{"id": uuid4(), "title": f"memory {n}", "summary": None} for n in range(40)]
    database = FakeDatabase(row=memory_row(), pending=many)

    await index_after_commit(as_db(database), gateway(), USER, MEMORY)

    _, catch_up = database.sessions
    assert len(drained_ids(catch_up)) == INDEX_BATCH_SIZE
    assert len(database.pending) == 40 - INDEX_BATCH_SIZE


async def test_no_catch_up_after_a_failed_index() -> None:
    database = FakeDatabase(row=memory_row(), pending=pending_rows())
    failing = ConstantAdapter(
        fail_with=EmbeddingUnavailableError.of(
            EmbeddingUnavailableReason.RATE_LIMITED,
            "Provider returned HTTP 429 (rate_limit_exceeded).",
            retryable=True,
        )
    )

    outcome = await index_after_commit(as_db(database), gateway(failing), USER, MEMORY)

    assert outcome is IndexOutcome.FAILED
    assert len(database.sessions) == 1  # the provider just failed: no second attempt
    assert len(database.pending) == 2


async def test_no_catch_up_after_a_skipped_index() -> None:
    gone = FakeDatabase(row=None, pending=pending_rows())
    assert await index_after_commit(as_db(gone), gateway(), USER, MEMORY) is IndexOutcome.SKIPPED
    assert len(gone.sessions) == 1 and len(gone.pending) == 2

    unusable = FakeDatabase(row=memory_row(), pending=pending_rows())
    outcome = await index_after_commit(as_db(unusable), unusable_gateway(), USER, MEMORY)
    assert outcome is IndexOutcome.SKIPPED
    assert unusable.sessions == [] and len(unusable.pending) == 2


async def test_a_catch_up_failure_does_not_change_the_indexed_outcome() -> None:
    database = FakeDatabase(row=memory_row(), pending=pending_rows(), explode_pending=True)

    outcome = await index_after_commit(as_db(database), gateway(), USER, MEMORY)

    assert outcome is IndexOutcome.INDEXED  # the memory's own vector was stored ...
    index_session, catch_up = database.sessions
    assert stored_vector(index_session) is not None
    assert catch_up.writes == []  # ... and the failed drain wrote nothing
    assert len(database.pending) == 2  # still pending, still drainable
    assert database.open == 0


async def test_catch_up_pending_is_callable_on_its_own_and_reports_the_run() -> None:
    database = FakeDatabase(pending=pending_rows())

    result = await catch_up_pending(
        as_db(database), gateway(), USER, limit=INDEX_BATCH_SIZE, trigger="test"
    )

    assert result is not None
    assert (result.indexed, result.failed, result.remaining) == (2, 0, 0)
    unusable = unusable_gateway()
    skipped = await catch_up_pending(as_db(database), unusable, USER, limit=8, trigger="t")
    assert skipped is None
    assert len(database.sessions) == 1  # the unusable gateway never opened one


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------
async def test_scheduled_indexing_runs_in_the_background_and_can_be_awaited() -> None:
    database = FakeDatabase(row=memory_row())

    task = schedule_index_after_commit(as_db(database), gateway(), USER, MEMORY)
    assert database.sessions == []  # nothing ran yet: the caller was not blocked
    await wait_for_background_indexing()

    assert task.done() and task.result() is IndexOutcome.INDEXED
    assert stored_vector(database.sessions[0]) is not None
    assert len(database.sessions) == 2  # index + D6 catch-up, both before the wait returned


async def test_waiting_with_nothing_scheduled_returns_at_once() -> None:
    await asyncio.wait_for(wait_for_background_indexing(), timeout=1)


# ---------------------------------------------------------------------------
# The conversation follow-up
# ---------------------------------------------------------------------------
def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=USER)


async def test_the_follow_up_indexes_only_a_saved_memory() -> None:
    database = FakeDatabase(row=memory_row())
    follow_up = _MemoryIndexingFollowUp(as_db(database), gateway(), USER)

    await follow_up("some.other.tool", {"memory_id": str(MEMORY)})
    await wait_for_background_indexing()
    assert database.sessions == []

    await follow_up(TOOL_ID, {"memory_id": str(MEMORY)})
    await wait_for_background_indexing()
    assert len(database.sessions) == 2  # index + D6 catch-up
    assert stored_vector(database.sessions[0]) is not None


async def test_a_malformed_result_never_fails_the_turn() -> None:
    database = FakeDatabase(row=memory_row())
    follow_up = _MemoryIndexingFollowUp(as_db(database), gateway(), USER)

    await follow_up(TOOL_ID, {"memory_id": "not-a-uuid"})
    await follow_up(TOOL_ID, {})
    await wait_for_background_indexing()

    assert database.sessions == []


async def test_the_tool_port_runs_the_follow_up_only_after_its_session_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write must be committed before anything acts on it."""
    database = FakeDatabase(row=memory_row())
    seen: list[tuple[str, int]] = []

    class SucceedingBrainToolPort:
        def __init__(self, gateway: object) -> None:
            self.gateway = gateway

        async def execute(
            self, tool_id: str, arguments: dict[str, Any], ctx: ExecutionContext
        ) -> dict[str, Any]:
            database.events.append("execute")
            return {"memory_id": str(MEMORY), "title": "szeretem a teát"}

    monkeypatch.setattr("app.conversation.service.BrainToolPort", SucceedingBrainToolPort)

    async def after_commit(tool_id: str, result: dict[str, Any]) -> None:
        seen.append((tool_id, database.open))
        database.events.append("follow-up")

    port = _SessionScopedToolPort(as_db(database), USER, after_commit=after_commit)

    result = await port.execute(TOOL_ID, {"title": "szeretem a teát"}, context())

    assert result["memory_id"] == str(MEMORY)
    assert seen == [(TOOL_ID, 0)]  # the session was already closed
    assert database.events == ["open", "execute", "close", "follow-up"]


async def test_a_refused_tool_runs_no_follow_up() -> None:
    database = FakeDatabase(row=memory_row())
    seen: list[str] = []

    async def after_commit(tool_id: str, result: dict[str, Any]) -> None:
        seen.append(tool_id)

    port = _SessionScopedToolPort(as_db(database), USER, after_commit=after_commit)

    # An unregistered tool is refused inside the session.
    with pytest.raises(ToolFailed):
        await port.execute("not.a.tool", {}, context())

    assert seen == []
    assert database.events == ["open", "close"]


async def test_the_port_without_a_follow_up_behaves_as_before() -> None:
    database = FakeDatabase(row=memory_row())
    port = _SessionScopedToolPort(as_db(database), USER)

    with pytest.raises(ToolFailed):
        await port.execute("not.a.tool", {}, context())

    assert database.events == ["open", "close"]


# ---------------------------------------------------------------------------
# POST /v1/memories indexes after the response
# ---------------------------------------------------------------------------
def test_the_save_route_indexes_after_the_response_through_the_callers_session() -> None:
    from fastapi.testclient import TestClient

    from app.api import dependencies
    from app.main import create_app
    from tests.test_memory_routes import MEMORY as ROUTE_MEMORY
    from tests.test_memory_routes import USER as ROUTE_USER
    from tests.test_memory_routes import FakeSession as RouteSession

    app = create_app()
    request_session = RouteSession()
    database = FakeDatabase(row={"id": ROUTE_MEMORY, "title": "Prefers tea", "summary": None})
    embeddings = gateway()

    async def identity() -> UUID:
        return ROUTE_USER

    app.dependency_overrides[dependencies.get_current_user_id] = identity
    app.dependency_overrides[dependencies.get_authenticated_session] = lambda: request_session
    app.dependency_overrides[dependencies.get_database] = lambda: database
    app.dependency_overrides[dependencies.get_embedding_gateway] = lambda: embeddings
    try:
        with TestClient(app) as client:
            response = client.post("/v1/memories", json={"title": "Prefers tea"})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 201
    assert response.json()["is_indexed"] is False  # honest: the vector did not exist yet
    # The background task opened its own session as the caller and stored the vector.
    index_session, catch_up = database.sessions  # then the D6 catch-up, also as the caller
    assert index_session.user_id == ROUTE_USER and catch_up.user_id == ROUTE_USER
    vector = stored_vector(index_session)
    assert vector is not None and len(vector) == DIMS
    assert database.open == 0
