"""Orchestration loop tests (TASK 06).

No database and no model. A fake permission center supplies decisions, and the
ports are stubs, so the loop's guarantees can be tested directly:

* the permission gate is always passed before capabilities are used;
* a missing permission produces an explanation, not an error;
* a model proposal cannot narrow what is required;
* failure is never reported as success;
* an unavailable capability stops the run before information is gathered.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.brain import routing
from app.brain.events import ErrorCode, EventType
from app.brain.intent import (
    Confidence,
    ExecutionContext,
    Intent,
    RequestType,
    RiskLevel,
)
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.ports import GatheredInformation
from app.brain.states import BrainState
from app.permissions.capabilities import (
    Capability,
    DecisionReason,
    PermissionDecision,
    PermissionState,
    evaluate,
)


class FakePermissions:
    """Permission center backed by a dict, recording what was checked."""

    def __init__(self, granted: set[Capability] | None = None) -> None:
        self.granted = granted or set()
        self.checked: list[Capability] = []

    async def check(self, capability: Capability, scope: Any = None) -> PermissionDecision:
        self.checked.append(capability)
        state = PermissionState.ALWAYS if capability in self.granted else None
        return evaluate(capability, state)


class StubExtractor:
    """Returns a fixed proposal, standing in for the model (TASK 07-08)."""

    def __init__(self, intent: Intent) -> None:
        self.intent = intent

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        return self.intent


class RecordingMemory:
    def __init__(self) -> None:
        self.calls = 0

    async def retrieve(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        self.calls += 1
        return ("a remembered thing",)


class RecordingKnowledge:
    def __init__(self) -> None:
        self.calls = 0

    async def query(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        self.calls += 1
        return ("a current fact",)


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4())


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------
async def test_a_plain_conversation_completes() -> None:
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hello", context())

    assert result.succeeded
    assert result.final_state is BrainState.COMPLETE
    assert result.intent is not None


async def test_the_permission_gate_is_always_visited() -> None:
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hello", context())

    assert "PERMISSION" in " ".join(result.trace.rationale_codes())


async def test_a_completed_run_emits_a_completion_event() -> None:
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hello", context())

    assert [event.type for event in result.events] == [EventType.RESPONSE_COMPLETED]


# ---------------------------------------------------------------------------
# Permission enforcement
# ---------------------------------------------------------------------------
async def test_a_missing_permission_explains_rather_than_fails() -> None:
    """Brain v0.1 §4: use a permitted alternative or explain what is needed."""
    permissions = FakePermissions(granted=set())
    brain = BrainOrchestrator(
        permissions,  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(Intent(request_types=(RequestType.MEMORY_RETRIEVAL,)))
        ),
    )

    result = await brain.handle("what did I want to buy?", context())

    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert result.final_state is BrainState.COMPLETE
    assert result.user_message is not None
    assert "LONG_TERM_MEMORY" in result.user_message
    assert "Permissions" in result.user_message  # says where to grant it
    # The completion event carries the same names, so the client can offer to
    # open the Permission Center.
    assert result.events[-1].payload["missing_permissions"] == ["LONG_TERM_MEMORY"]


async def test_a_missing_permission_in_the_stream_is_named_on_completion() -> None:
    permissions = FakePermissions(granted=set())
    brain = BrainOrchestrator(
        permissions,  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(Intent(request_types=(RequestType.MEMORY_RETRIEVAL,)))
        ),
    )

    events = [event async for event in brain.stream("what did I want to buy?", context())]

    assert events[-1].type is EventType.RESPONSE_COMPLETED
    assert events[-1].payload["missing_permissions"] == ["LONG_TERM_MEMORY"]
    assert "LONG_TERM_MEMORY" in "".join(
        str(e.payload.get("text", "")) for e in events if e.type is EventType.TEXT_DELTA
    )


async def test_a_denied_capability_is_never_gathered() -> None:
    """Fail closed: the memory port must not be touched without permission."""
    memory = RecordingMemory()
    brain = BrainOrchestrator(
        FakePermissions(granted=set()),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(Intent(request_types=(RequestType.MEMORY_RETRIEVAL,))),
            memory=memory,
        ),
    )

    await brain.handle("what did I want to buy?", context())

    assert memory.calls == 0


async def test_a_granted_capability_is_gathered() -> None:
    memory = RecordingMemory()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(Intent(request_types=(RequestType.MEMORY_RETRIEVAL,))),
            memory=memory,
        ),
    )

    result = await brain.handle("what did I want to buy?", context())

    assert memory.calls == 1
    assert result.succeeded
    assert result.information is not None
    assert result.information.memories == ("a remembered thing",)


async def test_a_model_proposal_cannot_bypass_the_permission_check() -> None:
    """An extractor claiming no permissions are needed must not be believed."""
    permissions = FakePermissions(granted=set())
    brain = BrainOrchestrator(
        permissions,  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(
                Intent(
                    request_types=(RequestType.MEMORY_RETRIEVAL,),
                    required_permissions=frozenset(),
                    risk_level=RiskLevel.LOW,
                )
            )
        ),
    )

    result = await brain.handle("read my memories", context())

    assert Capability.LONG_TERM_MEMORY in permissions.checked
    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})


# ---------------------------------------------------------------------------
# Unavailable capabilities
# ---------------------------------------------------------------------------
async def test_vision_is_refused_before_anything_is_gathered() -> None:
    """Nothing is gathered for a capability the user has not granted.

    The refusal is the point; the *shape* of it follows Brain v0.1 §4:

        "If access is missing, Pulse must use a permitted alternative or
        explain the required permission."

    There is no permitted alternative for vision, so Pulse explains — which is a
    completed answer, not a failure. This previously asserted ``FAILURE``, an
    outcome the contract does not prescribe for a missing permission.

    Vision is inert, so ``SCREEN_VISION`` can never actually be granted; the
    permission gate returns before capability selection, matching the documented
    order: "Check Permissions → Select Capabilities".
    """
    memory = RecordingMemory()
    knowledge = RecordingKnowledge()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.SCREEN_VISION}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(Intent(request_types=(RequestType.VISION_ANALYSIS,))),
            memory=memory,
            knowledge=knowledge,
        ),
    )

    result = await brain.handle("look at this", context())

    # The invariant that actually protects the user: no capability ran.
    assert memory.calls == 0
    assert knowledge.calls == 0

    assert Capability.SCREEN_VISION in result.missing_permissions
    assert result.final_state is BrainState.COMPLETE
    assert result.user_message is not None
    assert "SCREEN_VISION" in result.user_message


async def test_a_missing_permission_is_explained_rather_than_failed() -> None:
    """Brain v0.1 §4: explain the required permission.

    Renamed from ``test_an_unavailable_capability_reports_an_error_event``,
    which asserted ``PROVIDER_UNAVAILABLE``. That code belongs to Brain v0.4
    §33 — "vision where available … unsupported capabilities must be reported"
    — which governs what a *model provider's adapter* supports, not whether a
    *user* granted a permission. The two sections address different subjects, so
    the error code was never the right assertion for this path.
    """
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.SCREEN_VISION}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(Intent(request_types=(RequestType.VISION_ANALYSIS,)))
        ),
    )

    result = await brain.handle("look at this", context())

    assert Capability.SCREEN_VISION in result.missing_permissions
    assert result.user_message is not None
    assert "SCREEN_VISION" in result.user_message

    # Explained, not errored: no ERROR event is emitted for a permission gap.
    codes = [event.payload.get("code") for event in result.events]
    assert ErrorCode.PROVIDER_UNAVAILABLE.value not in codes


def test_an_unimplemented_capability_is_still_routed_as_unavailable() -> None:
    """Keeps the CapabilityUnavailable path covered where it is reachable.

    The orchestrator's permission gate returns first for vision, so
    ``_select_capabilities`` is unreachable through that request. The routing
    rule underneath it is what would raise for a capability that is
    unimplemented while its permission is grantable, and it must keep working.
    """
    intent = Intent(request_types=(RequestType.VISION_ANALYSIS,))
    rule = routing.resolve(intent)
    authoritative = intent.with_server_authority(
        required_capabilities=rule.capabilities,
        required_permissions=rule.permissions,
        risk_level=rule.risk,
    )

    assert "vision" in routing.unimplemented(authoritative.required_capabilities)


# ---------------------------------------------------------------------------
# Writes and confidence
# ---------------------------------------------------------------------------
async def test_a_write_stops_for_confirmation() -> None:
    """Brain v0.6 §52: side effects are not performed without confirmation.

    An ACTION has no tool behind it yet, so the run stops and asks. A write
    that does have a tool (``memory.save``) is executed under the tool's own
    confirmation policy -- see ``test_brain_write_execution.py``.
    """
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(
                Intent(
                    request_types=(RequestType.ACTION,),
                    confidence=Confidence.HIGH,
                )
            )
        ),
    )

    result = await brain.handle("turn on the lights", context())

    assert result.final_state is BrainState.CLARIFICATION
    assert result.succeeded is False
    assert EventType.TOOL_STATUS not in [e.type for e in result.events]


async def test_low_confidence_blocks_a_risky_request() -> None:
    """Brain v0.1 §8: low confidence must prevent risky action."""
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.NOTIFICATIONS}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(
                Intent(
                    request_types=(RequestType.AUTOMATION,),
                    confidence=Confidence.LOW,
                )
            )
        ),
    )

    result = await brain.handle("do something every day", context())

    assert result.succeeded is False
    assert result.final_state is BrainState.FAILURE


def _low_confidence_risky_brain() -> BrainOrchestrator:
    """A LOW-confidence AUTOMATION request: server risk is MEDIUM, so it is refused."""
    return BrainOrchestrator(
        FakePermissions(granted={Capability.NOTIFICATIONS}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(
                Intent(
                    request_types=(RequestType.AUTOMATION,),
                    confidence=Confidence.LOW,
                )
            )
        ),
    )


async def test_a_low_confidence_refusal_is_named_not_internal_in_handle() -> None:
    """M8.3: "not sure" and "broken" must not share an error code."""
    result = await _low_confidence_risky_brain().handle("do something every day", context())

    [failure] = [e for e in result.events if e.type is EventType.ERROR]
    assert failure.payload["code"] == ErrorCode.INSUFFICIENT_CONFIDENCE.value
    assert failure.payload["code"] != ErrorCode.INTERNAL_ERROR.value
    assert failure.payload["message"] == "I'm not sure enough about that to go ahead."
    assert result.user_message == "I'm not sure enough about that to go ahead."
    assert result.final_state is BrainState.FAILURE
    codes = result.trace.rationale_codes()
    assert "LOW_CONFIDENCE_BLOCKS_RISKY_ACTION" in codes
    assert "FAILED_INSUFFICIENT_CONFIDENCE" in codes
    assert "FAILED_INTERNAL_ERROR" not in codes
    assert EventType.RESPONSE_COMPLETED not in [e.type for e in result.events]


async def test_a_low_confidence_refusal_is_named_not_internal_in_stream() -> None:
    """The streaming path maps the same refusal to the same code."""
    events = [e async for e in _low_confidence_risky_brain().stream("do it daily", context())]

    [failure] = [e for e in events if e.type is EventType.ERROR]
    assert failure.payload["code"] == ErrorCode.INSUFFICIENT_CONFIDENCE.value
    assert failure.payload["message"] == "I'm not sure enough about that to go ahead."
    assert events[-1] is failure  # the refusal ends the stream
    assert EventType.RESPONSE_COMPLETED not in [e.type for e in events]
    assert EventType.TOOL_STATUS not in [e.type for e in events]  # nothing ran


async def test_low_confidence_does_not_block_a_low_risk_request() -> None:
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hi", context())

    assert result.succeeded


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------
async def test_an_unexpected_error_becomes_a_failure_not_a_traceback() -> None:
    class ExplodingExtractor:
        async def extract(self, text: str, context: ExecutionContext) -> Intent:
            raise RuntimeError("internal detail that must not reach the user")

    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=ExplodingExtractor()),
    )

    result = await brain.handle("hello", context())

    assert result.final_state is BrainState.FAILURE
    assert result.succeeded is False
    assert result.user_message is not None
    assert "internal detail" not in result.user_message


async def test_a_failed_run_never_claims_success() -> None:
    class ExplodingExtractor:
        async def extract(self, text: str, context: ExecutionContext) -> Intent:
            raise RuntimeError("boom")

    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(intent_extractor=ExplodingExtractor()),
    )

    result = await brain.handle("hello", context())

    assert EventType.RESPONSE_COMPLETED not in [e.type for e in result.events]


# ---------------------------------------------------------------------------
# Parallelism and the trace
# ---------------------------------------------------------------------------
async def test_independent_reads_run_together() -> None:
    """Brain v0.2 §20: independent read-only operations may run in parallel."""
    memory, knowledge = RecordingMemory(), RecordingKnowledge()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=StubExtractor(
                Intent(
                    request_types=(
                        RequestType.MEMORY_RETRIEVAL,
                        RequestType.INFORMATION,
                    )
                )
            ),
            memory=memory,
            knowledge=knowledge,
        ),
    )

    result = await brain.handle("what did I say about the weather?", context())

    assert memory.calls == 1
    assert knowledge.calls == 1
    assert result.information is not None
    assert set(result.information.sources) == {"memory", "knowledge"}


async def test_the_trace_records_every_step() -> None:
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hello", context())

    codes = result.trace.rationale_codes()
    assert "SERVER_AUTHORITY_APPLIED" in codes
    assert "CONTEXT_RESOLVED" in codes
    assert "CAPABILITIES_SELECTED" in codes
    assert "ASSEMBLE_RESPONSE" in codes


async def test_the_trace_holds_no_user_content() -> None:
    """Brain v0.1 §12: traceable, but privacy-minimised."""
    secret = "my bank password is hunter2"  # noqa: S105  # fixture text, not a credential
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle(secret, context())

    assert "hunter2" not in str(result.trace.as_dict())


async def test_the_trace_is_serialisable() -> None:
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hello", context())
    payload = result.trace.as_dict()

    assert payload["trace_id"]
    assert isinstance(payload["steps"], list)


def test_gathered_information_reports_incompleteness() -> None:
    assert GatheredInformation().is_complete() is True
    assert GatheredInformation(unavailable=("memory.read",)).is_complete() is False


def test_permission_decision_reasons_are_distinguishable() -> None:
    assert evaluate(Capability.MICROPHONE, None).reason is DecisionReason.NOT_GRANTED
    assert evaluate(Capability.MICROPHONE, PermissionState.PAUSED).reason is DecisionReason.PAUSED


# ---------------------------------------------------------------------------
# Resolved context reaches the gathered result (M1)
# ---------------------------------------------------------------------------
class RecordingContext:
    """Context resolver returning a fixed summary, standing in for TASK 15."""

    def __init__(self, summary: str | None = "the thread so far") -> None:
        self.summary = summary
        self.calls = 0

    async def resolve(self, context: ExecutionContext) -> str | None:
        self.calls += 1
        return self.summary


async def test_the_resolved_context_reaches_gathered_information() -> None:
    """Resolving context and then discarding it is indistinguishable from
    never resolving it. The summary must survive as far as the response."""
    resolver = RecordingContext()
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(context=resolver),
    )

    result = await brain.handle("hello", context())

    assert resolver.calls == 1
    assert result.information is not None
    assert result.information.context_summary == "the thread so far"


async def test_an_unresolved_context_stays_absent() -> None:
    """A resolver with nothing to say must not invent an empty summary."""
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(context=RecordingContext(summary=None)),
    )

    result = await brain.handle("hello", context())

    assert result.information is not None
    assert result.information.context_summary is None


async def test_the_null_context_port_still_yields_no_summary() -> None:
    """The wiring the Brain actually runs with today is unchanged."""
    brain = BrainOrchestrator(FakePermissions())  # type: ignore[arg-type]

    result = await brain.handle("hello", context())

    assert result.information is not None
    assert result.information.context_summary is None


async def test_the_resolved_context_is_not_recorded_on_the_trace() -> None:
    """The summary is user content; the trace must stay free of it."""
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(context=RecordingContext(summary="a private detail")),
    )

    result = await brain.handle("hello", context())

    assert "a private detail" not in str(result.trace.as_dict())
