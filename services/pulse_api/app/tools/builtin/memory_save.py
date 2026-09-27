"""The first safe tool: save a memory.

Blueprint §17.1 lists "create/update memory" among the MVP tools. It is the
right first one: it exercises every gate the gateway provides — a real
capability requirement, a genuine side effect, and a verification that can
actually fail — while touching only tables Pulse already owns. No new
migration, no external provider, no operating-system access.

**Verification is a real read-back**, not a `return True`. The tool re-reads the
memory it claims to have created, through the same RLS-scoped session, and
compares the title. Actions v0.1 §4 asks for a verification step; one that
always succeeds is decoration, and would let a silently failed write be
reported as done.

The tool never touches the database directly. It goes through
:class:`MemoryService`, so the permission check, validation, source labelling
and revision history from TASK 12 all still apply — the gateway's permission
gate and the service's own check are independent, and both must pass.

**The memory's id is keyed to the turn** (M8.1, ADR 0003 addendum). When the
execution context carries a persisted user turn, the memory id is
``uuid5(TURN_MEMORY_NAMESPACE, str(turn_id))``, so running the same turn again
finds the same memory instead of creating a second one. The id is never an
argument: the schema below does not declare one, the gateway refuses
undeclared arguments, and the context is server-owned -- the model has no path
to it. Without a turn (the direct tool route, tests) nothing changes.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from app.brain.intent import ExecutionContext, RiskLevel
from app.common.database import AuthenticatedSession
from app.memory.errors import MemoryConflictError, MemoryNotFoundError, MemoryPermissionError
from app.memory.repository import MemoryCategory
from app.memory.service import MemoryService
from app.permissions.capabilities import Capability
from app.tools.contracts import SideEffect, ToolDefinition
from app.tools.errors import ToolExecutionError, ToolPermissionError

TOOL_ID = "memory.save"

#: MEDIUM, not LOW. Storing something about a person is a change to what Pulse
#: believes about them -- recoverable, since memories are editable and
#: deletable, but not nothing. LOW is for operations that leave no trace.
RISK = RiskLevel.MEDIUM

#: Namespace for the turn-keyed memory id (M8.1). Fixed for the lifetime of
#: the product: changing it would make every earlier turn's replay create a
#: second memory. Distinct from the assistant-turn namespace on purpose, so
#: the two derived ids of one turn can never coincide.
TURN_MEMORY_NAMESPACE: Final = uuid5(NAMESPACE_URL, "pulse.turn-memory")


def turn_memory_id(turn_id: UUID) -> UUID:
    """The one memory id a given user turn may save under."""
    return uuid5(TURN_MEMORY_NAMESPACE, str(turn_id))


DEFINITION = ToolDefinition(
    tool_id=TOOL_ID,
    description="Remember something the user asked Pulse to keep.",
    risk=RISK,
    side_effect=SideEffect.CREATES,
    scope="save a new memory to your long-term memory",
    required_permissions=frozenset({Capability.LONG_TERM_MEMORY}),
    parameters={
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 200},
            "summary": {"type": "string", "maxLength": 4000},
            "category": {
                "type": "string",
                "enum": [category.value for category in MemoryCategory],
            },
            "importance": {"type": "integer", "minimum": 0, "maximum": 100},
        },
        "required": ["title"],
        # Default-deny is inherited from the validator; stated here so a future
        # edit to this schema does not quietly loosen it.
        "additionalProperties": False,
    },
)


class MemorySaveTool:
    """Executor for :data:`DEFINITION`.

    Constructed per request with the caller's authenticated session, so
    everything it does is scoped to that user by row level security. It holds
    no credential and opens no privileged connection.
    """

    __slots__ = ("_service", "_session")

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session
        self._service = MemoryService(session)

    async def run(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        """Save the memory and return what was created.

        ``context`` is deliberately not used to choose an owner: ownership
        comes from the session's identity, which row level security enforces.
        Taking the user id from the invocation would make the tool's ownership
        a function of whatever the caller passed in. It *is* used for the
        turn: a turn-keyed id makes a re-run of the same turn idempotent.
        """
        memory_id = turn_memory_id(context.turn_id) if context.turn_id is not None else None

        category = MemoryCategory(
            arguments.get("category") or MemoryCategory.OTHER.value
        )

        try:
            memory = await self._service.save(
                category=category,
                title=str(arguments["title"]),
                summary=arguments.get("summary"),
                importance=int(arguments.get("importance", 50)),
                memory_id=memory_id,
            )
        except MemoryPermissionError as exc:
            # The gateway already checked, but the service checks again. If the
            # two ever disagree the service wins, because it is closer to the
            # data.
            raise ToolPermissionError(str(exc)) from None
        except MemoryConflictError:
            # This turn already saved something else under its id. A
            # deterministic refusal, not a crash: nothing is overwritten.
            raise ToolExecutionError(
                "This turn already saved a different memory; nothing was changed."
            ) from None
        except ValueError as exc:
            raise ToolExecutionError(str(exc)) from None

        return {
            "memory_id": str(memory.id),
            "title": memory.title,
            "category": memory.category.value,
            "created_at": memory.created_at.isoformat(),
        }

    async def verify(
        self, result: dict[str, Any], context: ExecutionContext
    ) -> bool:
        """Read the memory back and confirm it is really there.

        Returns ``False`` rather than raising when the memory cannot be found:
        the gateway treats an unverified result as a failure, and "I could not
        confirm it" is the honest report. Raising would look like a broken
        tool rather than an unconfirmed action.
        """
        del context

        raw_id = result.get("memory_id")
        if not isinstance(raw_id, str):
            return False

        try:
            memory = await self._service.get(UUID(raw_id))
        except (MemoryNotFoundError, MemoryPermissionError, ValueError):
            return False

        # Compare the content, not merely existence: a row that exists with the
        # wrong title is not the memory the user asked for.
        return memory.title == result.get("title") and memory.deleted_at is None


__all__ = [
    "DEFINITION",
    "RISK",
    "TOOL_ID",
    "TURN_MEMORY_NAMESPACE",
    "MemorySaveTool",
    "turn_memory_id",
]
