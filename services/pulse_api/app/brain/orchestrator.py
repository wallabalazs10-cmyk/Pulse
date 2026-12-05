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
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import uuid4

from app.brain import routing
from app.brain.errors import (
    BrainError,
    CapabilityUnavailable,
    ConfirmationRequired,
    InsufficientConfidence,
    PermissionRequired,
    ToolFailed,
)
from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    device_action,
    error,
    response_completed,
    response_started,
    text_delta,
    tool_status,
)
from app.brain.intent import (
    CALL_ACTION,
    CAR_ACTIONS,
    CAR_AC_POWER_ACTION,
    CAR_CLIMATE_ADJUST_ACTION,
    CAR_CLIMATE_SET_ACTION,
    CAR_DEFROST_ACTION,
    CAR_FAN_ADJUST_ACTION,
    CAR_SEAT_HEAT_ACTION,
    CAR_VOLUME_ADJUST_ACTION,
    CAR_WINDOW_ACTION,
    CREATE_EVENT_ACTION,
    CREATE_REMINDER_ACTION,
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_CONTACT_KIND,
    DEVICE_DATE_KIND,
    DEVICE_DELTA_KIND,
    DEVICE_DURATION_KIND,
    DEVICE_FROM_DATE_KIND,
    DEVICE_HOUR_KIND,
    DEVICE_MINUTE_KIND,
    DEVICE_NUMBER_KIND,
    DEVICE_PARTNER_LANGUAGE_KIND,
    DEVICE_PLACE_KIND,
    DEVICE_SECONDS_KIND,
    DEVICE_SEAT_KIND,
    DEVICE_SELF_LANGUAGE_KIND,
    DEVICE_STATE_KIND,
    DEVICE_TARGET_KIND,
    DEVICE_TEMPERATURE_KIND,
    DEVICE_TEXT_KIND,
    DEVICE_TITLE_KIND,
    DEVICE_TO_DATE_KIND,
    DEVICE_WINDOW_KIND,
    OPEN_APP_ACTION,
    READ_CALENDAR_ACTION,
    SEND_MESSAGE_ACTION,
    SET_ALARM_ACTION,
    SET_TIMER_ACTION,
    START_INTERPRETER_ACTION,
    Confidence,
    ExecutionContext,
    Intent,
    RequestType,
    RiskLevel,
)
from app.brain.ports import (
    ContextResolver,
    ConversationPort,
    GatheredInformation,
    IntentExtractor,
    KnowledgePort,
    MemoryPort,
    NullContextResolver,
    NullConversationPort,
    NullKnowledgePort,
    NullMemoryPort,
    NullResponseGenerator,
    NullToolPort,
    ResponseGenerator,
    ToolPort,
)
from app.brain.states import BrainState, StateMachine
from app.brain.trace import DecisionTrace
from app.language.messages import message
from app.permissions.capabilities import Capability, DecisionReason
from app.permissions.service import PermissionCenter
from app.voice.languages import is_supported, normalise

#: The one tool behind each write capability. A write capability with no entry
#: here has no tool yet (``tools`` -- ACTION and AUTOMATION), and a request that
#: needs it stops and asks rather than pretending to act.
WRITE_TOOLS: Final[dict[str, str]] = {routing.BrainCapability.MEMORY_WRITE: "memory.save"}

#: Every capability that implies a side effect, mapped or not. A device
#: action (M12.2) is one too: it runs on the phone, never through a server
#: tool, so a request mixing it with another write stops rather than half-runs.
_WRITE_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {
        routing.BrainCapability.MEMORY_WRITE,
        routing.BrainCapability.TOOLS,
        routing.BrainCapability.DEVICE_ACTION,
    }
)

#: What an executed but unverified write reports (English; see
#: :mod:`app.language.messages` for the localised form the Brain actually sends).
UNVERIFIED_MESSAGE: Final = message("unverified", None)

#: What a write with no tool behind it tells the user (English form, as above).
CONFIRMATION_MESSAGE: Final = message("confirmation", None)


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
    conversation: ConversationPort = field(default_factory=NullConversationPort)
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
                events.append(
                    response_completed(
                        context.trace_id,
                        state=machine.state.value,
                        missing_permissions=[capability.value for capability in missing],
                    )
                )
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

            information = await self._gather(intent, context, machine, trace, context_summary)

            self._evaluate_confidence(intent, machine, trace)

            request = _device_request(intent, context)
            if request is not None:
                async for event in self._request_device_action(
                    request, intent, context, machine, trace
                ):
                    events.append(event)
                return BrainResult(
                    final_state=machine.state,
                    intent=intent,
                    information=information,
                    events=tuple(events),
                    trace=trace,
                    user_message=_text_of(events),
                )

            if intent.is_write():
                tool_id = _write_tool_for(intent)
                if tool_id is None:
                    # A write with no tool behind it (ACTION without an app,
                    # AUTOMATION). The run stops and asks rather than
                    # pretending to act.
                    self._stop_for_confirmation(machine, trace)
                    return BrainResult(
                        final_state=machine.state,
                        intent=intent,
                        information=information,
                        events=tuple(events),
                        trace=trace,
                        user_message=message("confirmation", context.language),
                    )

                async for event in self._execute_write(tool_id, intent, context, machine, trace):
                    events.append(event)
                return BrainResult(
                    final_state=machine.state,
                    intent=intent,
                    information=information,
                    events=tuple(events),
                    trace=trace,
                    user_message=_text_of(events),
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
        except TimeoutError:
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
                message("internal_error", context.language),
            )

    async def stream(self, text: str, context: ExecutionContext) -> AsyncIterator[BrainEvent]:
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
                yield response_started(context.trace_id, response_mode=intent.response_mode.value)
                yield text_delta(context.trace_id, _permission_message(missing))
                machine.transition(BrainState.COMPLETE)
                yield response_completed(
                    context.trace_id,
                    state=machine.state.value,
                    missing_permissions=[capability.value for capability in missing],
                )
                return

            self._select_capabilities(intent, machine, trace)
            information = await self._gather(intent, context, machine, trace, context_summary)
            self._evaluate_confidence(intent, machine, trace)

            request = _device_request(intent, context)
            if request is not None:
                async for event in self._request_device_action(
                    request, intent, context, machine, trace
                ):
                    yield event
                return

            if intent.is_write():
                tool_id = _write_tool_for(intent)
                if tool_id is None:
                    self._stop_for_confirmation(machine, trace)
                    yield error(
                        context.trace_id,
                        ErrorCode.VALIDATION_ERROR,
                        message("confirmation", context.language),
                    )
                    return

                async for event in self._execute_write(tool_id, intent, context, machine, trace):
                    yield event
                return

            machine.transition(BrainState.RESPONSE_GENERATION)
            trace.record(machine.state, "STREAM_RESPONSE")

            completed = False
            async for event in self._ports.response.generate(intent, context, information):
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
                message("internal_error", context.language),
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
                trace.record(machine.state, "PERMISSION_GRANTED", capability=capability.value)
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
            raise CapabilityUnavailable("That needs something I can't do in this version.")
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

        async def _conversation() -> tuple[str, ...]:
            return await self._ports.conversation.summarise(intent, context)

        if routing.BrainCapability.MEMORY_READ in needed:
            tasks["memory"] = asyncio.ensure_future(_memories())
        if routing.BrainCapability.KNOWLEDGE in needed:
            tasks["knowledge"] = asyncio.ensure_future(_knowledge())
        if routing.BrainCapability.CONVERSATION_READ in needed:
            tasks["conversation"] = asyncio.ensure_future(_conversation())

        results = dict(zip(tasks.keys(), await asyncio.gather(*tasks.values()), strict=True))

        unavailable = tuple(
            sorted(
                name
                for name, port in (
                    (routing.BrainCapability.MEMORY_READ, self._ports.memory),
                    (routing.BrainCapability.KNOWLEDGE, self._ports.knowledge),
                    (routing.BrainCapability.CONVERSATION_READ, self._ports.conversation),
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
            conversation=results.get("conversation", ()),
            sources=tuple(sorted(tasks)),
            unavailable=unavailable,
        )

    def _stop_for_confirmation(self, machine: StateMachine, trace: DecisionTrace) -> None:
        """End the run asking for confirmation (Brain v0.6 §52).

        Used for a write that has no tool to run yet. The state machine ends in
        ``CLARIFICATION``, a terminal state that did not deliver an answer, so
        no caller can mistake it for success.
        """
        machine.transition(BrainState.ACTION_CONFIRMATION)
        trace.record(machine.state, "CONFIRMATION_REQUIRED")
        machine.transition(BrainState.CLARIFICATION)
        trace.record(machine.state, "AWAITING_USER_CONFIRMATION")

    async def _request_device_action(
        self,
        request: DeviceRequest,
        intent: Intent,
        context: ExecutionContext,
        machine: StateMachine,
        trace: DecisionTrace,
    ) -> AsyncIterator[BrainEvent]:
        """Ask the phone to perform ``request`` (M12.2 / M12.3) and say so.

        Shared by :meth:`handle` and :meth:`stream`. Nothing runs on the
        server: the ``device_action`` event is the request, the client
        performs it and reports locally. The states are walked honestly --
        confirmation is the explicit request itself for an app launch and
        is left to the device for a call or a message, execution is the
        emitted event, and verification is recorded as not the server's to
        claim. The reply is deterministic: "opening" for an app, a question
        for anything that reaches another person.
        """
        if request.action == READ_CALENDAR_ACTION:
            async for event in self._request_calendar_read(
                request, intent, context, machine, trace
            ):
                yield event
            return

        machine.transition(BrainState.ACTION_CONFIRMATION)
        trace.record(
            machine.state,
            "DEVICE_ACTION_CONFIRMATION_ON_DEVICE"
            if request.requires_confirmation
            else "DEVICE_ACTION_EXPLICIT_REQUEST",
            action=request.action,
        )

        machine.transition(BrainState.EXECUTION)
        trace.record(machine.state, "DEVICE_ACTION_REQUESTED", action=request.action)
        yield device_action(
            context.trace_id,
            action=request.action,
            requires_confirmation=request.requires_confirmation,
            **request.arguments,
        )

        machine.transition(BrainState.VERIFICATION)
        trace.record(machine.state, "DEVICE_ACTION_VERIFIED_ON_DEVICE", action=request.action)

        machine.transition(BrainState.RESPONSE_GENERATION)
        trace.record(machine.state, "ASSEMBLE_DEVICE_ACTION_RESPONSE")
        yield response_started(context.trace_id, response_mode=intent.response_mode.value)
        yield text_delta(context.trace_id, request.reply(context.language))
        machine.transition(BrainState.COMPLETE)
        yield response_completed(context.trace_id, state=machine.state.value)

    async def _request_calendar_read(
        self,
        request: DeviceRequest,
        intent: Intent,
        context: ExecutionContext,
        machine: StateMachine,
        trace: DecisionTrace,
    ) -> AsyncIterator[BrainEvent]:
        """Ask the phone to read the calendar for one window, or say why not.

        The calendar permission decides *how*, never whether the person is in
        control: allowed for good, the phone reads straight away; never set,
        the phone puts the question to the person first and reads nothing
        until they say yes (the default, and fail-closed); denied or paused,
        nothing is asked of the phone at all and the person is told how to
        turn it on. Nothing from the calendar exists yet at this point -- the
        entries come back in a second request, and are answered from there.
        """
        decision = await self._permissions.check(Capability.CALENDAR)
        if not decision.allowed and decision.reason is not DecisionReason.NOT_GRANTED:
            trace.record(
                machine.state,
                "PERMISSION_DENIED",
                capability=Capability.CALENDAR.value,
                reason=decision.reason.value,
            )
            machine.transition(BrainState.RESPONSE_GENERATION)
            trace.record(machine.state, "PERMISSION_EXPLANATION")
            yield response_started(context.trace_id, response_mode=intent.response_mode.value)
            yield text_delta(
                context.trace_id, _permission_message(frozenset({Capability.CALENDAR}))
            )
            machine.transition(BrainState.COMPLETE)
            yield response_completed(
                context.trace_id,
                state=machine.state.value,
                missing_permissions=[Capability.CALENDAR.value],
            )
            return

        ask = not decision.allowed
        asked = replace(
            request,
            arguments={**request.arguments, "query_id": uuid4().hex},
            requires_confirmation=ask,
        )
        machine.transition(BrainState.ACTION_CONFIRMATION)
        trace.record(
            machine.state,
            "CALENDAR_READ_ASKED_ON_DEVICE" if ask else "CALENDAR_READ_ALLOWED",
            capability=Capability.CALENDAR.value,
        )
        machine.transition(BrainState.EXECUTION)
        trace.record(machine.state, "DEVICE_ACTION_REQUESTED", action=asked.action)
        yield device_action(
            context.trace_id,
            action=asked.action,
            requires_confirmation=asked.requires_confirmation,
            **asked.arguments,
        )
        machine.transition(BrainState.VERIFICATION)
        trace.record(machine.state, "DEVICE_ACTION_VERIFIED_ON_DEVICE", action=asked.action)
        machine.transition(BrainState.RESPONSE_GENERATION)
        trace.record(machine.state, "ASSEMBLE_DEVICE_ACTION_RESPONSE")
        yield response_started(context.trace_id, response_mode=intent.response_mode.value)
        yield text_delta(context.trace_id, asked.reply(context.language))
        machine.transition(BrainState.COMPLETE)
        yield response_completed(context.trace_id, state=machine.state.value)

    async def _execute_write(
        self,
        tool_id: str,
        intent: Intent,
        context: ExecutionContext,
        machine: StateMachine,
        trace: DecisionTrace,
    ) -> AsyncIterator[BrainEvent]:
        """Run the one write the intent calls for, verify it, and answer.

        Shared by :meth:`handle` and :meth:`stream` so the two cannot drift:
        the same tool call, the same verification, the same error mapping and
        the same reply. Yields the write's events; a failure raises, so the
        caller's existing error handling reports it -- a failed write never
        reaches ``COMPLETE`` and never yields ``response_completed``.

        **Confirmation is decided by the tool definition, in the gateway.** The
        Brain cannot see definitions, and a second copy of the policy here
        would be a second place for it to drift. A tool whose definition
        requires confirmation is refused at the gateway's ``confirmation`` step
        before anything runs; that refusal comes back as
        :class:`ConfirmationRequired`, not as a tool failure. ``memory.save``
        declares no confirmation, so an explicit request to remember something
        proceeds to execution.

        **Verification is the port's contract** (Brain v0.6 §53). The gateway
        verifies inside ``execute`` and the port's ``verify`` reports what it
        established; a fake port may answer differently, and ``False`` is a
        failure either way. Unknown is not success.

        The reply is deterministic -- ``Saved: <title>`` from the arguments
        that were actually executed -- so no second model call is made and
        nothing is claimed that the tool did not do.
        """
        arguments = _tool_arguments(tool_id, intent)

        machine.transition(BrainState.ACTION_CONFIRMATION)
        trace.record(machine.state, "CONFIRMATION_PER_TOOL_DEFINITION", tool_id=tool_id)

        machine.transition(BrainState.EXECUTION)
        trace.record(machine.state, "TOOL_EXECUTING", tool_id=tool_id)
        yield tool_status(context.trace_id, tool_id=tool_id, status="started")
        try:
            data = await self._ports.tools.execute(tool_id, arguments, context)
        except ToolFailed as exc:
            trace.record(
                machine.state, "TOOL_REFUSED", tool_id=tool_id, step=exc.failed_step or "unknown"
            )
            yield tool_status(context.trace_id, tool_id=tool_id, status="failed")
            if exc.failed_step == "confirmation":
                raise ConfirmationRequired(exc.user_message) from exc
            raise
        except Exception:
            # An unexpected error is reported by the caller as INTERNAL_ERROR,
            # exactly as anywhere else in the loop. The tool did not complete.
            trace.record(machine.state, "TOOL_ERROR", tool_id=tool_id)
            yield tool_status(context.trace_id, tool_id=tool_id, status="failed")
            raise

        machine.transition(BrainState.VERIFICATION)
        try:
            verified = bool(await self._ports.tools.verify(tool_id, data, context))
        except Exception:
            trace.record(machine.state, "TOOL_VERIFICATION_ERROR", tool_id=tool_id)
            yield tool_status(context.trace_id, tool_id=tool_id, status="failed")
            raise
        if not verified:
            trace.record(machine.state, "TOOL_UNVERIFIED", tool_id=tool_id)
            yield tool_status(context.trace_id, tool_id=tool_id, status="failed")
            raise ToolFailed(
                message("unverified", context.language),
                tool_id=tool_id,
                failed_step="verification",
            )
        trace.record(machine.state, "TOOL_VERIFIED", tool_id=tool_id)
        yield tool_status(context.trace_id, tool_id=tool_id, status="completed")

        machine.transition(BrainState.RESPONSE_GENERATION)
        trace.record(machine.state, "ASSEMBLE_ACTION_RESPONSE", tool_id=tool_id)
        yield response_started(context.trace_id, response_mode=intent.response_mode.value)
        yield text_delta(context.trace_id, _saved_message(arguments, data, context.language))
        machine.transition(BrainState.COMPLETE)
        yield response_completed(context.trace_id, state=machine.state.value)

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
            # A named refusal, not the catch-all: the person, the trace and the
            # metrics must all be able to tell "not sure" from "broken" (M8.3).
            raise InsufficientConfidence("I'm not sure enough about that to go ahead.")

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


def _write_tool_for(intent: Intent) -> str | None:
    """The tool to run for a write intent, or ``None`` when one is missing.

    ``None`` whenever any required write capability has no tool: a mixed
    request that needs both a memory write and an unimplemented action must
    not half-run.
    """
    needed = intent.required_capabilities & _WRITE_CAPABILITIES
    if not needed or not needed <= frozenset(WRITE_TOOLS):
        return None
    tools = {WRITE_TOOLS[capability] for capability in needed}
    return tools.pop() if len(tools) == 1 else None


@dataclass(frozen=True, slots=True)
class DeviceRequest:
    """What the phone is asked to do, and how the Brain words it."""

    action: str
    arguments: dict[str, str]
    requires_confirmation: bool

    def reply(self, language: str | None) -> str:
        if self.action in CAR_ACTIONS:
            return message("car_command_done", language)
        if self.action == OPEN_APP_ACTION:
            return message("opening_app", language, app=self.arguments["app"])
        if self.action == START_INTERPRETER_ACTION:
            return message("starting_interpreter", language)
        if self.action == CREATE_EVENT_ACTION:
            return message(
                "creating_event",
                language,
                title=self.arguments["title"],
                when=_spoken_moment(self.arguments["start"], language),
            )
        if self.action == CREATE_REMINDER_ACTION:
            return message(
                "asking_reminder_place",
                language,
                title=self.arguments["title"],
                when=_spoken_moment(self.arguments["start"], language),
            )
        if self.action == READ_CALENDAR_ACTION:
            return message(
                "asking_calendar_read" if self.requires_confirmation else "reading_calendar",
                language,
                when=_spoken_window(
                    self.arguments["from_date"], self.arguments["to_date"], language
                ),
            )
        if self.action == SET_TIMER_ACTION:
            return message(
                "setting_timer",
                language,
                duration=_spoken_duration(int(self.arguments["seconds"]), language),
            )
        if self.action == SET_ALARM_ACTION:
            clock = f"{int(self.arguments['hour']):02d}:{int(self.arguments['minute']):02d}"
            return message("setting_alarm", language, time=clock)
        target = self.arguments.get("contact") or self.arguments.get("number", "")
        if self.action == SEND_MESSAGE_ACTION:
            return message(
                "confirm_message", language, target=target, text=self.arguments.get("text", "")
            )
        return message("confirm_call", language, target=target)


def _device_request(
    intent: Intent, context: ExecutionContext | None = None
) -> DeviceRequest | None:
    """The device action an intent asks for, when it routed to the device.

    ``None`` when the device action is not the *only* write the request
    needs: acting while a memory write waits would be exactly the half-run
    :func:`_write_tool_for` exists to prevent, so such a request takes the
    write path and stops there. ``None`` also when the entities do not add up
    to one actionable request (the extractor already drops those). ``context``
    supplies the person's own clock for an event; a caller with none (the
    offline evaluation) simply gets no event.
    """
    writes = intent.required_capabilities & _WRITE_CAPABILITIES
    if writes != {routing.BrainCapability.DEVICE_ACTION}:
        return None
    values = {e.kind: e.value.strip() for e in intent.entities if e.kind.startswith("device.")}
    app = values.get(DEVICE_APP_KIND)
    if app:
        return DeviceRequest(OPEN_APP_ACTION, {"app": app}, requires_confirmation=False)
    action = values.get(DEVICE_ACTION_KIND)
    if action in (SET_TIMER_ACTION, SET_ALARM_ACTION):
        return _clock_request(action, values)
    if action == CREATE_EVENT_ACTION:
        return _event_request(values, context.local_time if context is not None else None)
    if action == CREATE_REMINDER_ACTION:
        return _reminder_request(values, context.local_time if context is not None else None)
    if action == READ_CALENDAR_ACTION:
        return _calendar_request(values, context.local_time if context is not None else None)
    if action == START_INTERPRETER_ACTION:
        return _interpreter_request(values)
    if action in CAR_ACTIONS:
        return _car_request(action, values)
    if action not in (CALL_ACTION, SEND_MESSAGE_ACTION):
        return None
    arguments = {
        key: values[kind]
        for key, kind in (
            ("contact", DEVICE_CONTACT_KIND),
            ("number", DEVICE_NUMBER_KIND),
            ("text", DEVICE_TEXT_KIND),
        )
        if values.get(kind)
    }
    if "contact" not in arguments and "number" not in arguments:
        return None
    if action == SEND_MESSAGE_ACTION and "text" not in arguments:
        return None
    return DeviceRequest(action, arguments, requires_confirmation=True)


def _interpreter_request(values: dict[str, str]) -> DeviceRequest:
    """Opening the interpreter, with the languages the person named.

    A language is passed on only when Pulse can interpret it, and only one that
    differs from the other: the phone is handed exactly what this builds.
    Needs no confirmation -- it opens Pulse's own screen, which asks for the
    microphone itself and reaches no one.
    """
    own = normalise(values.get(DEVICE_SELF_LANGUAGE_KIND))
    other = normalise(values.get(DEVICE_PARTNER_LANGUAGE_KIND))
    arguments: dict[str, str] = {}
    if own is not None and is_supported(own):
        arguments["self_language"] = own
    if other is not None and is_supported(other) and other != own:
        arguments["partner_language"] = other
    return DeviceRequest(START_INTERPRETER_ACTION, arguments, requires_confirmation=False)


#: How far ahead an event may be put. A year covers "next March" and keeps a
#: misheard date from landing years away.
MAX_EVENT_DAYS_AHEAD: Final = 366

#: How far in the past a moment may be and still count as "now". "Today at
#: three", said at three, is not in the past.
EVENT_PAST_GRACE: Final = timedelta(minutes=5)


def _event_request(values: dict[str, str], now: datetime | None) -> DeviceRequest | None:
    """A calendar event for the phone's calendar, or ``None`` when unsound.

    The phone is handed exactly what this builds, so every value is checked
    again whatever the extractor already did, and the moment is checked against
    the person's *own* clock: an event in the past, or more than a year away, is
    a misheard date and becomes a question, not a calendar entry. With no local
    time there is no way to tell, so there is no event. The phone opens its
    calendar with the event filled in and the person saves it there; nothing is
    created until they do, so no confirmation card is needed.
    """
    if now is None:
        return None
    title = values.get(DEVICE_TITLE_KIND, "")
    hour, minute = values.get(DEVICE_HOUR_KIND, ""), values.get(DEVICE_MINUTE_KIND, "")
    length = values.get(DEVICE_DURATION_KIND, "")
    if not title or not (hour.isdecimal() and minute.isdecimal() and length.isdecimal()):
        return None
    try:
        day = date.fromisoformat(values.get(DEVICE_DATE_KIND, ""))
        start = datetime(day.year, day.month, day.day, int(hour), int(minute))
    except ValueError:
        return None
    # Compared as plain local times: both are on the person's own wall clock.
    local_now = now.replace(tzinfo=None)
    if start < local_now - EVENT_PAST_GRACE:
        return None
    if start > local_now + timedelta(days=MAX_EVENT_DAYS_AHEAD):
        return None
    arguments = {
        "title": title,
        "start": start.isoformat(timespec="minutes"),
        "duration_minutes": str(int(length)),
    }
    place = values.get(DEVICE_PLACE_KIND)
    if place:
        arguments["place"] = place
    return DeviceRequest(CREATE_EVENT_ACTION, arguments, requires_confirmation=False)


def _reminder_request(values: dict[str, str], now: datetime | None) -> DeviceRequest | None:
    """A plain reminder, put to the person as a question: where should it go?

    Built from the same checks as an event -- a sound title, a real moment, not
    in the past, not more than a year away, judged on the person's own clock --
    but it carries no length and needs the person's word: the phone shows a card
    (calendar, timer or alarm) and does nothing until one is tapped.
    """
    event = _event_request(values, now)
    if event is None:
        return None
    arguments = {"title": event.arguments["title"], "start": event.arguments["start"]}
    return DeviceRequest(CREATE_REMINDER_ACTION, arguments, requires_confirmation=True)


#: How far a calendar question may reach, on the person's own clock. A week
#: back and a quarter ahead cover "what did I have on Tuesday" and "am I free
#: in January"; two weeks at most keeps what leaves the phone small.
CALENDAR_WINDOW_MAX_DAYS: Final = 14
CALENDAR_LOOKBACK_DAYS: Final = 7
CALENDAR_LOOKAHEAD_DAYS: Final = 90


def _calendar_request(values: dict[str, str], now: datetime | None) -> DeviceRequest | None:
    """Reading the calendar for a window, or ``None`` when the window is unsound.

    The phone is handed exactly this window, so it is checked again whatever
    the extractor already did: two real dates, in order, at most two weeks
    long, starting no more than a week ago nor more than a quarter ahead --
    all on the person's *own* clock. With no local time there is no way to tell
    what "tomorrow" meant, so there is no read.
    """
    if now is None:
        return None
    try:
        first = date.fromisoformat(values.get(DEVICE_FROM_DATE_KIND, ""))
        last = date.fromisoformat(values.get(DEVICE_TO_DATE_KIND, ""))
    except ValueError:
        return None
    today = now.date()
    if first > last or (last - first).days + 1 > CALENDAR_WINDOW_MAX_DAYS:
        return None
    if first < today - timedelta(days=CALENDAR_LOOKBACK_DAYS):
        return None
    if first > today + timedelta(days=CALENDAR_LOOKAHEAD_DAYS):
        return None
    arguments = {"from_date": first.isoformat(), "to_date": last.isoformat()}
    return DeviceRequest(READ_CALENDAR_ACTION, arguments, requires_confirmation=False)


def _spoken_window(first: str, last: str, language: str | None) -> str:
    """A calendar window ("2026-11-24", "2026-11-26") as dates in words."""

    def day(text: str) -> str:
        moment = date.fromisoformat(text)
        return message(
            "window_day",
            language,
            weekday=message(f"weekday_{moment.weekday()}", language),
            month=message(f"month_{moment.month}", language),
            day=str(moment.day),
        )

    if first == last:
        return day(first)
    return message("window_range", language, start=day(first), end=day(last))


def _spoken_moment(start: str, language: str | None) -> str:
    """An event's start ("2026-11-24T15:00") as a date and time in words."""
    moment = datetime.fromisoformat(start)
    return message(
        "event_when",
        language,
        weekday=message(f"weekday_{moment.weekday()}", language),
        month=message(f"month_{moment.month}", language),
        day=str(moment.day),
        time=f"{moment:%H:%M}",
    )


def _clock_request(action: str, values: dict[str, str]) -> DeviceRequest | None:
    """A timer or alarm for the phone's clock, or ``None`` when it is incomplete.

    The extractor already refuses out-of-range values; the digits are checked
    again here because the phone is handed exactly what this builds. Needs no
    confirmation: it changes only the person's own clock, in plain sight, and
    is undone there.
    """
    if action == SET_TIMER_ACTION:
        seconds = values.get(DEVICE_SECONDS_KIND, "")
        if not seconds.isdecimal() or int(seconds) < 1:
            return None
        arguments = {"seconds": str(int(seconds))}
    else:
        hour = values.get(DEVICE_HOUR_KIND, "")
        minute = values.get(DEVICE_MINUTE_KIND, "")
        if not (hour.isdecimal() and minute.isdecimal()):
            return None
        if int(hour) > 23 or int(minute) > 59:
            return None
        arguments = {"hour": str(int(hour)), "minute": str(int(minute))}
    label = values.get(DEVICE_TEXT_KIND)
    if label:
        arguments["label"] = label
    return DeviceRequest(action, arguments, requires_confirmation=False)


#: The coolest and warmest temperature a voice command may set, in Celsius. A value
#: outside it is dropped whole -- a question is better than 35 degrees by mistake.
CAR_TEMPERATURE_RANGE: Final = (15.0, 32.0)

#: The most steps (degrees, fan levels, volume steps) one voice command may move.
CAR_MAX_DELTA: Final = 5


def _car_temperature(text: str) -> str | None:
    """``text`` as a temperature in plain digits ("22", "19.5"), or ``None``."""
    try:
        value = float(text)
    except ValueError:
        return None
    low, high = CAR_TEMPERATURE_RANGE
    if not low <= value <= high:  # also false for NaN
        return None
    return str(int(value)) if value == int(value) else f"{value:.1f}"


def _car_delta(text: str) -> str | None:
    """``text`` as a signed step count ("+1", "-2"), or ``None`` when unusable."""
    digits = text.lstrip("+-")
    if len(text) - len(digits) > 1 or not digits.isdecimal():
        return None
    steps = int(digits)
    if not 1 <= steps <= CAR_MAX_DELTA:
        return None
    return f"{'-' if text.startswith('-') else '+'}{steps}"


def _car_request(action: str, values: dict[str, str]) -> DeviceRequest | None:
    """A cabin control for the car, or ``None`` when it is incomplete or out of range.

    The extractor only forwards what the model wrote; every value is checked
    here, because the vehicle is handed exactly what this builds. Needs no
    confirmation: it is the driver's own cabin, in plain sight, and undone by
    asking again. Safety systems have no action here at all, so no request can
    reach them.
    """
    arguments: dict[str, str]
    if action == CAR_CLIMATE_SET_ACTION:
        temperature = _car_temperature(values.get(DEVICE_TEMPERATURE_KIND, ""))
        if temperature is None:
            return None
        arguments = {"temperature": temperature}
    elif action in (CAR_CLIMATE_ADJUST_ACTION, CAR_FAN_ADJUST_ACTION, CAR_VOLUME_ADJUST_ACTION):
        delta = _car_delta(values.get(DEVICE_DELTA_KIND, ""))
        if delta is None:
            return None
        arguments = {"delta": delta}
    elif action == CAR_SEAT_HEAT_ACTION:
        seat = values.get(DEVICE_SEAT_KIND, "")
        state = values.get(DEVICE_STATE_KIND, "")
        if seat not in ("driver", "passenger") or state not in ("on", "off"):
            return None
        arguments = {"seat": seat, "state": state}
    elif action == CAR_DEFROST_ACTION:
        target = values.get(DEVICE_TARGET_KIND, "")
        if target not in ("windshield", "rear"):
            return None
        arguments = {"target": target}
    elif action == CAR_WINDOW_ACTION:
        window = values.get(DEVICE_WINDOW_KIND, "")
        state = values.get(DEVICE_STATE_KIND, "")
        if window not in ("driver", "passenger", "rear", "all") or state not in ("open", "closed"):
            return None
        arguments = {"window": window, "state": state}
    elif action == CAR_AC_POWER_ACTION:
        state = values.get(DEVICE_STATE_KIND, "")
        if state not in ("on", "off"):
            return None
        arguments = {"state": state}
    else:
        return None
    return DeviceRequest(action, arguments, requires_confirmation=False)


def _spoken_duration(seconds: int, language: str | None) -> str:
    """``seconds`` as hours, minutes and seconds in the person's language."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [
        message(key, language, n=str(amount))
        for key, amount in (
            ("duration_hours", hours),
            ("duration_minutes", minutes),
            ("duration_seconds", secs),
        )
        if amount
    ]
    return " ".join(parts)


def _tool_arguments(tool_id: str, intent: Intent) -> dict[str, Any]:
    """Arguments for ``tool_id`` from the intent's entities.

    An entity of kind ``<namespace>.<argument>`` -- ``memory.title`` for
    ``memory.save`` -- becomes that argument. Nothing else is passed: the
    gateway validates the result against the tool's schema, so an argument
    the tool does not declare is refused there, not silently dropped here.
    """
    prefix = tool_id.split(".", 1)[0] + "."
    return {
        entity.kind[len(prefix) :]: entity.value
        for entity in intent.entities
        if entity.kind.startswith(prefix) and len(entity.kind) > len(prefix)
    }


def _saved_message(
    arguments: dict[str, Any], data: dict[str, Any], language: str | None = None
) -> str:
    """The deterministic reply for a verified save: ``Saved: <title>``.

    The title is the one that was executed, taken from the arguments; the
    tool's own echo of it is the fallback. No model rephrases it. The wording
    follows the user's language (M9.2); English when it is unknown.
    """
    title = arguments.get("title")
    if not isinstance(title, str) or not title.strip():
        title = data.get("title")
    if isinstance(title, str) and title.strip():
        return message("saved_title", language, title=title.strip())
    return message("saved", language)


def _text_of(events: list[BrainEvent]) -> str:
    """The reply text carried by ``text_delta`` events, joined."""
    return "".join(
        str(event.payload.get("text", "")) for event in events if event.type is EventType.TEXT_DELTA
    )


def _permission_message(missing: frozenset[Capability]) -> str:
    names = ", ".join(sorted(capability.value for capability in missing))
    return (
        f"I need permission for {names} before I can do that. "
        "You can turn it on under Permissions (the menu at the top right)."
    )


__all__ = ["BrainOrchestrator", "BrainPorts", "BrainResult", "PermissionRequired"]
