"""M8.1 -- the memory a turn saves is keyed to the turn, and the model cannot touch the key.

No database. What is proven here:

* ``ExecutionContext.turn_id`` is optional, server-supplied and absent by
  default, so every existing caller constructs the context as before;
* ``turn_memory_id`` is deterministic under a fixed, documented namespace,
  distinct per turn, and never equal to the same turn's assistant-turn id;
* ``MemorySaveTool`` passes exactly that id to the service when the context
  carries a turn and passes no id when it does not;
* a memory id can reach the tool through no other door: the schema declares
  none and refuses undeclared arguments, and the extractor's entity kinds are
  fixed in code;
* ``MemoryConflictError`` becomes a deterministic tool failure;
* the assistant-turn id is anchored to the user turn id.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest
from app.brain.intent import ExecutionContext
from app.conversation.completion import ASSISTANT_TURN_NAMESPACE, TurnCompletion
from app.conversation.extraction import (
    MEMORY_CATEGORY_KIND,
    MEMORY_SUMMARY_KIND,
    MEMORY_TITLE_KIND,
)
from app.conversation.service import saved_reply
from app.memory.errors import MemoryConflictError
from app.memory.repository import MemoryCategory
from app.tools.builtin.memory_save import (
    DEFINITION,
    TURN_MEMORY_NAMESPACE,
    MemorySaveTool,
    turn_memory_id,
)
from app.tools.errors import ToolExecutionError

from tests.test_memory_routes import FakeSession

USER = UUID("11111111-1111-4111-8111-111111111111")
TURN = UUID("55555555-5555-4555-8555-555555555555")


# ---------------------------------------------------------------------------
# A. ExecutionContext
# ---------------------------------------------------------------------------
def test_turn_id_is_optional_and_absent_by_default() -> None:
    context = ExecutionContext(request_id=uuid4(), user_id=USER)
    assert context.turn_id is None
    assert ExecutionContext(request_id=uuid4(), user_id=USER, turn_id=TURN).turn_id == TURN


# ---------------------------------------------------------------------------
# B. Memory identity
# ---------------------------------------------------------------------------
def test_the_namespace_is_fixed_and_documented() -> None:
    """Changing it would make every earlier turn's replay create a second memory."""
    assert str(TURN_MEMORY_NAMESPACE) == "8cb15239-a496-50b5-9a5f-e3515096f882"
    assert TURN_MEMORY_NAMESPACE != ASSISTANT_TURN_NAMESPACE


def test_the_memory_id_is_deterministic_per_turn() -> None:
    assert turn_memory_id(TURN) == turn_memory_id(TURN) == uuid5(TURN_MEMORY_NAMESPACE, str(TURN))
    assert turn_memory_id(TURN) != turn_memory_id(uuid4())
    # The two ids one turn derives never coincide.
    assert turn_memory_id(TURN) != TurnCompletion().assistant_turn_id(TURN)


class RecordingService:
    """Stands in for MemoryService on the tool: records what save() received."""

    def __init__(self, *, conflict: bool = False) -> None:
        self.conflict = conflict
        self.calls: list[dict[str, Any]] = []

    async def save(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.conflict:
            raise MemoryConflictError("A different memory already has this id.")
        return SimpleNamespace(
            id=kwargs.get("memory_id") or uuid4(),
            title=kwargs["title"],
            category=MemoryCategory(kwargs["category"]),
            created_at=datetime.now(tz=UTC),
        )


def tool_with(service: RecordingService) -> MemorySaveTool:
    tool = MemorySaveTool(FakeSession())  # type: ignore[arg-type]
    tool._service = service  # type: ignore[assignment]
    return tool


async def test_a_turn_keys_the_memory_id_and_no_turn_passes_none() -> None:
    service = RecordingService()
    tool = tool_with(service)

    with_turn = ExecutionContext(request_id=uuid4(), user_id=USER, turn_id=TURN)
    result = await tool.run({"title": "Prefers tea"}, with_turn)
    assert service.calls[-1]["memory_id"] == turn_memory_id(TURN)
    assert result["memory_id"] == str(turn_memory_id(TURN))

    without_turn = ExecutionContext(request_id=uuid4(), user_id=USER)
    await tool.run({"title": "Prefers tea"}, without_turn)
    assert service.calls[-1]["memory_id"] is None  # the direct tool route, unchanged


async def test_a_conflict_is_a_deterministic_tool_failure() -> None:
    tool = tool_with(RecordingService(conflict=True))
    context = ExecutionContext(request_id=uuid4(), user_id=USER, turn_id=TURN)

    with pytest.raises(ToolExecutionError) as refused:
        await tool.run({"title": "Something else"}, context)
    assert "already saved a different memory" in str(refused.value)


def test_the_model_has_no_door_to_the_memory_id() -> None:
    parameters = DEFINITION.parameters
    assert "memory_id" not in parameters["properties"]
    assert parameters["additionalProperties"] is False  # an undeclared argument is refused
    # The extractor bridges exactly these entity kinds and nothing else.
    assert {MEMORY_TITLE_KIND, MEMORY_SUMMARY_KIND, MEMORY_CATEGORY_KIND} == {
        "memory.title",
        "memory.summary",
        "memory.category",
    }


# ---------------------------------------------------------------------------
# J. Assistant id anchored to the user turn
# ---------------------------------------------------------------------------
def test_the_assistant_id_follows_the_user_turn_not_the_request() -> None:
    completion = TurnCompletion()
    assert completion.assistant_turn_id(TURN) == completion.assistant_turn_id(TURN)
    assert completion.assistant_turn_id(TURN) != completion.assistant_turn_id(uuid4())
    assert completion.assistant_turn_id(TURN) == uuid5(ASSISTANT_TURN_NAMESPACE, str(TURN))


def test_the_reconstructed_reply_matches_the_orchestrators_wording() -> None:
    from app.brain.orchestrator import _saved_message

    assert saved_reply("szeretem a teát") == _saved_message({"title": "szeretem a teát"}, {})
    assert saved_reply("  ") == _saved_message({}, {}) == "Saved."
