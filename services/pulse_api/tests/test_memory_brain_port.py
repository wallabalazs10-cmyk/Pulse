"""Memory recall on the live Brain path (M3a).

No database, no embedding provider, no model. A fake database hands out a fake
session, and ``MemoryRetrieval`` is substituted at the module seam so the
adapter's *delegation* is what is tested -- which arguments it passes, and what
it does with each outcome.

What these tests are responsible for:

* a ``MEMORY_RETRIEVAL`` intent reaches the memory port, and a ``CONVERSATION``
  one never does;
* what the existing retrieval returns becomes ``GatheredInformation.memories``
  and, through the M1 plumbing, the model's system prompt;
* a refused permission produces no memory content by any path;
* an outage degrades to a note rather than ending the turn;
* production actually supplies the port.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from app.brain.intent import ExecutionContext, Intent, RequestType
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.ports import GatheredInformation, NullMemoryPort
from app.conversation.generation import SYSTEM_PROMPT, _build_system_prompt
from app.conversation.service import ConversationService
from app.memory import brain_port as brain_port_module
from app.memory.brain_port import (
    PERMISSION_NOTE,
    RECALL_CATCH_UP_LIMIT,
    UNAVAILABLE_NOTE,
    BrainMemoryPort,
)
from app.memory.errors import MemoryPermissionError
from app.permissions.capabilities import (
    Capability,
    PermissionState,
    evaluate,
)
from app.security.injection import FENCE_OPEN

USER = uuid4()


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------
class FakeDatabase:
    """Hands out a session and records that one was opened and closed."""

    def __init__(self) -> None:
        self.opened = 0
        self.closed = 0
        self.user_ids: list[Any] = []

    @asynccontextmanager
    async def authenticated_session(self, user_id: Any) -> Any:
        self.opened += 1
        self.user_ids.append(user_id)
        try:
            yield object()
        finally:
            self.closed += 1


def _swap(module: ModuleType, name: str, value: object) -> object:
    """Replace a module global for one test and return the original.

    By name, because the global is the module's own import rather than
    something it exports, which is exactly what the test needs to replace.
    """
    original = getattr(module, name)
    setattr(module, name, value)
    return original


class FakeEmbeddings:
    """Only what the port asks a gateway: whether it is usable right now."""

    def __init__(self, *, usable: bool) -> None:
        self.usable = usable

    def status(self) -> Any:
        return self


UNUSABLE = FakeEmbeddings(usable=False)


class FakeMemory:
    def __init__(self, title: str | None, summary: str | None = None) -> None:
        self.title = title
        self.summary = summary


class FakeResult:
    def __init__(self, memories: tuple[FakeMemory, ...]) -> None:
        self.memories = memories


class FakeRetrieval:
    """Stands in for MemoryRetrieval at the module seam."""

    last: FakeRetrieval | None = None

    def __init__(
        self,
        result: tuple[FakeMemory, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self._result = result
        self._error = error
        self.session: Any = None
        self.embeddings: Any = None
        self.query: str | None = None
        self.limit: int | None = None
        self.calls = 0

    def bind(self) -> type:
        """Return a class the adapter can construct, recording into self."""
        outer = self

        class _Bound:
            def __init__(self, session: Any, embeddings: Any) -> None:
                outer.session = session
                outer.embeddings = embeddings

            async def search(
                self, query: str | None = None, *, limit: int = 0, **kwargs: Any
            ) -> FakeResult:
                outer.calls += 1
                outer.query = query
                outer.limit = limit
                if outer._error is not None:
                    raise outer._error
                return FakeResult(outer._result)

        return _Bound


class FakePermissions:
    def __init__(self, granted: set[Capability] | None = None) -> None:
        self.granted = granted or set()

    async def check(self, capability: Capability, scope: Any = None) -> Any:
        state = PermissionState.ALWAYS if capability in self.granted else None
        return evaluate(capability, state)


class RecordingMemoryPort:
    """A MemoryPort that records whether the Brain asked it for anything."""

    def __init__(self, memories: tuple[str, ...] = ("a remembered thing",)) -> None:
        self.memories = memories
        self.calls = 0

    async def retrieve(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        self.calls += 1
        return self.memories


class StubExtractor:
    def __init__(self, intent: Intent) -> None:
        self.intent = intent

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        return self.intent


class CapturingGenerator:
    """Records the GatheredInformation the Brain handed to generation."""

    def __init__(self) -> None:
        self.information: GatheredInformation | None = None

    async def generate(
        self,
        intent: Intent,
        context: ExecutionContext,
        information: GatheredInformation,
    ) -> Any:
        self.information = information
        return
        yield  # type: ignore[unreachable]  # pragma: no cover - makes this an async generator


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=USER)


def memory_intent() -> Intent:
    return Intent(goal="what did I want to buy?", request_types=(RequestType.MEMORY_RETRIEVAL,))


async def _retrieve(
    retrieval: FakeRetrieval, monkeypatched: Any, intent: Intent | None = None
) -> tuple[str, ...]:
    database = FakeDatabase()
    port = BrainMemoryPort(database, USER, UNUSABLE)  # type: ignore[arg-type]
    result = await port.retrieve(intent or memory_intent(), context())
    monkeypatched.database = database
    return result


class _Patch:
    """Swaps MemoryRetrieval for the duration of a test."""

    def __init__(self, retrieval: FakeRetrieval) -> None:
        self.retrieval = retrieval
        self.database: FakeDatabase | None = None
        self._original: object = None

    def __enter__(self) -> _Patch:
        self._original = _swap(brain_port_module, "MemoryRetrieval", self.retrieval.bind())
        return self

    def __exit__(self, *exc: object) -> None:
        _swap(brain_port_module, "MemoryRetrieval", self._original)


# ---------------------------------------------------------------------------
# The adapter delegates to the existing retrieval
# ---------------------------------------------------------------------------
async def test_the_adapter_delegates_to_the_existing_retrieval() -> None:
    retrieval = FakeRetrieval((FakeMemory("Prefers espresso"),))
    with _Patch(retrieval) as patch:
        memories = await _retrieve(retrieval, patch)

    assert retrieval.calls == 1
    assert retrieval.query == "what did I want to buy?"
    assert retrieval.limit == 5
    assert len(memories) == 1
    assert "Prefers espresso" in memories[0]


async def test_a_session_is_opened_and_closed_per_retrieval() -> None:
    """A stream must not hold a session; the adapter opens and returns one."""
    retrieval = FakeRetrieval((FakeMemory("a thing"),))
    with _Patch(retrieval) as patch:
        await _retrieve(retrieval, patch)

    assert patch.database is not None
    assert patch.database.opened == 1
    assert patch.database.closed == 1
    assert patch.database.user_ids == [USER]


async def test_recalled_memories_are_fenced() -> None:
    retrieval = FakeRetrieval((FakeMemory("Prefers espresso", "since 2019"),))
    with _Patch(retrieval) as patch:
        memories = await _retrieve(retrieval, patch)

    assert memories[0].startswith(FENCE_OPEN)
    assert "Prefers espresso -- since 2019" in memories[0]


async def test_each_memory_is_fenced_separately() -> None:
    retrieval = FakeRetrieval((FakeMemory("one"), FakeMemory("two")))
    with _Patch(retrieval) as patch:
        memories = await _retrieve(retrieval, patch)

    assert len(memories) == 2
    assert all(item.startswith(FENCE_OPEN) for item in memories)


async def test_empty_memories_and_blank_titles_produce_nothing() -> None:
    retrieval = FakeRetrieval((FakeMemory(None, None), FakeMemory("  ")))
    with _Patch(retrieval) as patch:
        assert await _retrieve(retrieval, patch) == ()


async def test_a_blank_goal_never_opens_a_session() -> None:
    retrieval = FakeRetrieval((FakeMemory("a thing"),))
    database = FakeDatabase()
    with _Patch(retrieval):
        port = BrainMemoryPort(database, USER, UNUSABLE)  # type: ignore[arg-type]
        memories = await port.retrieve(Intent(goal="   "), context())

    assert memories == ()
    assert database.opened == 0
    assert retrieval.calls == 0


# ---------------------------------------------------------------------------
# Degradation
# ---------------------------------------------------------------------------
async def test_a_refused_permission_returns_a_note_and_no_memory() -> None:
    retrieval = FakeRetrieval(
        (FakeMemory("Prefers espresso"),),
        error=MemoryPermissionError("NOT_GRANTED", "Long-term memory is turned off."),
    )
    with _Patch(retrieval) as patch:
        memories = await _retrieve(retrieval, patch)

    assert memories == (PERMISSION_NOTE,)
    assert "espresso" not in " ".join(memories)


async def test_a_retrieval_failure_degrades_to_a_note() -> None:
    retrieval = FakeRetrieval(error=RuntimeError("database gone"))
    with _Patch(retrieval) as patch:
        memories = await _retrieve(retrieval, patch)

    assert memories == (UNAVAILABLE_NOTE,)


async def test_the_two_notes_are_distinguishable() -> None:
    """A choice the person made must not read like Pulse being broken."""
    assert PERMISSION_NOTE != UNAVAILABLE_NOTE


# ---------------------------------------------------------------------------
# D7: a memory question first catches up on pending memories (CML.2)
# ---------------------------------------------------------------------------
class FakeMemoryService:
    """Stands in for MemoryService at the module seam: just the enabled check."""

    enabled: bool = True
    error: Exception | None = None
    checks: int = 0

    def __init__(self, session: Any) -> None:
        self.session = session

    async def is_memory_enabled(self) -> bool:
        FakeMemoryService.checks += 1
        if FakeMemoryService.error is not None:
            raise FakeMemoryService.error
        return FakeMemoryService.enabled


class RecordingCatchUp:
    """Stands in for catch_up_pending at the module seam and records the call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(
        self, database: Any, embeddings: Any, user_id: Any, *, limit: int, trigger: str
    ) -> None:
        self.calls.append(
            {
                "database": database,
                "embeddings": embeddings,
                "user_id": user_id,
                "limit": limit,
                "trigger": trigger,
            }
        )


class _CatchUpPatch:
    """Swaps the two D7 seams for the duration of a test."""

    def __init__(self, *, enabled: bool = True, error: Exception | None = None) -> None:
        self.catch_up = RecordingCatchUp()
        self._enabled = enabled
        self._error = error
        self._monkeypatch = pytest.MonkeyPatch()

    def __enter__(self) -> _CatchUpPatch:
        FakeMemoryService.enabled = self._enabled
        FakeMemoryService.error = self._error
        FakeMemoryService.checks = 0
        self._monkeypatch.setattr(brain_port_module, "MemoryService", FakeMemoryService)
        self._monkeypatch.setattr(brain_port_module, "catch_up_pending", self.catch_up)
        return self

    def __exit__(self, *exc: object) -> None:
        self._monkeypatch.undo()


async def _retrieve_with(embeddings: FakeEmbeddings) -> tuple[tuple[str, ...], FakeDatabase]:
    database = FakeDatabase()
    port = BrainMemoryPort(database, USER, embeddings)  # type: ignore[arg-type]
    return await port.retrieve(memory_intent(), context()), database


async def test_a_memory_question_catches_up_pending_memories_before_recalling() -> None:
    retrieval = FakeRetrieval((FakeMemory("Prefers espresso"),))
    usable = FakeEmbeddings(usable=True)
    with _Patch(retrieval), _CatchUpPatch() as seams:
        memories, database = await _retrieve_with(usable)

    [call] = seams.catch_up.calls
    assert call["user_id"] == USER and call["embeddings"] is usable
    assert call["limit"] == RECALL_CATCH_UP_LIMIT == 8
    assert call["trigger"] == "recall"
    assert FakeMemoryService.checks == 1  # the enabled check ran, in its own session ...
    assert database.opened == database.closed == 2  # ... then the search in another
    assert retrieval.calls == 1  # the search still ran, after the catch-up
    assert len(memories) == 1 and "Prefers espresso" in memories[0]


async def test_no_catch_up_when_the_gateway_is_unusable() -> None:
    retrieval = FakeRetrieval((FakeMemory("a thing"),))
    with _Patch(retrieval), _CatchUpPatch() as seams:
        memories, database = await _retrieve_with(UNUSABLE)

    assert seams.catch_up.calls == []
    assert FakeMemoryService.checks == 0  # not even the permission session
    assert database.opened == 1  # only the search
    assert len(memories) == 1


async def test_no_catch_up_when_long_term_memory_is_switched_off() -> None:
    retrieval = FakeRetrieval(error=MemoryPermissionError("NOT_GRANTED", "off"))
    with _Patch(retrieval), _CatchUpPatch(enabled=False) as seams:
        memories, _ = await _retrieve_with(FakeEmbeddings(usable=True))

    assert seams.catch_up.calls == []  # no provider call on behalf of a person who opted out
    assert memories == (PERMISSION_NOTE,)


async def test_a_failing_permission_check_skips_the_catch_up_and_recall_proceeds() -> None:
    retrieval = FakeRetrieval((FakeMemory("still recalled"),))
    with _Patch(retrieval), _CatchUpPatch(error=RuntimeError("db gone")) as seams:
        memories, _ = await _retrieve_with(FakeEmbeddings(usable=True))

    assert seams.catch_up.calls == []
    assert retrieval.calls == 1
    assert len(memories) == 1 and "still recalled" in memories[0]


async def test_a_blank_goal_never_catches_up_either() -> None:
    retrieval = FakeRetrieval()
    with _Patch(retrieval), _CatchUpPatch() as seams:
        database = FakeDatabase()
        usable = FakeEmbeddings(usable=True)
        port = BrainMemoryPort(database, USER, usable)  # type: ignore[arg-type]
        assert await port.retrieve(Intent(goal=" "), context()) == ()

    assert seams.catch_up.calls == [] and database.opened == 0


# ---------------------------------------------------------------------------
# The Brain path
# ---------------------------------------------------------------------------
async def test_memory_retrieval_intent_asks_the_memory_port() -> None:
    port = RecordingMemoryPort()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(memory_intent()),
            memory=port,
        ),
    )

    result = await brain.handle("what did I want to buy?", context())

    assert port.calls == 1
    assert result.information is not None
    assert result.information.memories == ("a remembered thing",)


async def test_a_conversation_intent_never_asks_the_memory_port() -> None:
    port = RecordingMemoryPort()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(memory=port),
    )

    result = await brain.handle("hello", context())

    assert port.calls == 0
    assert result.information is not None
    assert result.information.memories == ()


async def test_a_missing_permission_stops_the_turn_before_retrieval() -> None:
    """The permission gate is authoritative: the port is never reached."""
    port = RecordingMemoryPort()
    brain = BrainOrchestrator(
        FakePermissions(granted=set()),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(memory_intent()),
            memory=port,
        ),
    )

    result = await brain.handle("what did I want to buy?", context())

    assert port.calls == 0
    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert result.information is None


async def test_recalled_memories_reach_the_generation_layer() -> None:
    """The M1 plumbing carries them from the Brain to the model request."""
    generator = CapturingGenerator()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(memory_intent()),
            memory=RecordingMemoryPort(("Prefers espresso",)),
            response=generator,
        ),
    )

    async for _ in brain.stream("what did I want to buy?", context()):
        pass

    assert generator.information is not None
    assert generator.information.memories == ("Prefers espresso",)
    assert "Prefers espresso" in _build_system_prompt(generator.information)


async def test_empty_gathering_still_produces_the_unchanged_prompt() -> None:
    """M1's guarantee, restated here so M3a cannot quietly break it."""
    assert _build_system_prompt(GatheredInformation()) == SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# Production wiring
# ---------------------------------------------------------------------------
def test_the_service_supplies_the_memory_port_when_embeddings_are_present() -> None:
    service = ConversationService(FakeDatabase(), None, object())  # type: ignore[arg-type]

    brain = service._build_brain(USER, [])

    assert isinstance(brain._ports.memory, BrainMemoryPort)


def test_the_service_keeps_the_null_port_without_embeddings() -> None:
    """Recall without embeddings is not recall; the absence stays honest."""
    service = ConversationService(FakeDatabase(), None)  # type: ignore[arg-type]

    brain = service._build_brain(USER, [])

    assert isinstance(brain._ports.memory, NullMemoryPort)
