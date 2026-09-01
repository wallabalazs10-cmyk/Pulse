"""Tool registry.

The allow-list. A tool that is not registered here does not exist as far as the
gateway is concerned, which is the mechanism behind TASK 18's acceptance
criterion: model output naming a plausible tool reaches nothing.

**Empty by default.** TASK 18 builds the gate; TASK 19 registers the first tool
through it. Shipping a registry pre-populated with something executable would
mean the gate had never been exercised against an empty case.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from app.brain.intent import ExecutionContext
from app.common.database import AuthenticatedSession
from app.tools.builtin import memory_save
from app.tools.contracts import ToolDefinition
from app.tools.errors import ToolNotFoundError


@runtime_checkable
class ToolExecutor(Protocol):
    """What actually performs a tool's work.

    Kept separate from :class:`ToolDefinition` so the declaration -- risk,
    scope, permissions, schema -- can be inspected, listed and reasoned about
    without the ability to run anything.
    """

    async def run(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]: ...

    async def verify(
        self, result: dict[str, Any], context: ExecutionContext
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """A declaration paired with its executor."""

    definition: ToolDefinition
    executor: ToolExecutor


class ToolRegistry:
    """Holds the tools the gateway is willing to run."""

    __slots__ = ("_tools",)

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(self, definition: ToolDefinition, executor: ToolExecutor) -> None:
        """Add a tool.

        A duplicate id is refused rather than overwritten. Silently replacing a
        registration would let a later import change what an existing tool id
        does -- the same name, different behaviour, no error anywhere.
        """
        if definition.tool_id in self._tools:
            raise ValueError(f"Tool {definition.tool_id!r} is already registered.")
        self._tools[definition.tool_id] = RegisteredTool(definition, executor)

    def get(self, tool_id: str) -> RegisteredTool:
        """Look up a tool, or raise :class:`ToolNotFoundError`.

        The error names no alternatives and offers no suggestions. Telling a
        caller which tools *do* exist turns a failed guess into a directory.
        """
        tool = self._tools.get(tool_id)
        if tool is None:
            raise ToolNotFoundError("That operation isn't available.")
        return tool

    def contains(self, tool_id: str) -> bool:
        return tool_id in self._tools

    def definitions(self) -> tuple[ToolDefinition, ...]:
        """Every declaration, for a model prompt or a settings screen."""
        return tuple(
            tool.definition for tool in sorted(self._tools.values(), key=_by_id)
        )

    def __len__(self) -> int:
        return len(self._tools)


def _by_id(tool: RegisteredTool) -> str:
    return tool.definition.tool_id


def build_registry(session: AuthenticatedSession) -> ToolRegistry:
    """Construct the registry for one authenticated caller.

    Per request rather than per process, because an executor holds the caller's
    RLS-scoped session. A process-wide registry would either need a privileged
    connection or would have to be handed a session at call time -- the first is
    a security hole, the second makes every executor signature carry a database
    handle it may not need.

    Registration happens here so that adding a tool means adding one line in one
    place, and so the set of runnable tools is inspectable in a single function.
    """
    registry = ToolRegistry()
    registry.register(memory_save.DEFINITION, memory_save.MemorySaveTool(session))
    return registry


__all__ = [
    "RegisteredTool",
    "ToolExecutor",
    "ToolRegistry",
    "build_registry",
]
