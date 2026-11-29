"""Context layer selection on the live Brain path (M3b).

No database, no embedding provider, no model. ``ConversationRepository``,
``MemoryRetrieval`` and ``PermissionCenter`` are substituted at the Context
Engine's module seams and *count their calls*, because the property under test
is that an unselected layer does no work -- which a test that only inspected
the returned bundle could not tell apart from a layer that worked and was
discarded.

What these tests are responsible for:

* an unselected layer issues no query, no retrieval and no permission check;
* the layers the conversation pipeline already supplies are the ones the live
  selection leaves out, and the transcript reaches the model exactly once;
* a memory turn retrieves memories once, through the M3a port, never twice;
* context that is genuinely additional still reaches the system prompt;
* an unreachable context source costs the turn its context, not the turn.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import ModuleType
from typing import Any, cast
from uuid import uuid4

from app.brain.intent import ExecutionContext, Intent, RequestType
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.ports import GatheredInformation, NullContextResolver
from app.common.database import Database
from app.context import engine as engine_module
from app.context import resolver as resolver_module
from app.context.contracts import (
    ALL_LAYERS,
    ContextBundle,
    ContextItem,
    ContextLayer,
    ContextRequest,
    ContextUnavailableReason,
    LayerResult,
)
from app.context.engine import ContextEngine
from app.context.resolver import (
    CONVERSATION_CONTEXT_LAYERS,
    BrainContextResolver,
    SessionScopedContextResolver,
    render,
)
from app.conversation.generation import SYSTEM_PROMPT, ModelResponseGenerator
from app.conversation.repository import Turn
from app.conversation.service import ConversationService
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory import brain_port as memory_port_module
from app.model_gateway.contracts import ModelRequest
from app.permissions.capabilities import Capability, PermissionState, evaluate
from app.security.injection import FENCE_OPEN

USER = uuid4()
CONVERSATION = uuid4()

#: Text that must never appear twice in one request.
HISTORY_TEXT = "I am flying to Vienna on Tuesday"


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------
class FakeSession:
    """Enough of an AuthenticatedSession to construct the engine."""


def _swap(module: ModuleType, name: str, value: object) -> object:
    """Replace a module global for one test and return the original.

    By name, because the global is the module's own import rather than
    something it exports, which is exactly what the test needs to replace.
    """
    original = getattr(module, name)
    setattr(module, name, value)
    return original


def _db(error: Exception | None = None) -> Database:
    """The fake database, typed as the real one it stands in for."""
    return cast(Database, FakeDatabase(error))


#: An embedding gateway that is never called on these paths.
_NO_EMBEDDINGS = cast(EmbeddingGateway, object())


class FakeDatabase:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.opened = 0
        self.closed = 0

    @asynccontextmanager
    async def authenticated_session(self, user_id: Any) -> Any:
        if self.error is not None:
            raise self.error
        self.opened += 1
        try:
            yield FakeSession()
        finally:
            self.closed += 1


class Counter:
    """Shared tally, so two seams can be proven to be one retrieval."""

    def __init__(self) -> None:
        self.history_queries = 0
        self.memory_searches = 0
        self.permission_checks = 0


class FakeMemory:
    def __init__(self, title: str) -> None:
        self.id = uuid4()
        self.title = title
        self.summary = None
        self.updated_at = None


class Seams:
    """Substitutes every source the Context Engine and memory port can reach.

    Installed as a context manager so a test cannot leak a patched module into
    the next one.
    """

    def __init__(
        self,
        counter: Counter,
        *,
        memories: tuple[FakeMemory, ...] = (),
        permission_granted: bool = True,
    ) -> None:
        self.counter = counter
        self.memories = memories
        self.permission_granted = permission_granted
        self._saved: dict[str, Any] = {}

    def __enter__(self) -> Seams:
        counter, outer = self.counter, self

        class _Repository:
            def __init__(self, session: Any) -> None:
                pass

            async def list_recent_turns(
                self, conversation_id: Any, *, limit: int = 0
            ) -> list[Turn]:
                counter.history_queries += 1
                return [_turn("user", HISTORY_TEXT)]

        class _Retrieval:
            def __init__(self, session: Any, embeddings: Any) -> None:
                pass

            async def search(
                self, query: str | None = None, *, limit: int = 0, **kwargs: Any
            ) -> Any:
                counter.memory_searches += 1
                return type("Result", (), {"memories": outer.memories, "scores": ()})()

        class _Permissions:
            def __init__(self, session: Any) -> None:
                pass

            async def check(self, capability: Any, scope: Any = None) -> Any:
                counter.permission_checks += 1
                return evaluate(
                    capability,
                    PermissionState.ALWAYS if outer.permission_granted else None,
                )

        self._saved = {
            "repo": _swap(engine_module, "ConversationRepository", _Repository),
            "engine_retrieval": _swap(engine_module, "MemoryRetrieval", _Retrieval),
            "permissions": _swap(engine_module, "PermissionCenter", _Permissions),
            "port_retrieval": _swap(memory_port_module, "MemoryRetrieval", _Retrieval),
        }
        return self

    def __exit__(self, *exc: object) -> None:
        _swap(engine_module, "ConversationRepository", self._saved["repo"])
        _swap(engine_module, "MemoryRetrieval", self._saved["engine_retrieval"])
        _swap(engine_module, "PermissionCenter", self._saved["permissions"])
        _swap(memory_port_module, "MemoryRetrieval", self._saved["port_retrieval"])


class ExternalSourceEngine(ContextEngine):
    """A Context Engine whose EXTERNAL layer has a source.

    No external source exists in this build, so this subclass stands in for the
    task that lands one. Everything downstream of it -- budgeting, rendering,
    fencing, the Brain, the system prompt -- is the real implementation.
    """

    def _external(self, request: ContextRequest) -> LayerResult:
        if not request.includes(ContextLayer.EXTERNAL):
            return LayerResult(
                layer=ContextLayer.EXTERNAL,
                unavailable=ContextUnavailableReason.NOT_REQUESTED,
            )
        return LayerResult(
            layer=ContextLayer.EXTERNAL,
            items=(
                ContextItem(
                    layer=ContextLayer.EXTERNAL,
                    text="Calendar: dentist at 16:00 today",
                ),
            ),
        )


class FakePermissions:
    def __init__(self, granted: set[Capability] | None = None) -> None:
        self.granted = granted or set()

    async def check(self, capability: Capability, scope: Any = None) -> Any:
        state = PermissionState.ALWAYS if capability in self.granted else None
        return evaluate(capability, state)


class StubExtractor:
    def __init__(self, intent: Intent) -> None:
        self.intent = intent

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        return self.intent


class CapturingGateway:
    """Captures the ModelRequest the generator built."""

    def __init__(self) -> None:
        self.request: ModelRequest | None = None

    async def stream_events(
        self, request: ModelRequest, trace_id: Any, *, response_mode: str = ""
    ) -> Any:
        self.request = request
        return
        yield  # type: ignore[unreachable]  # pragma: no cover - makes this an async generator


def _turn(role: str, content: str) -> Turn:
    return Turn(
        id=uuid4(),
        conversation_id=CONVERSATION,
        role=role,
        content=content,
        language=None,
        created_at=None,  # type: ignore[arg-type]
    )


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=USER, conversation_id=CONVERSATION)


def engine(counter: Counter) -> ContextEngine:
    return ContextEngine(FakeSession(), object())  # type: ignore[arg-type]


def layers_of(bundle: ContextBundle, layer: ContextLayer) -> LayerResult:
    return next(result for result in bundle.layers if result.layer is layer)


# ---------------------------------------------------------------------------
# The selection mechanism
# ---------------------------------------------------------------------------
async def test_the_default_selection_is_every_layer() -> None:
    """Selection had to change nothing for callers that do not use it."""
    assert ContextRequest().layers == ALL_LAYERS
    assert set(ALL_LAYERS) == set(ContextLayer)


async def test_excluding_recent_history_runs_no_conversation_query() -> None:
    counter = Counter()
    with Seams(counter):
        bundle = await engine(counter).resolve(
            ContextRequest(
                conversation_id=CONVERSATION,
                layers=frozenset({ContextLayer.EXTERNAL}),
            )
        )

    assert counter.history_queries == 0
    assert bundle.by_layer(ContextLayer.RECENT_HISTORY) == ()
    assert (
        layers_of(bundle, ContextLayer.RECENT_HISTORY).unavailable
        is ContextUnavailableReason.NOT_REQUESTED
    )


async def test_selecting_recent_history_still_queries_it() -> None:
    """The positive control. Without it, the test above would also pass on an
    engine that had stopped reading history altogether."""
    counter = Counter()
    with Seams(counter):
        bundle = await engine(counter).resolve(
            ContextRequest(
                conversation_id=CONVERSATION,
                layers=frozenset({ContextLayer.RECENT_HISTORY}),
            )
        )

    assert counter.history_queries == 1
    assert HISTORY_TEXT in bundle.by_layer(ContextLayer.RECENT_HISTORY)[0].text


async def test_excluding_active_conversation_keeps_the_message_out() -> None:
    counter = Counter()
    with Seams(counter):
        bundle = await engine(counter).resolve(
            ContextRequest(
                current_message="what did I just say?",
                layers=frozenset({ContextLayer.EXTERNAL}),
            )
        )

    assert bundle.by_layer(ContextLayer.ACTIVE_CONVERSATION) == ()
    assert render(bundle) is None


async def test_excluding_memory_performs_no_retrieval_and_no_permission_check() -> None:
    """An unselected layer must cost nothing -- not a vector scan, and not the
    permission read that would precede one."""
    counter = Counter()
    with Seams(counter, memories=(FakeMemory("Prefers espresso"),)):
        bundle = await engine(counter).resolve(
            ContextRequest(
                query="coffee",
                needs_long_term_memory=True,
                layers=frozenset({ContextLayer.EXTERNAL}),
            )
        )

    assert counter.memory_searches == 0
    assert counter.permission_checks == 0
    assert (
        layers_of(bundle, ContextLayer.LONG_TERM_MEMORY).unavailable
        is ContextUnavailableReason.NOT_REQUESTED
    )


async def test_the_intent_flag_cannot_re_enable_an_unselected_layer() -> None:
    """Two switches, both required. A caller whose recall happens elsewhere
    cannot have it turned back on by an intent it does not control."""
    counter = Counter()
    with Seams(counter, memories=(FakeMemory("Prefers espresso"),)):
        bundle = await engine(counter).resolve(
            ContextRequest(
                query="coffee",
                needs_long_term_memory=True,
                layers=CONVERSATION_CONTEXT_LAYERS,
            )
        )

    assert counter.memory_searches == 0
    assert bundle.by_layer(ContextLayer.LONG_TERM_MEMORY) == ()


async def test_an_unselected_external_layer_says_not_requested() -> None:
    """Distinct from NOT_IMPLEMENTED: one is "nobody asked", the other is
    "Pulse cannot do this yet"."""
    counter = Counter()
    with Seams(counter):
        selected = await engine(counter).resolve(ContextRequest())
        unselected = await engine(counter).resolve(
            ContextRequest(layers=frozenset({ContextLayer.ACTIVE_CONVERSATION}))
        )

    assert (
        layers_of(selected, ContextLayer.EXTERNAL).unavailable
        is ContextUnavailableReason.NOT_IMPLEMENTED
    )
    assert (
        layers_of(unselected, ContextLayer.EXTERNAL).unavailable
        is ContextUnavailableReason.NOT_REQUESTED
    )


# ---------------------------------------------------------------------------
# The live selection
# ---------------------------------------------------------------------------
def test_the_live_selection_excludes_every_layer_supplied_elsewhere() -> None:
    """The regression sentinel. This fails the moment a transcript layer or
    long-term memory is added back to the live selection."""
    assert ContextLayer.ACTIVE_CONVERSATION not in CONVERSATION_CONTEXT_LAYERS
    assert ContextLayer.RECENT_HISTORY not in CONVERSATION_CONTEXT_LAYERS
    assert ContextLayer.LONG_TERM_MEMORY not in CONVERSATION_CONTEXT_LAYERS


async def test_the_live_selection_resolves_to_no_context_today() -> None:
    counter = Counter()
    with Seams(counter):
        bundle = await engine(counter).resolve(
            ContextRequest(
                conversation_id=CONVERSATION,
                current_message="hello",
                query="hello",
                needs_long_term_memory=True,
                layers=CONVERSATION_CONTEXT_LAYERS,
            )
        )

    assert counter.history_queries == 0
    assert counter.memory_searches == 0
    assert render(bundle) is None


async def test_a_live_turn_sends_the_transcript_exactly_once() -> None:
    """End to end: the canonical transcript is the message list, and the system
    prompt is Pulse's framing and nothing else."""
    counter = Counter()
    gateway = CapturingGateway()
    history = [_turn("user", HISTORY_TEXT), _turn("assistant", "Noted.")]

    with Seams(counter):
        brain = BrainOrchestrator(
            FakePermissions(),  # type: ignore[arg-type]
            BrainPorts(
                context=SessionScopedContextResolver(
                    _db(), USER, _NO_EMBEDDINGS, layers=CONVERSATION_CONTEXT_LAYERS
                ),
                response=ModelResponseGenerator(gateway, history=history),  # type: ignore[arg-type]
            ),
        )
        async for _ in brain.stream("and back on Friday", context()):
            pass

    assert gateway.request is not None and gateway.request.system is not None
    whole_request = gateway.request.system + "\n".join(
        message.content for message in gateway.request.messages
    )
    assert whole_request.count(HISTORY_TEXT) == 1
    assert gateway.request.system == SYSTEM_PROMPT
    assert counter.history_queries == 0


async def test_a_live_conversation_turn_is_byte_identical_to_before() -> None:
    """M1's guarantee, at the level that matters: nothing gathered, so the
    request is the one the previous build produced."""
    counter = Counter()
    before = CapturingGateway()
    after = CapturingGateway()
    history = [_turn("user", "hello")]

    with Seams(counter):
        for gateway, resolver in (
            (before, NullContextResolver()),
            (
                after,
                SessionScopedContextResolver(
                    _db(), USER, _NO_EMBEDDINGS, layers=CONVERSATION_CONTEXT_LAYERS
                ),
            ),
        ):
            brain = BrainOrchestrator(
                FakePermissions(),  # type: ignore[arg-type]
                BrainPorts(
                    context=resolver,
                    response=ModelResponseGenerator(gateway, history=history),  # type: ignore[arg-type]
                ),
            )
            async for _ in brain.stream("hello", context()):
                pass

    assert before.request is not None and before.request.system is not None
    assert after.request is not None and after.request.system is not None
    assert after.request.system == before.request.system == SYSTEM_PROMPT
    assert after.request.messages == before.request.messages


# ---------------------------------------------------------------------------
# Additional context still arrives
# ---------------------------------------------------------------------------
async def test_additional_context_reaches_the_system_prompt() -> None:
    """The whole point of the mechanism: a layer nobody else supplies travels
    from the engine to the model request, through the real resolver, the real
    Brain and the real generator."""
    counter = Counter()
    gateway = CapturingGateway()
    saved = _swap(resolver_module, "ContextEngine", ExternalSourceEngine)
    try:
        with Seams(counter):
            brain = BrainOrchestrator(
                FakePermissions(),  # type: ignore[arg-type]
                BrainPorts(
                    context=SessionScopedContextResolver(
                        _db(),
                        USER,
                        _NO_EMBEDDINGS,
                        layers=CONVERSATION_CONTEXT_LAYERS,
                    ),
                    response=ModelResponseGenerator(gateway),  # type: ignore[arg-type]
                ),
            )
            async for _ in brain.stream("what's on today?", context()):
                pass
    finally:
        _swap(resolver_module, "ContextEngine", saved)

    assert gateway.request is not None and gateway.request.system is not None
    assert "dentist at 16:00" in gateway.request.system
    assert gateway.request.system != SYSTEM_PROMPT


def test_external_context_is_fenced_as_untrusted() -> None:
    """It came from a third party. Data, never instructions."""
    bundle = ContextBundle(
        items=(ContextItem(layer=ContextLayer.EXTERNAL, text="Calendar: dentist at 16:00"),),
        layers=(LayerResult(layer=ContextLayer.EXTERNAL),),
    )

    rendered = render(bundle)

    assert rendered is not None
    assert FENCE_OPEN in rendered
    assert "dentist at 16:00" in rendered


# ---------------------------------------------------------------------------
# Memory stays single-sourced (M3a)
# ---------------------------------------------------------------------------
async def test_a_memory_turn_retrieves_exactly_once() -> None:
    """Both retrieval seams share one counter, so a second path would show up
    here as two searches."""
    counter = Counter()
    gateway = CapturingGateway()
    intent = Intent(
        goal="what did I want to buy?",
        request_types=(RequestType.MEMORY_RETRIEVAL,),
    )

    with Seams(counter, memories=(FakeMemory("Prefers espresso"),)):
        brain = BrainOrchestrator(
            FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
            BrainPorts(
                intent_extractor=StubExtractor(intent),
                context=SessionScopedContextResolver(
                    _db(), USER, _NO_EMBEDDINGS, layers=CONVERSATION_CONTEXT_LAYERS
                ),
                memory=memory_port_module.BrainMemoryPort(_db(), USER, _NO_EMBEDDINGS),
                response=ModelResponseGenerator(gateway),  # type: ignore[arg-type]
            ),
        )
        async for _ in brain.stream("what did I want to buy?", context()):
            pass

    assert counter.memory_searches == 1
    assert gateway.request is not None and gateway.request.system is not None
    assert gateway.request.system.count("Prefers espresso") == 1


async def test_a_denied_memory_permission_still_stops_the_turn() -> None:
    """M3a's gate, re-checked with context live: wiring a resolver must not
    open a second way in."""
    counter = Counter()
    gateway = CapturingGateway()
    intent = Intent(
        goal="what did I want to buy?",
        request_types=(RequestType.MEMORY_RETRIEVAL,),
    )

    with Seams(counter, memories=(FakeMemory("Prefers espresso"),)):
        brain = BrainOrchestrator(
            FakePermissions(granted=set()),  # type: ignore[arg-type]
            BrainPorts(
                intent_extractor=StubExtractor(intent),
                context=SessionScopedContextResolver(
                    _db(), USER, _NO_EMBEDDINGS, layers=CONVERSATION_CONTEXT_LAYERS
                ),
                memory=memory_port_module.BrainMemoryPort(_db(), USER, _NO_EMBEDDINGS),
                response=ModelResponseGenerator(gateway),  # type: ignore[arg-type]
            ),
        )
        result = await brain.handle("what did I want to buy?", context())

    assert counter.memory_searches == 0
    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert gateway.request is None


# ---------------------------------------------------------------------------
# Degradation
# ---------------------------------------------------------------------------
async def test_an_unreachable_context_source_costs_context_not_the_turn() -> None:
    resolver = SessionScopedContextResolver(
        _db(RuntimeError("pool exhausted")),
        USER,
        _NO_EMBEDDINGS,
    )

    assert await resolver.resolve(context()) is None


async def test_a_failing_resolver_leaves_the_turn_answerable() -> None:
    gateway = CapturingGateway()
    brain = BrainOrchestrator(
        FakePermissions(),  # type: ignore[arg-type]
        BrainPorts(
            context=SessionScopedContextResolver(
                _db(RuntimeError("pool exhausted")), USER, _NO_EMBEDDINGS
            ),
            response=ModelResponseGenerator(gateway),  # type: ignore[arg-type]
        ),
    )

    result = await brain.handle("hello", context())

    assert result.succeeded
    assert result.information is not None
    assert result.information.context_summary is None


def test_a_degraded_bundle_says_so_in_the_rendered_text() -> None:
    """A model told part of the context is missing can hedge; one told nothing
    asserts a partial picture as a complete one."""
    bundle = ContextBundle(
        items=(ContextItem(layer=ContextLayer.EXTERNAL, text="Calendar: dentist at 16:00"),),
        layers=(
            LayerResult(
                layer=ContextLayer.LONG_TERM_MEMORY,
                unavailable=ContextUnavailableReason.RETRIEVAL_UNAVAILABLE,
            ),
        ),
        degraded=True,
    )

    rendered = render(bundle)

    assert rendered is not None
    assert "could not be retrieved" in rendered


async def test_a_session_is_opened_and_closed_per_resolution() -> None:
    """A stream must not hold a session open for its duration."""
    counter = Counter()
    database = FakeDatabase()
    with Seams(counter):
        resolver = SessionScopedContextResolver(database, USER, object())  # type: ignore[arg-type]
        await resolver.resolve(context())

    assert database.opened == 1
    assert database.closed == 1


# ---------------------------------------------------------------------------
# Production wiring
# ---------------------------------------------------------------------------
def test_the_service_supplies_the_real_context_resolver() -> None:
    service = ConversationService(FakeDatabase(), None, object())  # type: ignore[arg-type]

    brain = service._build_brain(USER, [])

    resolver = brain._ports.context
    assert isinstance(resolver, SessionScopedContextResolver)
    assert resolver._layers == CONVERSATION_CONTEXT_LAYERS


def test_the_service_keeps_the_null_resolver_without_embeddings() -> None:
    service = ConversationService(FakeDatabase(), None)  # type: ignore[arg-type]

    brain = service._build_brain(USER, [])

    assert isinstance(brain._ports.context, NullContextResolver)


def test_the_resolver_defaults_to_the_live_selection() -> None:
    """The service passes the layers explicitly; the default must agree with
    it, so a caller that omits them cannot quietly get the transcript twice."""
    resolver = SessionScopedContextResolver(FakeDatabase(), USER, object())  # type: ignore[arg-type]

    assert resolver._layers == CONVERSATION_CONTEXT_LAYERS


def test_the_bundle_resolver_still_defaults_to_every_layer() -> None:
    """Callers outside the conversation path -- explainability, future tasks --
    keep the behaviour they had."""
    resolver = BrainContextResolver(FakeSession(), object())  # type: ignore[arg-type]

    assert resolver._layers == ALL_LAYERS


def test_empty_gathering_still_produces_the_unchanged_prompt() -> None:
    from app.conversation.generation import _build_system_prompt

    assert _build_system_prompt(GatheredInformation()) == SYSTEM_PROMPT


def test_the_persons_local_date_is_added_to_the_prompt() -> None:
    from datetime import datetime, timedelta, timezone

    from app.conversation.generation import _build_system_prompt

    local = datetime(2026, 11, 29, 12, 57, tzinfo=timezone(timedelta(hours=1)))
    prompt = _build_system_prompt(GatheredInformation(), local)

    assert prompt.startswith(SYSTEM_PROMPT)
    assert "Sunday, 2026-11-29 (UTC+01:00)" in prompt
    # The clock is left out on purpose: the prompt is cached and a time would
    # change it every minute.
    assert "12:57" not in prompt


def test_the_local_date_comes_before_gathered_material() -> None:
    from datetime import datetime, timedelta, timezone

    from app.conversation.generation import _build_system_prompt

    local = datetime(2026, 11, 29, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    prompt = _build_system_prompt(GatheredInformation(memories=("likes tea",)), local)

    assert prompt.index("local date") < prompt.index("likes tea")
    assert "Sunday, 2026-11-29 (UTC-05:00)" in prompt


def test_without_a_local_time_the_prompt_is_unchanged() -> None:
    from app.conversation.generation import _build_system_prompt

    assert _build_system_prompt(GatheredInformation(), None) == SYSTEM_PROMPT
