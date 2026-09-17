"""The orchestration loop.

Brain v0.1 §13: Receive → Understand → Check Context → Check Permissions →
Select Capabilities → Gather Information → Evaluate Confidence → Execute if
needed → Verify → Assemble Response → Return Result.

This is the orchestration **boundary**. Nothing calls the modules around it,
and no module transitions state -- modules return results, and the orchestrator
decides what they mean.

TASK 06 delivers the skeleton: the flow, the guarantees and the seams. It does
not call a model. :class:`BrainOrchestrator` takes ports, and the ones whose
tasks have not landed are null implementations that report their absence rather
than returning a plausible empty answer.

Four properties are enforced here rather than left to convention:

1. **The permission gate cannot be skipped.** ``EXECUTION`` is unreachable
   without passing ``PERMISSION_CHECK`` -- the state machine has no other path,
   and a run asserts it before executing.
2. **Model output is never authorization.** Requirements are recomputed from
   the routing table; an extractor's proposal can only widen them.
3. **Failure is never reported as success.** ``COMPLETE`` is reachable only
   from ``RESPONSE_GENERATION``; a failed run cannot reach it.
4. **Missing capability stops the run early**, before information is gathered,
   so a request cannot get halfway through a plan that was never going to work.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.brain import routing
from app.brain.errors import BrainError, CapabilityUnavailable, PermissionRequired
from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    error,
    response_completed,
    response_started,
    text_delta,
)
from app.brain.intent import (
    Confidence,
    ExecutionContext,
    Intent,
    RequestType,
    RiskLevel,
)
from app.brain.ports import (
    ContextResolver,
    GatheredInformation,
    IntentExtractor,
    KnowledgePort,
    MemoryPort,
    NullContextResolver,
    NullKnowledgePort,
    NullMemoryPort,
    NullResponseGenerator,
    NullToolPort,
    ResponseGenerator,
    ToolPort,
)
from app.brain.states import BrainState, StateMachine
from app.brain.trace import DecisionTrace
from app.permissions.capabilities import Capability, DecisionReason
from app.permissions.service import PermissionCenter


@dataclass(frozen=True, slots=True)
class BrainResult:
    """The outcome of one orchestrated request."""

    final_state: BrainState
    intent: Intent | None
    information: GatheredInformation | None
    events: tuple[BrainEvent, ...]
    trace: DecisionTrace
    missing_permissions: frozenset[Capability] = frozenset()
    user_message: str | None = None

    @property
    def succeeded(self) -> bool:
        """True only for a run that reached ``COMPLETE``.

        Clarification and cancellation are legitimate endings that did not
        deliver an answer. Conflating them with success is how a system starts
        claiming things it did not do.
        """
        return self.final_state is BrainState.COMPLETE


@dataclass(slots=True)
class BrainPorts:
    """The modules the orchestrator calls.

    Defaults are null implementations, so a build that has not reached a task
    still runs and reports the gap by name.
    """

    intent_extractor: IntentExtractor | None = None
    context: ContextResolver = field(default_factory=NullContextResolver)
    memory: MemoryPort = field(default_factory=NullMemoryPort)
    knowledge: KnowledgePort = field(default_factory=NullKnowledgePort)
    tools: ToolPort = field(default_factory=NullToolPort)
    response: ResponseGenerator = field(default_factory=NullResponseGenerator)


class BrainOrchestrator:
    """Runs one request through the decision loop."""

    __slots__ = ("_permissions", "_ports")

    def __init__(self, permissions: PermissionCenter, ports: BrainPorts | None = None) -> None:
        self._permissions = permissions
        self._ports = ports or BrainPorts()

    async def handle(self, text: str, context: ExecutionContext) -> BrainResult:
        """Run the loop. Never raises for an expected failure.

        Expected failures -- missing permission, unavailable capability, low
        confidence -- become a terminal state and a user-safe message, because
        the caller needs to answer the user either way. Unexpected exceptions
        are caught into ``FAILURE`` for the same reason: an orchestration bug
        must not surface as a raw traceback to a person waiting for a reply.
        """
        machine = StateMachine()
        trace = DecisionTrace(context.trace_id)
        events: list[BrainEvent] = []
        intent: Intent | None = None
        information: GatheredInformation | None = None

        try:
            intent = await self._understand(text, context, machine, trace)

            context_summary = await self._resolve_context(context, machine, trace)

            missing = await self._check_permissions(intent, machine, trace)
            if missing:
                # Not a failure: Pulse explains what it needs (Brain v0.1 §4).
                machine.transition(BrainState.RESPONSE_GENERATION)
                trace.record(machine.state, "PERMISSION_EXPLANATION")
                machine.transition(BrainState.COMPLETE)
                events.append(response_completed(context.trace_id, state=machine.state.value))
                return BrainResult(
                    final_state=machine.state,
                    intent=intent,
                    information=None,
                    events=tuple(events),
                    trace=trace,
                    missing_permissions=missing,
                    user_message=_permission_message(missing),
                )

            self._select_capabilities(intent, machine, trace)

            information = await self._gather(
                intent, context, machine, trace, context_summary
            )

            self._evaluate_confidence(intent, machine, trace)

            if intent.is_write():
                # Side effects need a confirmation step and a verified result
                # (Brain v0.6 §52-53). Neither exists until TASK 18, so the run
                # stops here rather than pretending to act.
                machine.transition(BrainState.ACTION_CONFIRMATION)
                trace.record(machine.state, "CONFIRMATION_REQUIRED")
                machine.transition(BrainState.CLARIFICATION)
                trace.record(machine.state, "AWAITING_USER_CONFIRMATION")
                return BrainResult(
                    final_state=machine.state,
                    intent=intent,
                    information=information,
                    events=tuple(events),
                    trace=trace,
                    user_message="This would change something, so I need you to confirm it first.",
                )

            machine.transition(BrainState.RESPONSE_GENERATION)
            trace.record(machine.state, "ASSEMBLE_RESPONSE")
            machine.transition(BrainState.COMPLETE)
            events.append(response_completed(context.trace_id, state=machine.state.value))

            return BrainResult(
                final_state=machine.state,
                intent=intent,
                information=information,
                events=tuple(events),
                trace=trace,
            )

        except BrainError as exc:
            return self._fail(
                machine, trace, events, context, intent, information, exc.code, exc.user_message
            )
        except asyncio.TimeoutError:
            machine.transition(BrainState.TIMEOUT)
            trace.record(machine.state, "TIMEOUT")
            events.append(
                error(context.trace_id, ErrorCode.TIMEOUT, "That took too long. Try again?")
            )
            return BrainResult(
                final_state=machine.state,
                intent=intent,
                information=information,
                events=tuple(events),
                trace=trace,
                user_message="That took too long. Try again?",
            )
        except Exception:
            # An orchestration bug must not reach a waiting user as a
            # traceback. The detail belongs in the log, not the reply.
            return self._fail(
                machine,
                trace,
                events,
                context,
                intent,
                information,
                ErrorCode.INTERNAL_ERROR,
                "Something went wrong on my side.",
            )


    async def stream(
        self, text: str, context: ExecutionContext
    ) -> AsyncIterator[BrainEvent]:
        """Run the loop and stream the reply.

        Same decisions as :meth:`handle`, but the response is produced by the
        injected generator instead of being assembled silently. The Brain still
        owns every decision; the generator only turns an approved intent into
        words.

        Guarantees carried over unchanged:

        * a missing permission yields an explanation, not an error stream;
        * an unavailable capability stops before anything is gathered;
        * a failure yields ``error`` and never ``response_completed``.
        """
        machine = StateMachine()
        trace = DecisionTrace(context.trace_id)

        try:
            intent = await self._understand(text, context, machine, trace)
            context_summary = await self._resolve_context(context, machine, trace)

            missing = await self._check_permissions(intent, machine, trace)
            if missing:
                machine.transition(BrainState.RESPONSE_GENERATION)
                trace.record(machine.state, "PERMISSION_EXPLANATION")
                yield response_started(
                    context.trace_id, response_mode=intent.response_mode.value
                )
                yield text_delta(context.trace_id, _permission_message(missing))
                machine.transition(BrainState.COMPLETE)
                yield response_completed(context.trace_id, state=machine.state.value)
                return

            self._select_capabilities(intent, machine, trace)
            information = await self._gather(
                intent, context, machine, trace, context_summary
            )
            self._evaluate_confidence(intent, machine, trace)

            if intent.is_write():
                machine.transition(BrainState.ACTION_CONFIRMATION)
                trace.record(machine.state, "CONFIRMATION_REQUIRED")
                machine.transition(BrainState.CLARIFICATION)
                trace.record(machine.state, "AWAITING_USER_CONFIRMATION")
                yield error(
                    context.trace_id,
                    ErrorCode.VALIDATION_ERROR,
                    "This would change something, so I need you to confirm it first.",
                )
                return

            machine.transition(BrainState.RESPONSE_GENERATION)
            trace.record(machine.state, "STREAM_RESPONSE")

            completed = False
            async for event in self._ports.response.generate(
                intent, context, information
            ):
                if event.type is EventType.RESPONSE_COMPLETED:
                    completed = True
                    machine.transition(BrainState.COMPLETE)
                yield event

            if not completed:
                # The generator ended without completing. Reporting COMPLETE
                # here would be exactly the false success the state machine
                # exists to prevent.
                machine.transition(BrainState.FAILURE)
                trace.record(machine.state, "STREAM_ENDED_WITHOUT_COMPLETION")
                yield error(
                    context.trace_id,
                    ErrorCode.INTERNAL_ERROR,
                    "My answer was cut short.",
                )

        except BrainError as exc:
            if not machine.is_terminal:
                machine.transition(BrainState.FAILURE)
            trace.record(machine.state, f"FAILED_{exc.code.value}")
            yield error(context.trace_id, exc.code, exc.user_message)
        except asyncio.CancelledError:
            # The user interrupted. Not a failure -- Brain v0.6 §54.
            if not machine.is_terminal:
                machine.transition(BrainState.CANCELLED)
            trace.record(machine.state, "CANCELLED_BY_USER")
            raise
        except Exception:
            if not machine.is_terminal:
                machine.transition(BrainState.FAILURE)
            trace.record(machine.state, "FAILED_INTERNAL_ERROR")
            yield error(
                context.trace_id,
                ErrorCode.INTERNAL_ERROR,
                "Something went wrong on my side.",
            )

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------
    async def _understand(
        self,
        text: str,
        context: ExecutionContext,
        machine: StateMachine,
        trace: DecisionTrace,
    ) -> Intent:
        machine.transition(BrainState.UNDERSTANDING)

        if self._ports.intent_extractor is None:
            # No model yet (TASK 07-08). A minimal, deterministic intent keeps
            # the loop exercisable end to end without inventing understanding.
            proposed = Intent(
                goal=text.strip()[:200],
                request_types=(RequestType.CONVERSATION,),
                confidence=Confidence.LOW,
            )
            trace.record(machine.state, "NO_EXTRACTOR_DEFAULT_INTENT")
        else:
            proposed = await self._ports.intent_extractor.extract(text, context)
            trace.record(machine.state, "INTENT_EXTRACTED", confidence=proposed.confidence)

        # Server authority. Whatever the extractor proposed, requirements come
        # from the routing table and can only be widened.
        rule = routing.resolve(proposed)
        intent = proposed.with_server_authority(
            required_capabilities=rule.capabilities,
            required_permissions=rule.permissions,
            risk_level=rule.risk,
        )
        trace.record(
            machine.state,
            "SERVER_AUTHORITY_APPLIED",
            capabilities=",".join(sorted(intent.required_capabilities)),
            risk=intent.risk_level.value,
        )
        return intent

    async def _resolve_context(
        self, context: ExecutionContext, machine: StateMachine, trace: DecisionTrace
    ) -> str | None:
        """Resolve the active conversation context and return it.

        The resolved summary is returned rather than discarded: it is carried
        into :meth:`_gather` and reaches the response generator through
        ``GatheredInformation.context_summary``. Context that is resolved and
        then dropped is indistinguishable from context that was never
        resolved at all.

        The summary is deliberately not recorded on the trace. It is user
        content, and the trace must stay free of it.
        """
        machine.transition(BrainState.CONTEXT_RESOLUTION)
        summary = await self._ports.context.resolve(context)
        trace.record(machine.state, "CONTEXT_RESOLVED")
        return summary

    async def _check_permissions(
        self, intent: Intent, machine: StateMachine, trace: DecisionTrace
    ) -> frozenset[Capability]:
        """Check every required permission. Returns the ones not granted."""
        machine.transition(BrainState.PERMISSION_CHECK)

        missing: set[Capability] = set()
        for capability in sorted(intent.required_permissions):
            decision = await self._permissions.check(capability)
            if not decision.allowed:
                missing.add(capability)
                trace.record(
                    machine.state,
                    "PERMISSION_DENIED",
                    capability=capability.value,
                    reason=decision.reason.value,
                )
            elif decision.reason is DecisionReason.GRANTED:
                trace.record(
                    machine.state, "PERMISSION_GRANTED", capability=capability.value
                )
        if not intent.required_permissions:
            trace.record(machine.state, "NO_PERMISSIONS_REQUIRED")
        return frozenset(missing)

    def _select_capabilities(
        self, intent: Intent, machine: StateMachine, trace: DecisionTrace
    ) -> None:
        machine.transition(BrainState.CAPABILITY_SELECTION)

        gaps = routing.unimplemented(intent.required_capabilities)
        if gaps:
            # Stop before gathering anything. Brain v0.4 §33: report the gap,
            # never silently degrade into a different, wrong behaviour.
            trace.record(
                machine.state, "CAPABILITY_UNAVAILABLE", capabilities=",".join(sorted(gaps))
            )
            raise CapabilityUnavailable(
                "That needs something I can't do in this version."
            )
        trace.record(
            machine.state,
            "CAPABILITIES_SELECTED",
            capabilities=",".join(sorted(intent.required_capabilities)),
        )

    async def _gather(
        self,
        intent: Intent,
        context: ExecutionContext,
        machine: StateMachine,
        trace: DecisionTrace,
        context_summary: str | None = None,
    ) -> GatheredInformation:
        """Run the required reads.

        Independent read-only operations run in parallel (Brain v0.2 §20).
        Writes are not gathered here at all -- they are executed, sequentially,
        after confirmation.

        ``context_summary`` is whatever :meth:`_resolve_context` produced. It
        is carried here rather than fetched again so the context resolution
        step and the gathered result cannot disagree.
        """
        machine.transition(BrainState.INFORMATION_GATHERING)

        needed = intent.required_capabilities
        tasks: dict[str, asyncio.Future[tuple[str, ...]]] = {}

        async def _memories() -> tuple[str, ...]:
            return await self._ports.memory.retrieve(intent, context)

        async def _knowledge() -> tuple[str, ...]:
            return await self._ports.knowledge.query(intent, context)

        if routing.BrainCapability.MEMORY_READ in needed:
            tasks["memory"] = asyncio.ensure_future(_memories())
        if routing.BrainCapability.KNOWLEDGE in needed:
            tasks["knowledge"] = asyncio.ensure_future(_knowledge())

        results = dict(
            zip(tasks.keys(), await asyncio.gather(*tasks.values()), strict=True)
        )

        unavailable = tuple(
            sorted(
                name
                for name, port in (
                    (routing.BrainCapability.MEMORY_READ, self._ports.memory),
                    (routing.BrainCapability.KNOWLEDGE, self._ports.knowledge),
                    (routing.BrainCapability.CONTEXT, self._ports.context),
                )
                if name in needed and type(port).__name__.startswith("Null")
            )
        )

        trace.record(
            machine.state,
            "INFORMATION_GATHERED",
            gathered=",".join(sorted(tasks)),
            unavailable=",".join(unavailable),
        )
        return GatheredInformation(
            context_summary=context_summary,
            memories=results.get("memory", ()),
            knowledge=results.get("knowledge", ()),
            sources=tuple(sorted(tasks)),
            unavailable=unavailable,
        )

    def _evaluate_confidence(
        self, intent: Intent, machine: StateMachine, trace: DecisionTrace
    ) -> None:
        """Brain v0.1 §8/§9.

        Low confidence must not carry a risky action. The thresholds are bands
        rather than numbers on purpose: Brain v0.5 §42 asks for calibration
        from evaluation data, which arrives with TASK 13/14.
        """
        machine.transition(BrainState.CONFIDENCE_EVALUATION)
        trace.record(machine.state, "CONFIDENCE_EVALUATED", confidence=intent.confidence)

        if intent.confidence is Confidence.LOW and intent.risk_level is not RiskLevel.LOW:
            trace.record(machine.state, "LOW_CONFIDENCE_BLOCKS_RISKY_ACTION")
            raise BrainError("I'm not sure enough about that to go ahead.")

    # ------------------------------------------------------------------
    def _fail(
        self,
        machine: StateMachine,
        trace: DecisionTrace,
        events: list[BrainEvent],
        context: ExecutionContext,
        intent: Intent | None,
        information: GatheredInformation | None,
        code: ErrorCode,
        message: str,
    ) -> BrainResult:
        if not machine.is_terminal:
            machine.transition(BrainState.FAILURE)
        trace.record(machine.state, f"FAILED_{code.value}")
        events.append(error(context.trace_id, code, message))
        return BrainResult(
            final_state=machine.state,
            intent=intent,
            information=information,
            events=tuple(events),
            trace=trace,
            user_message=message,
        )


def _permission_message(missing: frozenset[Capability]) -> str:
    names = ", ".join(sorted(capability.value for capability in missing))
    return f"I need permission for {names} before I can do that."


__all__ = ["BrainOrchestrator", "BrainPorts", "BrainResult", "PermissionRequired"]
