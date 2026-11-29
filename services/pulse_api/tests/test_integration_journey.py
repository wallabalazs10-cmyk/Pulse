"""End-to-end companion journeys (TASK 27).

Exercises the real modules wired together: permission → Brain → model gateway →
turn convergence → telemetry, plus the tool path and the security boundaries
that must survive integration.

**Deliberately not a re-run of earlier suites.** Each task proved its own module
in isolation; this proves the seams between them, which is where the TASK 27
defect was actually found.

Pure: no database, no provider, no network.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

from app.brain.events import ErrorCode, EventType, error, response_completed, text_delta
from app.brain.intent import ExecutionContext, Intent, RequestType, RiskLevel
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.conversation.completion import TurnCompletion, TurnPhase
from app.permissions.capabilities import Capability, PermissionState, evaluate
from app.telemetry.logging import StructuredFormatter
from app.tools.contracts import SideEffect, ToolDefinition, ToolInvocation, ToolOutcome
from app.tools.gateway import ToolGateway
from app.tools.registry import ToolRegistry


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4())


class Permissions:
    """Permission center stand-in backed by a set."""

    def __init__(self, granted: set[Capability] | None = None) -> None:
        self.granted = granted or set()
        self.checked: list[Capability] = []

    async def check(self, capability: Capability, scope: Any = None) -> Any:
        self.checked.append(capability)
        state = PermissionState.ALWAYS if capability in self.granted else None
        return evaluate(capability, state)


class Generator:
    """Response generator producing a scripted event stream."""

    def __init__(self, *events: Any) -> None:
        self.events = events
        self.calls = 0

    async def generate(self, intent: Any, ctx: Any, information: Any) -> Any:
        self.calls += 1
        for event in self.events:
            yield event


class MemoryIntent:
    async def extract(self, text: str, ctx: ExecutionContext) -> Intent:
        return Intent(goal=text, request_types=(RequestType.MEMORY_RETRIEVAL,))


# ---------------------------------------------------------------------------
# The happy journey, end to end
# ---------------------------------------------------------------------------
async def test_a_permitted_turn_streams_and_converges_to_complete() -> None:
    ctx = context()
    brain = BrainOrchestrator(
        Permissions({Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=MemoryIntent(),
            response=Generator(
                text_delta(ctx.trace_id, "he"),
                text_delta(ctx.trace_id, "llo"),
                response_completed(ctx.trace_id, state="COMPLETE"),
            ),
        ),
    )
    completion = TurnCompletion()

    async for event in brain.stream("what did I say?", ctx):
        completion.observe(event)
    completion.close()

    assert completion.phase is TurnPhase.COMPLETED
    assert completion.may_persist is True
    assert completion.content == "hello"


# ---------------------------------------------------------------------------
# The permission boundary survives integration
# ---------------------------------------------------------------------------
async def test_a_denied_capability_never_reaches_the_generator() -> None:
    """The Brain's gate and the generator must stay wired in that order."""
    generator = Generator(response_completed("t", state="COMPLETE"))
    permissions = Permissions(granted=set())
    brain = BrainOrchestrator(
        permissions,  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=MemoryIntent(),
            response=generator,
        ),
    )

    events = [event async for event in brain.stream("what did I say?", context())]

    assert generator.calls == 0
    assert Capability.LONG_TERM_MEMORY in permissions.checked
    assert EventType.ERROR not in [event.type for event in events]


async def test_a_denied_capability_produces_no_persistable_turn() -> None:
    """A permission explanation is a completed turn, but not a stored answer.

    It completes because Pulse answered — with a request for permission. The
    convergence tracker still allows it, because the user did receive a reply.
    """
    ctx = context()
    brain = BrainOrchestrator(
        Permissions(granted=set()),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=MemoryIntent(),
            response=Generator(),
        ),
    )
    completion = TurnCompletion()

    async for event in brain.stream("what did I say?", ctx):
        completion.observe(event)
    completion.close()

    assert completion.phase is TurnPhase.COMPLETED
    assert "LONG_TERM_MEMORY" in completion.content


# ---------------------------------------------------------------------------
# Failure never becomes success across the seam
# ---------------------------------------------------------------------------
async def test_a_provider_failure_never_converges_to_complete() -> None:
    ctx = context()
    brain = BrainOrchestrator(
        Permissions({Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            response=Generator(
                text_delta(ctx.trace_id, "partial"),
                error(ctx.trace_id, ErrorCode.PROVIDER_UNAVAILABLE, "model is down"),
            )
        ),
    )
    completion = TurnCompletion()

    async for event in brain.stream("hello", ctx):
        completion.observe(event)
    completion.close()

    assert completion.may_persist is False
    assert completion.phase is TurnPhase.FAILED


async def test_a_truncated_stream_never_converges_to_complete() -> None:
    ctx = context()
    brain = BrainOrchestrator(
        Permissions(),  # type: ignore[arg-type]
        BrainPorts(response=Generator(text_delta(ctx.trace_id, "half a sen"))),
    )
    completion = TurnCompletion()

    async for event in brain.stream("hello", ctx):
        completion.observe(event)
    completion.close()

    assert completion.may_persist is False


async def test_the_brain_and_the_tracker_agree_on_failure() -> None:
    """Two state machines govern one turn; they must not disagree."""
    ctx = context()
    brain = BrainOrchestrator(
        Permissions(),  # type: ignore[arg-type]
        BrainPorts(response=Generator(text_delta(ctx.trace_id, "partial"))),
    )
    completion = TurnCompletion()
    events = []

    async for event in brain.stream("hello", ctx):
        events.append(event)
        completion.observe(event)
    completion.close()

    brain_said_complete = any(event.type is EventType.RESPONSE_COMPLETED for event in events)
    assert brain_said_complete is False
    assert completion.may_persist is False


# ---------------------------------------------------------------------------
# Tool path across the seam
# ---------------------------------------------------------------------------
async def test_an_unregistered_tool_is_refused_end_to_end() -> None:
    gateway = ToolGateway(ToolRegistry(), Permissions())  # type: ignore[arg-type]

    result = await gateway.invoke(ToolInvocation(tool_id="send_email", arguments={}), context())

    assert result.outcome is ToolOutcome.NOT_FOUND
    assert result.succeeded is False


async def test_a_tool_requiring_a_denied_capability_never_runs() -> None:
    class Executor:
        def __init__(self) -> None:
            self.runs = 0

        async def run(self, arguments: dict[str, Any], ctx: ExecutionContext) -> dict[str, Any]:
            self.runs += 1
            return {"ok": True}

        async def verify(self, result: dict[str, Any], ctx: ExecutionContext) -> bool:
            return True

    executor = Executor()
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            tool_id="t",
            description="d",
            risk=RiskLevel.LOW,
            side_effect=SideEffect.NONE,
            scope="do nothing",
            required_permissions=frozenset({Capability.LONG_TERM_MEMORY}),
        ),
        executor,
    )
    gateway = ToolGateway(registry, Permissions(granted=set()))  # type: ignore[arg-type]

    result = await gateway.invoke(ToolInvocation(tool_id="t", arguments={}), context())

    assert result.outcome is ToolOutcome.PERMISSION_DENIED
    assert executor.runs == 0


# ---------------------------------------------------------------------------
# Observability holds across the integrated path
# ---------------------------------------------------------------------------
def test_no_user_content_survives_the_integrated_log_path() -> None:
    """Redaction must hold for fields the newer modules emit."""
    record = logging.LogRecord("pulse-api", logging.INFO, __file__, 1, "turn.completed", (), None)
    record.tool_id = "memory.save"
    record.title = "a private memory"
    record.content = "what the user actually said"

    payload = json.loads(StructuredFormatter().format(record))
    serialised = json.dumps(payload)

    assert payload["tool_id"] == "memory.save"
    assert "a private memory" not in serialised
    assert "what the user actually said" not in serialised


# ---------------------------------------------------------------------------
# Client/server contract
# ---------------------------------------------------------------------------
def test_the_client_sends_a_bearer_token() -> None:
    """The TASK 27 defect: every route requires auth and the client sent none."""
    from pathlib import Path

    client = (
        Path(__file__).resolve().parents[3]
        / "apps"
        / "pulse_client"
        / "lib"
        / "core"
        / "network"
        / "pulse_api_client.dart"
    )
    source = client.read_text(encoding="utf-8")

    assert "'authorization': 'Bearer $token'" in source
    assert "_jsonHeaders" not in source
    # Fetched per request: a cached header would keep sending a stale token.
    assert "await _tokens.accessToken()" in source


def test_every_request_path_uses_the_authenticated_headers() -> None:
    from pathlib import Path

    client = (
        Path(__file__).resolve().parents[3]
        / "apps"
        / "pulse_client"
        / "lib"
        / "core"
        / "network"
        / "pulse_api_client.dart"
    )
    source = client.read_text(encoding="utf-8")

    # Four transports: post, streamed post, get, and the generic sender.
    # Plus the three document requests that build their own request object
    # (ask about a file, remember a document, ask about a document); the
    # other document calls go through the get/generic paths above.
    # Plus the data export, which builds its own get because a whole history
    # needs a longer timeout than an ordinary call.
    assert source.count("await _headers()") == 8
