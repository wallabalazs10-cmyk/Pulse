"""Ports the Brain orchestrates.

Protocols, not implementations. The Brain depends only on these, so each later
task can supply the real thing without the orchestrator changing shape --
Brain v0.4 §32/§37: provider-specific detail stays isolated, and a provider
switch must remain architecturally possible.

    IntentExtractor   TASK 07-08  (a model produces the intent)
    ResponseGenerator TASK 08      (a model produces the reply)
    ContextResolver   TASK 15
    MemoryPort        TASK 12-13
    KnowledgePort     TASK 16
    ToolPort          TASK 18

Every port has a null implementation below. They are not test doubles: they are
what a build that has not reached that task actually runs, and each one reports
its absence explicitly rather than returning a plausible empty value. Brain
v0.4 §33 -- unsupported capabilities must be reported, never silently degraded.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.brain.events import BrainEvent
from app.brain.intent import ExecutionContext, Intent


@dataclass(frozen=True, slots=True)
class GatheredInformation:
    """What the information-gathering step collected.

    ``sources`` records where each piece came from, so a later response can say
    what it is based on and a trace can show what was consulted.
    """

    context_summary: str | None = None
    memories: tuple[str, ...] = ()
    knowledge: tuple[str, ...] = ()
    conversation: tuple[str, ...] = ()
    """Excerpts of the person's recent conversations, fenced (M11)."""
    sources: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = field(default=())
    """Capabilities that were required but could not be provided."""

    def is_complete(self) -> bool:
        return not self.unavailable


@runtime_checkable
class IntentExtractor(Protocol):
    """Turns a raw request into a proposed :class:`Intent`.

    Output is a *proposal*. The orchestrator overrides every security-sensitive
    field with server-derived values before acting on it.
    """

    async def extract(self, text: str, context: ExecutionContext) -> Intent: ...


@runtime_checkable
class ResponseGenerator(Protocol):
    """Produces the reply as Brain events.

    Added by TASK 08. Without it the Brain could decide but not answer, and the
    conversation layer would have to call the model itself -- which would move
    orchestration out of the Brain and break the invariant that nothing calls
    Pulse's modules around it.

    The Brain never learns which provider is behind this. An implementation is
    injected, so ``app.brain`` still imports nothing from the model gateway.
    """

    def generate(
        self,
        intent: Intent,
        context: ExecutionContext,
        information: GatheredInformation,
    ) -> AsyncIterator[BrainEvent]: ...


@runtime_checkable
class ContextResolver(Protocol):
    """Resolves the active conversation context (TASK 15)."""

    async def resolve(self, context: ExecutionContext) -> str | None: ...


@runtime_checkable
class MemoryPort(Protocol):
    """Reads long-term memory (TASK 12-13)."""

    async def retrieve(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]: ...


@runtime_checkable
class ConversationPort(Protocol):
    """Reads the person's own recent conversations for a summary (M11)."""

    async def summarise(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]: ...


@runtime_checkable
class KnowledgePort(Protocol):
    """Retrieves live information (TASK 16)."""

    async def query(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]: ...


@runtime_checkable
class ToolPort(Protocol):
    """Executes an approved tool and verifies the result (TASK 18-19)."""

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]: ...

    async def verify(
        self, tool_id: str, result: dict[str, Any], context: ExecutionContext
    ) -> bool: ...


class NotImplementedPort:
    """Base for ports whose owning task has not landed.

    Reports the gap by name instead of returning an empty result. An empty
    result would read as "the user has no memories" rather than "memory does
    not exist yet", and that difference is the whole point of Brain v0.4 §33.
    """

    capability: str = "unknown"

    def __repr__(self) -> str:
        return f"<{type(self).__name__} capability={self.capability!r} unimplemented>"


class NullResponseGenerator(NotImplementedPort):
    """Raises rather than yielding an empty stream.

    An empty stream would be indistinguishable from a model that answered with
    nothing, which is the confusion the unavailability rule exists to prevent.
    """

    capability = "response"

    async def generate(
        self,
        intent: Intent,
        context: ExecutionContext,
        information: GatheredInformation,
    ) -> AsyncIterator[BrainEvent]:
        raise NotImplementedError("Response generation requires a model gateway.")
        yield  # type: ignore[unreachable]  # pragma: no cover - makes this an async generator


class NullContextResolver(NotImplementedPort):
    capability = "context"

    async def resolve(self, context: ExecutionContext) -> str | None:
        return None


class NullMemoryPort(NotImplementedPort):
    capability = "memory.read"

    async def retrieve(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        return ()


class NullConversationPort(NotImplementedPort):
    capability = "conversation.read"

    async def summarise(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        return ()


class NullKnowledgePort(NotImplementedPort):
    capability = "knowledge"

    async def query(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        return ()


class NullToolPort(NotImplementedPort):
    capability = "tools"

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        raise NotImplementedError("Tool execution is not wired for this turn")

    async def verify(self, tool_id: str, result: dict[str, Any], context: ExecutionContext) -> bool:
        return False


__all__ = [
    "ContextResolver",
    "GatheredInformation",
    "IntentExtractor",
    "KnowledgePort",
    "MemoryPort",
    "NotImplementedPort",
    "NullContextResolver",
    "NullKnowledgePort",
    "NullMemoryPort",
    "NullResponseGenerator",
    "NullToolPort",
    "ResponseGenerator",
    "ToolPort",
]
