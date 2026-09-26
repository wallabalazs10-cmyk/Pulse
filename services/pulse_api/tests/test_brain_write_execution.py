"""The Brain's write execution path (M7.2 Step 2).

No database and no model. A write intent that has a tool behind it
(``MEMORY_UPDATE`` -> ``memory.save``) is executed through the tool port,
verified, and answered deterministically. ``handle()`` and ``stream()`` share
one helper, and these tests run every case through both.

What is proven here:

* the tool runs exactly once, with the arguments taken from the intent;
* verification is honoured -- ``False`` is a failure, not a success;
* a refusal keeps its safe message and reaches the user as ``TOOL_FAILED``;
* an unexpected exception stays ``INTERNAL_ERROR`` and leaks nothing;
* the reply is ``Saved: <title>`` with no second model call;
* the trace never carries the title.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import pytest

from app.brain.errors import ToolFailed
from app.brain.events import BrainEvent, ErrorCode, EventType
from app.brain.intent import (
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.brain.orchestrator import BrainOrchestrator, BrainPorts, BrainResult
from app.brain.ports import GatheredInformation
from app.brain.states import BrainState
from app.permissions.capabilities import Capability
from tests.test_brain_orchestrator import FakePermissions, StubExtractor, context

TITLE = "Prefers tea"


class RecordingToolPort:
    """A tool port that records calls and answers as configured."""

    def __init__(
        self,
        *,
        result: dict[str, Any] | None = None,
        raises: BaseException | None = None,
        verifies: bool = True,
        verify_raises: BaseException | None = None,
    ) -> None:
        self.result = result if result is not None else {"memory_id": "m-1", "title": TITLE}
        self.raises = raises
        self.verifies = verifies
        self.verify_raises = verify_raises
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.verified: list[tuple[str, dict[str, Any]]] = []

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        self.executed.append((tool_id, dict(arguments)))
        if self.raises is not None:
            raise self.raises
        return self.result

    async def verify(self, tool_id: str, result: dict[str, Any], context: ExecutionContext) -> bool:
        self.verified.append((tool_id, result))
        if self.verify_raises is not None:
            raise self.verify_raises
        return self.verifies


class CountingGenerator:
    """A response generator that must never be asked to speak for a write."""

    def __init__(self) -> None:
        self.calls = 0
        self.script: list[BrainEvent] = []

    async def generate(
        self, intent: Intent, context: ExecutionContext, information: GatheredInformation
    ) -> AsyncIterator[BrainEvent]:
        self.calls += 1
        for event in self.script:
            yield event


def memory_update(*entities: Entity) -> Intent:
    return Intent(
        goal="remember that I prefer tea",
        request_types=(RequestType.MEMORY_UPDATE,),
        entities=entities or (Entity("memory.title", TITLE),),
        confidence=Confidence.HIGH,
    )


def brain(
    tools: RecordingToolPort,
    *,
    intent: Intent | None = None,
    generator: CountingGenerator | None = None,
) -> BrainOrchestrator:
    return BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(intent or memory_update()),
            tools=tools,
            response=generator or CountingGenerator(),
        ),
    )


# ---------------------------------------------------------------------------
# Both entry points, one helper
# ---------------------------------------------------------------------------
Outcome = tuple[list[BrainEvent], BrainResult | None]
Runner = Callable[[BrainOrchestrator], Coroutine[Any, Any, Outcome]]

TEXT = "remember that I prefer tea"


async def via_handle(orchestrator: BrainOrchestrator) -> Outcome:
    result = await orchestrator.handle(TEXT, context())
    return list(result.events), result


async def via_stream(orchestrator: BrainOrchestrator) -> Outcome:
    return [event async for event in orchestrator.stream(TEXT, context())], None


RUNNERS = [pytest.param(via_handle, id="handle"), pytest.param(via_stream, id="stream")]


def types_of(events: list[BrainEvent]) -> list[EventType]:
    return [event.type for event in events]


def statuses_of(events: list[BrainEvent]) -> list[str]:
    return [str(event.payload["status"]) for event in events if event.type is EventType.TOOL_STATUS]


def text_of(events: list[BrainEvent]) -> str:
    return "".join(
        str(event.payload["text"]) for event in events if event.type is EventType.TEXT_DELTA
    )


def errors_of(events: list[BrainEvent]) -> list[BrainEvent]:
    return [event for event in events if event.type is EventType.ERROR]


# ---------------------------------------------------------------------------
# Success
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("run", RUNNERS)
async def test_a_memory_save_executes_once_verifies_and_answers(run: Runner) -> None:
    tools = RecordingToolPort()
    generator = CountingGenerator()

    events, result = await run(brain(tools, generator=generator))

    assert tools.executed == [("memory.save", {"title": TITLE})]
    assert tools.verified == [("memory.save", tools.result)]
    assert statuses_of(events) == ["started", "completed"]
    tool_ids = {e.payload["tool_id"] for e in events if e.type is EventType.TOOL_STATUS}
    assert tool_ids == {"memory.save"}
    assert text_of(events) == f"Saved: {TITLE}"
    assert types_of(events)[-1] is EventType.RESPONSE_COMPLETED
    assert types_of(events).count(EventType.RESPONSE_COMPLETED) == 1
    assert errors_of(events) == []
    assert generator.calls == 0
    if result is not None:
        assert result.final_state is BrainState.COMPLETE
        assert result.succeeded is True
        assert result.user_message == f"Saved: {TITLE}"


@pytest.mark.parametrize("run", RUNNERS)
async def test_the_event_order_is_the_full_write_sequence(run: Runner) -> None:
    events, _ = await run(brain(RecordingToolPort()))

    assert types_of(events) == [
        EventType.TOOL_STATUS,
        EventType.TOOL_STATUS,
        EventType.RESPONSE_STARTED,
        EventType.TEXT_DELTA,
        EventType.RESPONSE_COMPLETED,
    ]


@pytest.mark.parametrize("run", RUNNERS)
async def test_only_namespaced_entities_become_arguments(run: Runner) -> None:
    intent = memory_update(
        Entity("memory.title", TITLE),
        Entity("memory.category", "PREFERENCE"),
        Entity("person", "Anna"),
        Entity("memory.", "dangling"),
    )
    tools = RecordingToolPort()

    await run(brain(tools, intent=intent))

    assert tools.executed == [("memory.save", {"title": TITLE, "category": "PREFERENCE"})]


async def test_the_title_comes_from_the_executed_arguments_not_the_tool() -> None:
    """The reply says what was asked for; the tool's echo is only a fallback."""
    tools = RecordingToolPort(result={"memory_id": "m-1", "title": "something else"})

    events, _ = await via_handle(brain(tools))

    assert text_of(events) == f"Saved: {TITLE}"


async def test_memory_save_needs_no_confirmation_round_trip() -> None:
    """``memory.save`` declares ``requires_confirmation=False``; the Brain does
    not add a confirmation of its own, so the run reaches COMPLETE without a
    CLARIFICATION stop or any error."""
    tools = RecordingToolPort()

    _, result = await via_handle(brain(tools))

    assert result is not None
    assert result.final_state is BrainState.COMPLETE
    codes = result.trace.rationale_codes()
    assert "AWAITING_USER_CONFIRMATION" not in codes
    assert "CONFIRMATION_PER_TOOL_DEFINITION" in codes
    assert "TOOL_EXECUTING" in codes
    assert "TOOL_VERIFIED" in codes
    assert "ASSEMBLE_ACTION_RESPONSE" in codes


async def test_the_trace_never_carries_the_title() -> None:
    _, result = await via_handle(brain(RecordingToolPort()))

    assert result is not None
    assert TITLE not in str(result.trace.as_dict())


# ---------------------------------------------------------------------------
# Failure: the tool refused
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("run", RUNNERS)
async def test_a_tool_failure_is_reported_as_tool_failed(run: Runner) -> None:
    refusal = ToolFailed("That didn't work.", tool_id="memory.save", failed_step="execution")
    tools = RecordingToolPort(raises=refusal)

    events, result = await run(brain(tools))

    assert len(tools.executed) == 1
    assert tools.verified == []
    assert statuses_of(events) == ["started", "failed"]
    [failure] = errors_of(events)
    assert failure.payload["code"] == ErrorCode.TOOL_FAILED.value
    assert failure.payload["message"] == "That didn't work."
    assert EventType.RESPONSE_COMPLETED not in types_of(events)
    assert EventType.TEXT_DELTA not in types_of(events)
    if result is not None:
        assert result.final_state is BrainState.FAILURE
        assert result.succeeded is False
        assert result.user_message == "That didn't work."


@pytest.mark.parametrize("run", RUNNERS)
async def test_a_confirmation_refusal_is_a_question_not_a_failure(run: Runner) -> None:
    """A tool whose definition requires confirmation is refused by the gateway
    at its ``confirmation`` step. The Brain relays the question with the same
    code the pre-tool write stop used, and nothing claims to have run."""
    refusal = ToolFailed(
        "This would send a message. Shall I go ahead?",
        tool_id="memory.save",
        failed_step="confirmation",
    )
    tools = RecordingToolPort(raises=refusal)

    events, result = await run(brain(tools))

    [question] = errors_of(events)
    assert question.payload["code"] == ErrorCode.VALIDATION_ERROR.value
    assert question.payload["message"] == "This would send a message. Shall I go ahead?"
    assert statuses_of(events) == ["started", "failed"]
    assert EventType.RESPONSE_COMPLETED not in types_of(events)
    if result is not None:
        assert result.succeeded is False


# ---------------------------------------------------------------------------
# Failure: it ran but could not be verified
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("run", RUNNERS)
async def test_an_unverified_write_is_a_failure(run: Runner) -> None:
    tools = RecordingToolPort(verifies=False)

    events, result = await run(brain(tools))

    assert len(tools.executed) == 1
    assert len(tools.verified) == 1
    assert statuses_of(events) == ["started", "failed"]
    [failure] = errors_of(events)
    assert failure.payload["code"] == ErrorCode.TOOL_FAILED.value
    assert failure.payload["message"] == "The action ran but I couldn't confirm it worked."
    assert EventType.RESPONSE_COMPLETED not in types_of(events)
    assert EventType.TEXT_DELTA not in types_of(events)
    if result is not None:
        assert result.final_state is BrainState.FAILURE
        assert result.succeeded is False


# ---------------------------------------------------------------------------
# Failure: an unexpected exception
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("run", RUNNERS)
async def test_an_unexpected_tool_exception_stays_an_internal_error(run: Runner) -> None:
    tools = RecordingToolPort(raises=RuntimeError("dsn=postgres://secret@host/db"))

    events, result = await run(brain(tools))

    assert len(tools.executed) == 1
    assert statuses_of(events) == ["started", "failed"]
    [failure] = errors_of(events)
    assert failure.payload["code"] == ErrorCode.INTERNAL_ERROR.value
    assert failure.payload["message"] == "Something went wrong on my side."
    assert "secret" not in str([event.payload for event in events])
    assert EventType.RESPONSE_COMPLETED not in types_of(events)
    if result is not None:
        assert result.final_state is BrainState.FAILURE
        assert "secret" not in str(result.trace.as_dict())


@pytest.mark.parametrize("run", RUNNERS)
async def test_a_raising_verifier_stays_an_internal_error(run: Runner) -> None:
    tools = RecordingToolPort(verify_raises=RuntimeError("verifier detail"))

    events, _ = await run(brain(tools))

    assert statuses_of(events) == ["started", "failed"]
    [failure] = errors_of(events)
    assert failure.payload["code"] == ErrorCode.INTERNAL_ERROR.value
    assert "verifier detail" not in failure.payload["message"]
    assert EventType.RESPONSE_COMPLETED not in types_of(events)


# ---------------------------------------------------------------------------
# handle() / stream() parity
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "make_tools",
    [
        pytest.param(lambda: RecordingToolPort(), id="success"),
        pytest.param(
            lambda: RecordingToolPort(
                raises=ToolFailed("No.", tool_id="memory.save", failed_step="execution")
            ),
            id="refused",
        ),
        pytest.param(lambda: RecordingToolPort(verifies=False), id="unverified"),
        pytest.param(lambda: RecordingToolPort(raises=RuntimeError("x")), id="exception"),
    ],
)
async def test_handle_and_stream_emit_the_same_events(
    make_tools: Callable[[], RecordingToolPort],
) -> None:
    handled, _ = await via_handle(brain(make_tools()))
    streamed, _ = await via_stream(brain(make_tools()))

    assert types_of(handled) == types_of(streamed)
    assert [e.payload for e in handled] == [e.payload for e in streamed]


# ---------------------------------------------------------------------------
# Gates that come first are unchanged
# ---------------------------------------------------------------------------
async def test_a_write_without_permission_never_reaches_the_tool() -> None:
    tools = RecordingToolPort()
    orchestrator = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=StubExtractor(memory_update()), tools=tools),
    )

    result = await orchestrator.handle("remember that I prefer tea", context())

    assert tools.executed == []
    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert EventType.TOOL_STATUS not in [e.type for e in result.events]


async def test_a_mixed_write_with_an_unimplemented_action_does_not_half_run() -> None:
    tools = RecordingToolPort()
    intent = Intent(
        request_types=(RequestType.MEMORY_UPDATE, RequestType.ACTION),
        entities=(Entity("memory.title", TITLE),),
        confidence=Confidence.HIGH,
    )

    _, result = await via_handle(brain(tools, intent=intent))

    assert tools.executed == []
    assert result is not None
    assert result.final_state is BrainState.CLARIFICATION
