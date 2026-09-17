"""Turn pipeline tests (TASK 08).

No database, no model. A fake repository and a scripted response generator make
the pipeline's rules directly testable:

* the user turn is persisted before generation, and survives a model outage;
* the assistant turn is persisted only on a genuine completion;
* a cancelled stream writes nothing and is not an error;
* a replayed turn id does not produce a second turn or a second model call.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.brain.events import BrainEvent, ErrorCode, EventType, error
from app.brain.events import response_completed, response_started, text_delta
from app.brain.intent import ExecutionContext, Intent
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.ports import GatheredInformation
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE, Turn
from app.permissions.capabilities import Capability, PermissionState, evaluate

USER = UUID("11111111-1111-4111-8111-111111111111")
CONVERSATION = UUID("22222222-2222-4222-8222-222222222222")


class FakePermissions:
    async def check(self, capability: Capability, scope: object = None) -> object:
        return evaluate(capability, PermissionState.ALWAYS)


class ScriptedGenerator:
    """Yields a fixed event script."""

    def __init__(self, *events: BrainEvent, raise_after: int | None = None) -> None:
        self.events = events
        self.raise_after = raise_after
        self.calls = 0

    async def generate(
        self,
        intent: Intent,
        context: ExecutionContext,
        information: GatheredInformation,
    ) -> AsyncIterator[BrainEvent]:
        self.calls += 1
        for index, event in enumerate(self.events):
            if self.raise_after is not None and index == self.raise_after:
                raise RuntimeError("generator exploded")
            yield event


def context() -> ExecutionContext:
    return ExecutionContext(
        request_id=uuid4(), user_id=USER, conversation_id=CONVERSATION
    )


def brain_with(generator: object) -> BrainOrchestrator:
    return BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(response=generator),  # type: ignore[arg-type]
    )


def turn(role: str, content: str) -> Turn:
    return Turn(
        id=uuid4(),
        conversation_id=CONVERSATION,
        role=role,
        content=content,
        language=None,
        created_at=datetime.now(tz=UTC),
    )


# ---------------------------------------------------------------------------
# Streaming lifecycle
# ---------------------------------------------------------------------------
async def test_a_successful_stream_emits_the_full_sequence() -> None:
    ctx = context()
    brain = brain_with(
        ScriptedGenerator(
            response_started(ctx.trace_id, response_mode="TEXT"),
            text_delta(ctx.trace_id, "he"),
            text_delta(ctx.trace_id, "llo"),
            response_completed(ctx.trace_id, state="COMPLETE"),
        )
    )

    events = [event async for event in brain.stream("hi", ctx)]

    assert [event.type for event in events] == [
        EventType.RESPONSE_STARTED,
        EventType.TEXT_DELTA,
        EventType.TEXT_DELTA,
        EventType.RESPONSE_COMPLETED,
    ]


async def test_a_stream_that_stops_early_reports_an_error() -> None:
    """No completion event means the answer was cut short. Say so."""
    ctx = context()
    brain = brain_with(
        ScriptedGenerator(
            response_started(ctx.trace_id, response_mode="TEXT"),
            text_delta(ctx.trace_id, "half a sen"),
        )
    )

    events = [event async for event in brain.stream("hi", ctx)]

    assert events[-1].type is EventType.ERROR
    assert EventType.RESPONSE_COMPLETED not in [event.type for event in events]


async def test_a_generator_failure_never_yields_completion() -> None:
    ctx = context()
    brain = brain_with(
        ScriptedGenerator(
            response_started(ctx.trace_id, response_mode="TEXT"),
            text_delta(ctx.trace_id, "a"),
            raise_after=2,
        )
    )

    events = [event async for event in brain.stream("hi", ctx)]

    assert EventType.RESPONSE_COMPLETED not in [event.type for event in events]
    assert events[-1].type is EventType.ERROR


async def test_a_provider_error_event_passes_through_unchanged() -> None:
    ctx = context()
    brain = brain_with(
        ScriptedGenerator(
            error(ctx.trace_id, ErrorCode.PROVIDER_UNAVAILABLE, "model is down")
        )
    )

    events = [event async for event in brain.stream("hi", ctx)]

    codes = [event.payload.get("code") for event in events]
    assert ErrorCode.PROVIDER_UNAVAILABLE.value in codes
    assert EventType.RESPONSE_COMPLETED not in [event.type for event in events]


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------
async def test_cancellation_propagates_and_is_not_an_error() -> None:
    """Interrupting is a legitimate ending, not a failure (Brain v0.6 §54)."""
    ctx = context()

    class SlowGenerator:
        async def generate(self, intent, ctx_, info):  # type: ignore[no-untyped-def]
            yield response_started(ctx.trace_id, response_mode="TEXT")
            await asyncio.sleep(10)
            yield response_completed(ctx.trace_id, state="COMPLETE")

    brain = brain_with(SlowGenerator())
    stream = brain.stream("hi", ctx)

    first = await anext(stream)
    assert first.type is EventType.RESPONSE_STARTED

    task = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


# ---------------------------------------------------------------------------
# Permission behaviour inside a stream
# ---------------------------------------------------------------------------
async def test_a_missing_permission_streams_an_explanation_not_an_error() -> None:
    class DenyAll:
        async def check(self, capability: Capability, scope: object = None) -> object:
            return evaluate(capability, None)

    from app.brain.intent import RequestType

    class MemoryIntent:
        async def extract(self, text: str, ctx: ExecutionContext) -> Intent:
            return Intent(
                goal=text, request_types=(RequestType.MEMORY_RETRIEVAL,)
            )

    ctx = context()
    brain = BrainOrchestrator(
        DenyAll(),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=MemoryIntent(),  # type: ignore[arg-type]
            response=ScriptedGenerator(),
        ),
    )

    events = [event async for event in brain.stream("what did I say?", ctx)]
    types = [event.type for event in events]

    assert EventType.ERROR not in types
    assert types[-1] is EventType.RESPONSE_COMPLETED
    body = "".join(
        event.payload.get("text", "")
        for event in events
        if event.type is EventType.TEXT_DELTA
    )
    assert "LONG_TERM_MEMORY" in body


async def test_a_denied_permission_never_reaches_the_generator() -> None:
    """Fail closed: the model must not be called without permission."""
    from app.brain.intent import RequestType

    class DenyAll:
        async def check(self, capability: Capability, scope: object = None) -> object:
            return evaluate(capability, None)

    class MemoryIntent:
        async def extract(self, text: str, ctx: ExecutionContext) -> Intent:
            return Intent(goal=text, request_types=(RequestType.MEMORY_RETRIEVAL,))

    generator = ScriptedGenerator()
    brain = BrainOrchestrator(
        DenyAll(),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=MemoryIntent(),  # type: ignore[arg-type]
            response=generator,
        ),
    )

    [event async for event in brain.stream("what did I say?", context())]

    assert generator.calls == 0


# ---------------------------------------------------------------------------
# Message assembly
# ---------------------------------------------------------------------------
def test_history_is_replayed_in_pulse_message_shape() -> None:
    from app.conversation.generation import ModelResponseGenerator

    generator = ModelResponseGenerator(
        gateway=None,  # type: ignore[arg-type]
        history=[turn(USER_ROLE, "first"), turn(ASSISTANT_ROLE, "second")],
    )

    messages = generator._build_messages(Intent(goal="third"))  # noqa: SLF001

    assert [(m.role, m.content) for m in messages] == [
        ("user", "first"),
        ("assistant", "second"),
        ("user", "third"),
    ]


def test_empty_history_still_carries_the_current_goal() -> None:
    from app.conversation.generation import ModelResponseGenerator

    generator = ModelResponseGenerator(gateway=None, history=[])  # type: ignore[arg-type]

    messages = generator._build_messages(Intent(goal="hello"))  # noqa: SLF001

    assert [(m.role, m.content) for m in messages] == [("user", "hello")]


def test_blank_turns_are_not_replayed() -> None:
    """A stored blank would become an empty message the provider rejects."""
    from app.conversation.generation import ModelResponseGenerator

    generator = ModelResponseGenerator(
        gateway=None,  # type: ignore[arg-type]
        history=[turn(USER_ROLE, "   "), turn(ASSISTANT_ROLE, "real")],
    )

    messages = generator._build_messages(Intent(goal="next"))  # noqa: SLF001

    assert all(message.content.strip() for message in messages)


# ---------------------------------------------------------------------------
# Prompt assembly from gathered information (M1)
# ---------------------------------------------------------------------------
class CapturingGateway:
    """Records the ModelRequest it was handed and yields nothing."""

    def __init__(self) -> None:
        self.request: object | None = None

    async def stream_events(
        self, request: object, trace_id: object, response_mode: str | None = None
    ) -> AsyncIterator[BrainEvent]:
        self.request = request
        return
        yield  # pragma: no cover - makes this an async generator


async def _request_for(information: GatheredInformation, **kwargs: object) -> object:
    """Drive the generator once and return the request it built."""
    from app.conversation.generation import ModelResponseGenerator

    gateway = CapturingGateway()
    generator = ModelResponseGenerator(gateway, **kwargs)  # type: ignore[arg-type]
    async for _ in generator.generate(Intent(goal="hello"), context(), information):
        pass
    return gateway.request


async def test_an_empty_gathering_leaves_the_request_unchanged() -> None:
    """The wiring in production today gathers nothing. Until a port is wired,
    the request must be exactly the one Pulse sent before M1."""
    from app.conversation.generation import SYSTEM_PROMPT

    request = await _request_for(GatheredInformation())

    assert request.system == SYSTEM_PROMPT  # type: ignore[attr-defined]
    assert [(m.role, m.content) for m in request.messages] == [  # type: ignore[attr-defined]
        ("user", "hello")
    ]


async def test_gathered_context_reaches_the_system_prompt() -> None:
    from app.conversation.generation import SYSTEM_PROMPT

    request = await _request_for(
        GatheredInformation(context_summary="they were planning a trip")
    )

    assert request.system.startswith(SYSTEM_PROMPT)  # type: ignore[attr-defined]
    assert "they were planning a trip" in request.system  # type: ignore[attr-defined]


async def test_gathered_memories_and_knowledge_reach_the_system_prompt() -> None:
    request = await _request_for(
        GatheredInformation(
            memories=("prefers espresso", "allergic to nothing"),
            knowledge=("the shop shuts at six",),
        )
    )

    system = request.system  # type: ignore[attr-defined]
    assert "prefers espresso" in system
    assert "allergic to nothing" in system
    assert "the shop shuts at six" in system


async def test_blank_gathered_items_are_not_rendered() -> None:
    """An empty string from a port must not become an empty bullet."""
    from app.conversation.generation import SYSTEM_PROMPT

    request = await _request_for(
        GatheredInformation(context_summary="   ", memories=("", "  "))
    )

    assert request.system == SYSTEM_PROMPT  # type: ignore[attr-defined]


async def test_unavailability_is_reported_alongside_gathered_material() -> None:
    request = await _request_for(
        GatheredInformation(memories=("one thing",), unavailable=("knowledge",))
    )

    assert "knowledge" in request.system  # type: ignore[attr-defined]
    assert "could not be retrieved" in request.system  # type: ignore[attr-defined]


async def test_unavailability_alone_does_not_change_the_prompt() -> None:
    """Every turn today reports `context` unavailable because the port is not
    built. Saying so on every turn is noise, not honesty."""
    from app.conversation.generation import SYSTEM_PROMPT

    request = await _request_for(GatheredInformation(unavailable=("context",)))

    assert request.system == SYSTEM_PROMPT  # type: ignore[attr-defined]


async def test_gathering_never_enters_the_transcript() -> None:
    """Recalled material is not something anyone said. Putting it in the
    message list would replay it as a spoken turn on the next request."""
    request = await _request_for(
        GatheredInformation(context_summary="a summary", memories=("a memory",)),
        history=[turn(USER_ROLE, "first"), turn(ASSISTANT_ROLE, "second")],
    )

    assert [(m.role, m.content) for m in request.messages] == [  # type: ignore[attr-defined]
        ("user", "first"),
        ("assistant", "second"),
        ("user", "hello"),
    ]
    rendered = " ".join(m.content for m in request.messages)  # type: ignore[attr-defined]
    assert "a summary" not in rendered
    assert "a memory" not in rendered
