"""The turn pipeline.

One user message becomes: persist the user turn → run the Brain → stream the
reply → persist the assistant turn. Each stage has a rule that is easy to get
wrong, so they are stated here rather than left implicit.

**Persistence ordering.** The user turn is written *before* generation starts,
in its own transaction. The user said it; that fact does not depend on whether
Pulse manages to answer. If persistence and generation shared a transaction, a
model outage would erase the user's own message.

**No false COMPLETE.** The assistant turn is persisted only when the stream
emits ``response_completed``. A stream that errors, is cancelled, or simply
stops mid-sentence writes **nothing**. History therefore contains no turn that
misrepresents itself as a finished answer.

The honest consequence, stated rather than hidden: partial output the user saw
on screen is not stored. The schema has no field to mark a turn as truncated,
and inventing one silently was not an option (see ``docs/conversation.md`` §6).

**Cancellation.** A cancelled stream is not a failure. The user interrupted,
which Brain v0.6 §54 treats as a legitimate ending — so no error is recorded
and no assistant turn is written.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    error,
    response_completed,
    response_started,
    text_delta,
)
from app.brain.intent import READ_CALENDAR_ACTION, ExecutionContext, ResponseMode
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.states import BrainState
from app.common.database import AuthenticatedSession, Database
from app.context.resolver import (
    CONVERSATION_CONTEXT_LAYERS,
    SessionScopedContextResolver,
)
from app.conversation.brain_port import BrainConversationPort
from app.conversation.calendar_read import (
    CalendarQueryRegistry,
    build_request,
    clean_entries,
)
from app.conversation.completion import TurnCompletion, assistant_turn_id_for
from app.conversation.extraction import ModelIntentExtractor
from app.conversation.generation import SYSTEM_PROMPT, ModelResponseGenerator
from app.conversation.repository import (
    ASSISTANT_ROLE,
    USER_ROLE,
    Conversation,
    ConversationRepository,
    Turn,
)
from app.embedding_gateway.gateway import EmbeddingGateway
from app.knowledge.brain_port import BrainKnowledgePort
from app.knowledge.gateway import KnowledgeGateway
from app.language.messages import message
from app.language.service import LanguageService
from app.memory.brain_port import BrainMemoryPort
from app.memory.errors import MemoryNotFoundError, MemoryPermissionError
from app.memory.indexing import schedule_index_after_commit
from app.memory.service import MemoryService
from app.model_gateway.gateway import ModelGateway
from app.permissions.capabilities import Capability, DecisionReason
from app.permissions.service import PermissionCenter
from app.telemetry.logging import log_event
from app.telemetry.metrics import (
    TIME_TO_FIRST_TOKEN,
    TURN_DURATION,
    metrics,
)
from app.tools.builtin import memory_save
from app.tools.gateway import BrainToolPort, ToolGateway
from app.tools.registry import build_registry

logger = logging.getLogger("pulse-api")

#: How many prior turns are replayed to the model. Bounded deliberately: the
#: Context Engine (TASK 15) decides what is relevant, and until it exists a
#: fixed window is honest about being a placeholder rather than pretending to
#: be memory.
HISTORY_WINDOW = 20


@dataclass(frozen=True, slots=True)
class TurnRequest:
    """One inbound user message."""

    conversation_id: UUID
    text: str
    language: str | None = None
    turn_id: UUID | None = None
    """Client-supplied id. Makes the write idempotent under replay."""
    local_time: datetime | None = None
    """The person's own clock with its UTC offset, already validated (or ``None``)."""
    car_mode: bool = False
    """Read this request as one to the car's cabin controls (see ``ExecutionContext``)."""


@dataclass(frozen=True, slots=True)
class DeviceResult:
    """What the phone found when the server asked it to read the calendar.

    ``entries`` are the phone's own words about the person's schedule. They are
    passed straight to one model call and never stored; see
    :mod:`app.conversation.calendar_read`.
    """

    conversation_id: UUID
    query_id: str
    status: str
    entries: tuple[Mapping[str, Any], ...] = ()
    language: str | None = None
    local_time: datetime | None = None


#: What the person is told when the phone did not bring the calendar back.
_CALENDAR_REFUSALS: dict[str, str] = {
    "denied": "calendar_declined",
    "cancelled": "calendar_declined",
    "permission_required": "calendar_blocked",
    "unavailable": "calendar_unavailable",
}


@dataclass(frozen=True, slots=True)
class TurnResult:
    """A non-streaming turn outcome."""

    user_turn: Turn
    assistant_turn: Turn | None
    events: tuple[BrainEvent, ...]
    completed: bool
    replayed: bool = False


class ConversationService:
    """Runs turns. Owns ordering, streaming lifecycle and persistence rules."""

    __slots__ = (
        "_calendar_queries",
        "_database",
        "_embeddings",
        "_gateway",
        "_history_window",
        "_knowledge",
    )

    def __init__(
        self,
        database: Database,
        gateway: ModelGateway,
        embeddings: EmbeddingGateway | None = None,
        knowledge: KnowledgeGateway | None = None,
        *,
        history_window: int = HISTORY_WINDOW,
        calendar_queries: CalendarQueryRegistry | None = None,
    ) -> None:
        self._calendar_queries = calendar_queries
        self._database = database
        self._gateway = gateway
        self._embeddings = embeddings
        self._knowledge = knowledge
        self._history_window = history_window

    # ------------------------------------------------------------------
    async def create_conversation(self, user_id: UUID, *, title: str | None = None) -> Conversation:
        async with self._database.authenticated_session(user_id) as session:
            return await ConversationRepository(session).create(title=title)

    async def list_conversations(self, user_id: UUID) -> list[Conversation]:
        async with self._database.authenticated_session(user_id) as session:
            return await ConversationRepository(session).list_conversations()

    async def get_conversation(self, user_id: UUID, conversation_id: UUID) -> Conversation:
        async with self._database.authenticated_session(user_id) as session:
            return await ConversationRepository(session).get(conversation_id)

    async def list_turns(self, user_id: UUID, conversation_id: UUID) -> list[Turn]:
        async with self._database.authenticated_session(user_id) as session:
            return await ConversationRepository(session).list_turns(conversation_id)

    # ------------------------------------------------------------------
    # The pipeline
    # ------------------------------------------------------------------
    async def stream_turn(
        self, user_id: UUID, request: TurnRequest, *, request_id: UUID | None = None
    ) -> AsyncIterator[BrainEvent]:
        """Run one turn, streaming events as they are produced.

        Ordering, and why:

        1. **Persist the user turn.** Its own transaction, closed before
           generation begins. A long stream must not hold a database
           transaction open, and the user's message is a fact regardless of
           what happens next.
        2. **Read history** in the same transaction, so the model sees exactly
           what was stored.
        3. **Run the Brain**, which decides and streams.
        4. **Persist the assistant turn** only on ``response_completed``, in a
           fresh transaction, under an id derived from the user turn's id.

        **A replayed ``turn_id`` completes the turn instead of refusing it**
        (M8.1, ADR 0003 addendum). The client retries after a cut-off with the
        same id, and what it needs is the answer to that turn, not an error:

        - the reply is already stored -> it is streamed back verbatim, with no
          model call and nothing written (D1);
        - no reply, but the turn already saved its memory -> the deterministic
          ``Saved: <title>`` is reconstructed from that memory and persisted as
          the reply, with no model call (D2');
        - neither -> the Brain runs again for the *same* turn. Its write is
          keyed to the turn id, so a memory it saves is the one it would have
          saved the first time, never a second one.

        A ``turn_id`` that names another conversation's turn, or a reply, is
        still refused as already sent: it cannot be this request's turn.
        """
        request_id = request_id or uuid4()
        trace_id = str(request_id)

        # -- 1 and 2: persist the user turn (or find it, on replay), read
        # history, then let go of the transaction. Nothing below this block
        # holds a database connection.
        async with self._database.authenticated_session(user_id) as session:
            repository = ConversationRepository(session)
            user_turn: Turn | None = None
            recovered: str | None = None

            language = await _user_language(session, request)

            if request.turn_id is not None:
                existing = await repository.find_turn(request.turn_id)
                if existing is not None:
                    if (
                        existing.role != USER_ROLE
                        or existing.conversation_id != request.conversation_id
                    ):
                        yield error(
                            trace_id,
                            ErrorCode.VALIDATION_ERROR,
                            message("already_sent", language),
                            turn_id=str(existing.id),
                        )
                        return
                    user_turn = existing
                    recovered = await self._recover_reply(session, repository, existing, language)

            if user_turn is None:
                user_turn = await repository.append_turn(
                    conversation_id=request.conversation_id,
                    role=USER_ROLE,
                    content=request.text,
                    language=request.language,
                    turn_id=request.turn_id,
                )
            # Only the window, and from the correct end. Fetching ascending
            # and slicing the tail returned the oldest-of-the-first-hundred
            # once a conversation passed the limit, so the model stopped
            # seeing anything recent.
            history = await repository.list_recent_turns(
                request.conversation_id, limit=self._history_window or 1
            )

        completion = TurnCompletion()
        started = time.monotonic()

        if recovered is not None:
            # D1 / D2': the answer exists; say it again. No model, no Brain --
            # but the same convergence rule and the same persistence gate as
            # a fresh answer, so a replay cannot store what a run could not.
            for event in _recovered_events(trace_id, recovered):
                completion.observe(event)
                yield event
            completion.close()
        else:
            context = ExecutionContext(
                request_id=request_id,
                user_id=user_id,
                conversation_id=request.conversation_id,
                language=language,
                local_time=request.local_time,
                turn_id=user_turn.id,
                car_mode=request.car_mode,
            )
            window = history if self._history_window else []

            # -- 3: orchestrate. The Brain owns every decision; the generator
            # only turns an approved intent into words.
            brain = self._build_brain(user_id, window)
            first_token_recorded = False

            try:
                async for event in brain.stream(request.text, context):
                    completion.observe(event)
                    self._note_calendar_request(user_id, request.conversation_id, event)

                    if not first_token_recorded and event.type is EventType.TEXT_DELTA:
                        # Measured at the first token the user could actually
                        # see, not at the first event: response_started arrives
                        # before any content and would flatter the number.
                        metrics.observe(
                            TIME_TO_FIRST_TOKEN,
                            (time.monotonic() - started) * 1000,
                        )
                        first_token_recorded = True

                    yield event
                completion.close()
            except (asyncio.CancelledError, GeneratorExit):
                # The client disconnected or the user interrupted. Cancellation
                # is recorded rather than swallowed, so the persistence check
                # below is skipped by the raise -- and no completion is ever
                # fabricated.
                completion.cancel()
                raise

        # -- 4: persist only a genuinely finished answer.
        #
        # One question, asked once. `may_persist` requires a genuine
        # completion, no preceding failure, and actual content -- so partial,
        # errored, cancelled and empty responses all leave nothing behind.
        metrics.observe(
            TURN_DURATION,
            (time.monotonic() - started) * 1000,
            outcome=completion.phase.value,
        )

        if not completion.may_persist:
            return

        async with self._database.authenticated_session(user_id) as session:
            repository = ConversationRepository(session)
            assistant_turn_id = completion.assistant_turn_id(user_turn.id)

            # Idempotent by primary key: a duplicated or retried request for
            # the same user turn derives the same id and the second write is
            # refused rather than producing two replies to one question.
            if await repository.find_turn(assistant_turn_id) is not None:
                return

            await repository.append_turn(
                conversation_id=request.conversation_id,
                role=ASSISTANT_ROLE,
                content=completion.content,
                language=request.language,
                turn_id=assistant_turn_id,
            )

    def _note_calendar_request(
        self, user_id: UUID, conversation_id: UUID, event: BrainEvent
    ) -> None:
        """Remember a calendar read the phone has just been asked to do.

        The second request (:meth:`answer_device_result`) is accepted only for a
        query registered here, once, for this person and this conversation.
        """
        if self._calendar_queries is None or event.type is not EventType.DEVICE_ACTION:
            return
        payload = event.payload
        if payload.get("action") != READ_CALENDAR_ACTION:
            return
        try:
            first = date.fromisoformat(str(payload["from_date"]))
            last = date.fromisoformat(str(payload["to_date"]))
            query_id = str(payload["query_id"])
        except (KeyError, ValueError):
            return
        self._calendar_queries.register(user_id, query_id, conversation_id, first, last)

    async def answer_device_result(
        self, user_id: UUID, result: DeviceResult, *, request_id: UUID | None = None
    ) -> AsyncIterator[BrainEvent]:
        """Answer a calendar question from what the phone read -- the second leg.

        **Nothing is persisted**: not the entries, not the answer. The history
        keeps only the short line of the first leg. That is deliberate (the
        person's schedule is not something Pulse keeps), and the cost is stated
        rather than hidden: the answer is not in the transcript afterwards.

        The query must be one this person was just given, for this conversation,
        and is spent by being read -- a replay finds nothing. Whatever the phone
        sends is validated again (:func:`clean_entries`); the permission is
        checked again too, because the person may have changed it in between.
        """
        trace_id = str(request_id or uuid4())
        language = result.language
        pending = (
            self._calendar_queries.take(user_id, result.query_id, result.conversation_id)
            if self._calendar_queries is not None
            else None
        )
        if pending is None:
            yield error(
                trace_id, ErrorCode.VALIDATION_ERROR, message("calendar_expired", language)
            )
            return

        refusal = _CALENDAR_REFUSALS.get(result.status)
        if refusal is None and result.status != "ok":
            refusal = "calendar_unavailable"
        if refusal is None:
            decision: Any = await _SessionScopedPermissions(self._database, user_id).check(
                Capability.CALENDAR
            )
            if not decision.allowed and decision.reason is not DecisionReason.NOT_GRANTED:
                refusal = "calendar_blocked"
        if refusal is not None:
            log_event(logger, "calendar.not_answered", outcome=result.status)
            yield response_started(trace_id, response_mode=ResponseMode.TEXT.value)
            yield text_delta(trace_id, message(refusal, language))
            yield response_completed(trace_id, state=BrainState.COMPLETE.value)
            return

        async with self._database.authenticated_session(user_id) as session:
            turns = await ConversationRepository(session).list_recent_turns(
                result.conversation_id, limit=self._history_window or 1
            )
            if language is None:
                language = await _profile_language(session)
        question = next((turn.content for turn in reversed(turns) if turn.role == USER_ROLE), None)
        if question is None:
            yield error(
                trace_id, ErrorCode.VALIDATION_ERROR, message("calendar_expired", language)
            )
            return

        entries = clean_entries(result.entries, pending.first_day, pending.last_day)
        # A count and nothing else: titles and places never reach a log.
        log_event(logger, "calendar.answering", count=len(entries))
        model_request = build_request(
            system_prompt=SYSTEM_PROMPT,
            question=question,
            entries=entries,
            first_day=pending.first_day,
            last_day=pending.last_day,
            now=result.local_time,
        )
        async for event in self._gateway.stream_events(
            model_request, trace_id, response_mode=ResponseMode.TEXT.value
        ):
            yield event

    async def _recover_reply(
        self,
        session: AuthenticatedSession,
        repository: ConversationRepository,
        user_turn: Turn,
        language: str | None = None,
    ) -> str | None:
        """The reply to a replayed turn, without a model call -- or ``None``.

        D1: the stored reply. D2': the deterministic reply reconstructed from
        the memory this turn saved under its turn-keyed id; the caller stores
        it through the ordinary persistence gate, so the next replay is D1.
        ``None`` when neither exists (the first run got nowhere), or when
        long-term memory has since been switched off -- a person who opted
        out gets no memory content back, so the turn is run again and the
        gate decides. Reads only; nothing is written here.
        """
        stored = await repository.find_turn(assistant_turn_id_for(user_turn.id))
        if stored is not None:
            log_event(logger, "conversation.turn_replayed", outcome="stored_reply")
            return stored.content

        try:
            memory = await MemoryService(session).get(memory_save.turn_memory_id(user_turn.id))
        except (MemoryNotFoundError, MemoryPermissionError):
            log_event(logger, "conversation.turn_replayed", outcome="rerun")
            return None

        log_event(logger, "conversation.turn_replayed", outcome="reconstructed")
        return saved_reply(memory.title, language)

    async def run_turn(
        self, user_id: UUID, request: TurnRequest, *, request_id: UUID | None = None
    ) -> TurnResult:
        """Non-streaming variant, for clients that want one response.

        Shares the streaming path rather than duplicating the rules, so the
        persistence and completion guarantees cannot drift between the two.
        """
        events: list[BrainEvent] = []
        async for event in self.stream_turn(user_id, request, request_id=request_id):
            events.append(event)

        # Replayed through the same tracker rather than scanned for a
        # completion event. Scanning would report success for a stream that
        # errored and *then* completed, which is exactly the case the tracker
        # exists to reject -- and the two answers must not differ between the
        # streaming and non-streaming paths.
        completion = TurnCompletion()
        for event in events:
            completion.observe(event)
        completion.close()
        completed = completion.may_persist
        replayed = any(
            (event.type is EventType.ERROR and "turn_id" in event.payload)
            or (event.type is EventType.RESPONSE_STARTED and event.payload.get("replayed"))
            for event in events
        )

        async with self._database.authenticated_session(user_id) as session:
            turns = await ConversationRepository(session).list_turns(request.conversation_id)

        user_turns = [turn for turn in turns if turn.role == USER_ROLE]
        assistant_turns = [turn for turn in turns if turn.role == ASSISTANT_ROLE]

        return TurnResult(
            user_turn=user_turns[-1],
            assistant_turn=assistant_turns[-1] if completed and assistant_turns else None,
            events=tuple(events),
            completed=completed,
            replayed=replayed,
        )

    # ------------------------------------------------------------------
    def _build_brain(self, user_id: UUID, history: list[Turn]) -> BrainOrchestrator:
        """Construct an orchestrator for one turn.

        The permission center needs a session, and a long stream must not hold
        one. So permission checks run against a short-lived session opened per
        check rather than one held for the stream's lifetime.

        The extractor shares the gateway with the response generator, so both
        are refused by the same circuit breaker when the provider is down. Its
        failures are not the turn's failures: it falls back to the Brain's own
        default intent, which is what an unconfigured provider produces today.

        The memory port is supplied only when an embedding gateway is, because
        recall without embeddings is not recall. Absent one, the Brain keeps
        its null port and the turn behaves exactly as it did before -- an
        honest absence rather than a port that always returns nothing. The
        context resolver is supplied on the same condition, for the same
        reason: the Context Engine it wraps needs the gateway to construct.

        The orchestrator calls the memory port only when the intent routes to
        ``MEMORY_READ``, and only after the permission gate has passed, so
        wiring it here does not make every turn read memory.

        ``CONVERSATION_CONTEXT_LAYERS`` is passed explicitly rather than left
        to the resolver's default, because the reason for it lives here: this
        method is where the canonical transcript is handed to the response
        generator, and the layers excluded there are exactly the ones already
        supplied on the two lines below.

        The knowledge port depends on neither the database nor embeddings, so
        it is supplied on its own condition. The gateway is process-wide and
        shared, so its circuit breaker sees every search; the port around it is
        per-turn, because it holds that turn's last error.

        The knowledge port is the single production path for live external
        lookups. The Context Engine's ``EXTERNAL`` layer is the other candidate
        and has no source, so today there is nothing to duplicate -- and if a
        source is ever added there, it must serve connected-service context
        rather than repeat the search this port already performs.
        """
        extractor = ModelIntentExtractor(self._gateway)
        responder = ModelResponseGenerator(self._gateway, history=history)
        ports = BrainPorts(intent_extractor=extractor, response=responder)

        # Each port is supplied only when its dependency is, so an absent
        # dependency leaves the Brain's null port in place and the turn behaves
        # exactly as it did before -- an honest absence rather than a port that
        # always returns nothing.
        if self._embeddings is not None:
            ports.context = SessionScopedContextResolver(
                self._database,
                user_id,
                self._embeddings,
                layers=CONVERSATION_CONTEXT_LAYERS,
            )
            ports.memory = BrainMemoryPort(self._database, user_id, self._embeddings)

        if self._knowledge is not None:
            ports.knowledge = BrainKnowledgePort(self._knowledge)

        # The conversation port (M11) needs only the database and the gateway,
        # both always present, so it is supplied unconditionally. The
        # orchestrator reaches it only when the intent routes to
        # ``conversation.read`` -- a SUMMARY request -- so wiring it here does
        # not make every turn read old conversations.
        ports.conversation = BrainConversationPort(self._database, user_id, self._gateway)

        # Tools depend on nothing external: the registry, the gateway and the
        # permission gate are all built from the caller's own session, so the
        # port is supplied unconditionally. The orchestrator reaches it for a
        # write with a tool behind it (``memory.save``), always through the
        # gateway in front of it.
        #
        # A saved memory is indexed after its transaction commits, in the
        # background, so the reply never waits on the embedding provider. The
        # follow-up exists only when an embedding gateway does -- without one
        # the memory is stored, reported ``is_indexed: false`` and picked up by
        # the backlog drain later, exactly as a provider outage leaves it.
        after_commit = (
            _MemoryIndexingFollowUp(self._database, self._embeddings, user_id)
            if self._embeddings is not None
            else None
        )
        ports.tools = _SessionScopedToolPort(self._database, user_id, after_commit=after_commit)

        return BrainOrchestrator(
            _SessionScopedPermissions(self._database, user_id),  # type: ignore[arg-type]
            ports,
        )


#: The deterministic reply for a verified save, as the orchestrator words it.
#: Kept identical on purpose: a replay must say what the first run said.
SAVED_PREFIX = "Saved: "


def saved_reply(title: str | None, language: str | None = None) -> str:
    """``Saved: <title>``, or ``Saved.`` when the memory has no title left.

    Worded in the user's language (M9.2); English when it is unknown, which
    keeps ``SAVED_PREFIX`` the English form it always was.
    """
    text = (title or "").strip()
    return message("saved_title", language, title=text) if text else message("saved", language)


async def _user_language(session: AuthenticatedSession, request: TurnRequest) -> str | None:
    """The language for the Brain's own replies: the request's tag, else the profile.

    A profile lookup that fails for any reason yields ``None`` (English): a
    missing preference must never turn a working turn into an error.
    """
    if request.language:
        return request.language
    try:
        return await LanguageService(session).get_preference()
    except Exception:  # fallback by design, see docstring
        return None


async def _profile_language(session: AuthenticatedSession) -> str | None:
    """The saved language preference, or ``None`` when it cannot be read."""
    try:
        return await LanguageService(session).get_preference()
    except Exception:  # fallback by design: a missing preference is not an error
        return None


def _recovered_events(trace_id: str, reply: str) -> tuple[BrainEvent, ...]:
    """The three events a recovered reply is streamed as (D1 / D2')."""
    return (
        _replayed_response_started(trace_id),
        text_delta(trace_id, reply),
        response_completed(trace_id, state=BrainState.COMPLETE.value),
    )


def _replayed_response_started(trace_id: str) -> BrainEvent:
    """``response_started`` for a replayed turn.

    The payload carries ``replayed`` so the non-streaming result can report it
    and a client that reads only ``response_mode`` sees an ordinary start.
    """
    return BrainEvent(
        EventType.RESPONSE_STARTED,
        trace_id,
        {"response_mode": ResponseMode.TEXT.value, "replayed": True},
    )


class _SessionScopedPermissions:
    """Permission checks that open their own short-lived session.

    A streaming turn can last tens of seconds. Holding a database transaction
    open for its duration would pin a pooled connection and, under
    transaction-mode pooling, block other work for no benefit. Permission state
    is read at decision time, which is what the Brain needs, and the connection
    is returned immediately.
    """

    __slots__ = ("_database", "_user_id")

    def __init__(self, database: Database, user_id: UUID) -> None:
        self._database = database
        self._user_id = user_id

    async def check(self, capability: object, scope: object = None) -> object:
        async with self._database.authenticated_session(self._user_id) as session:
            center = PermissionCenter(session)
            if scope is None:
                return await center.check(capability)  # type: ignore[arg-type]
            return await center.check(capability, scope)  # type: ignore[arg-type]


#: Called after a tool's transaction commits, with the tool id and its
#: verified result. Must not raise: the write already happened and has been
#: reported to the user.
ToolFollowUp = Callable[[str, dict[str, Any]], Awaitable[None]]


class _MemoryIndexingFollowUp:
    """Schedules post-commit indexing for a memory ``memory.save`` just wrote.

    Knows exactly one tool. When a second tool needs a follow-up this becomes
    a table; until then a table would be a fiction about generality.

    Scheduling is fire-and-forget on purpose (ADR 0004): the reply has already
    been decided, and holding it for an embedding round trip would put the
    provider's latency on every remembered fact. Failure is logged by the task
    itself and the memory stays pending for the backlog drain.
    """

    __slots__ = ("_database", "_embeddings", "_user_id")

    def __init__(self, database: Database, embeddings: EmbeddingGateway, user_id: UUID) -> None:
        self._database = database
        self._embeddings = embeddings
        self._user_id = user_id

    async def __call__(self, tool_id: str, result: dict[str, Any]) -> None:
        if tool_id != memory_save.TOOL_ID:
            return
        try:
            memory_id = UUID(str(result.get("memory_id")))
        except ValueError:
            # A verified result always carries the id; a malformed one is a
            # tool bug worth a log line, never a failed turn.
            log_event(logger, "memory.index_unscheduled", level=logging.WARNING, tool_id=tool_id)
            return
        schedule_index_after_commit(self._database, self._embeddings, self._user_id, memory_id)


class _SessionScopedToolPort:
    """Tool execution that opens its own short-lived session per call.

    Same reasoning as :class:`_SessionScopedPermissions`: a streaming turn must
    not hold a transaction, and the registry is built per authenticated
    caller because every executor holds that caller's RLS-scoped session.
    Each call therefore opens a session, builds the gateway in front of it and
    delegates to :class:`BrainToolPort`, so the Brain reaches an executor only
    through resolve, validation, permission, confirmation and verification.

    The session closes when the call returns: a verified result is already
    committed, and a refusal has written nothing.

    ``after_commit`` runs once the session has closed -- that is, after the
    tool's transaction committed -- with the tool id and the verified result.
    It is the one place a follow-up can rely on the write being visible to a
    new session, which is what post-commit indexing needs. A refusal raises
    before it, so nothing follows a write that did not happen.
    """

    __slots__ = ("_after_commit", "_database", "_user_id")

    def __init__(
        self, database: Database, user_id: UUID, *, after_commit: ToolFollowUp | None = None
    ) -> None:
        self._database = database
        self._user_id = user_id
        self._after_commit = after_commit

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        async with self._database.authenticated_session(self._user_id) as session:
            gateway = ToolGateway(build_registry(session), PermissionCenter(session))
            result = await BrainToolPort(gateway).execute(tool_id, arguments, context)
        # The transaction is committed here. Only now may a follow-up act on it.
        if self._after_commit is not None:
            await self._after_commit(tool_id, result)
        return result

    async def verify(self, tool_id: str, result: dict[str, Any], context: ExecutionContext) -> bool:
        """Verification already happened inside :meth:`execute`.

        Mirrors :meth:`BrainToolPort.verify`: a result only reaches the Brain
        if the gateway verified it, so this needs no session of its own.
        """
        del tool_id, context
        return bool(result)


__all__ = [
    "HISTORY_WINDOW",
    "SAVED_PREFIX",
    "ConversationService",
    "DeviceResult",
    "TurnRequest",
    "TurnResult",
    "saved_reply",
]
