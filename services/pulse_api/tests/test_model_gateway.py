"""Model Gateway tests (TASK 07).

No network. A fake adapter supplies behaviour, so the gateway's own guarantees
are what is under test:

* an unavailable provider is never representable as an empty success;
* hard constraints are checked before a call is attempted;
* the circuit breaker opens, refuses fast, and recovers through probes;
* streams normalize into the Brain event contract;
* a broken stream never emits response_completed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator

import pytest
from app.brain.events import ErrorCode, EventType
from app.model_gateway.adapter import NullModelAdapter
from app.model_gateway.contracts import (
    ChunkType,
    FinishReason,
    GatewayStatus,
    HealthState,
    Message,
    Modality,
    ModelCapabilities,
    ModelChunk,
    ModelRequest,
    ModelResponse,
    UnavailableReason,
    Usage,
)
from app.model_gateway.errors import ModelUnavailableError
from app.model_gateway.gateway import ModelGateway
from app.model_gateway.health import CircuitBreaker
from app.model_gateway.router import ModelRouter, check_constraints

TRACE = "11111111-1111-4111-8111-111111111111"


def _state(breaker: CircuitBreaker) -> HealthState:
    """Read the state afresh. A property mypy would otherwise keep narrowed
    from the previous assert, although the breaker moved on in between."""
    return breaker.state


def request(**kwargs: object) -> ModelRequest:
    return ModelRequest(
        messages=(Message(role="user", content="hello"),),
        **kwargs,  # type: ignore[arg-type]
    )


class FakeAdapter:
    """Adapter with programmable behaviour."""

    provider_id = "fake"
    is_configured = True

    def __init__(
        self,
        *,
        text: str = "hi",
        chunks: tuple[ModelChunk, ...] | None = None,
        fail_with: Exception | None = None,
        capabilities: ModelCapabilities | None = None,
    ) -> None:
        self.text = text
        self.chunks = chunks
        self.fail_with = fail_with
        self.calls = 0
        self._capabilities = capabilities or ModelCapabilities(
            model_id="fake-1",
            modalities=frozenset({Modality.TEXT}),
            max_context_tokens=1000,
            supports_streaming=True,
            supports_structured_output=True,
            supports_tool_calls=True,
        )

    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def generate(self, req: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.fail_with:
            raise self.fail_with
        return ModelResponse(
            text=self.text,
            model_id="fake-1",
            finish_reason=FinishReason.COMPLETE,
            usage=Usage(input_tokens=3, output_tokens=2),
        )

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelChunk]:
        self.calls += 1
        if self.fail_with:
            raise self.fail_with
        for chunk in self.chunks or (
            ModelChunk(type=ChunkType.TEXT_DELTA, text="he"),
            ModelChunk(type=ChunkType.TEXT_DELTA, text="llo"),
            ModelChunk(type=ChunkType.FINISH, finish_reason=FinishReason.COMPLETE),
        ):
            yield chunk

    async def health(self) -> bool:
        return self.fail_with is None


def gateway_for(adapter: object, **breaker: object) -> ModelGateway:
    return ModelGateway(
        ModelRouter(adapter),  # type: ignore[arg-type]
        CircuitBreaker(**breaker),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# The unavailability rule
# ---------------------------------------------------------------------------
async def test_null_adapter_raises_rather_than_returning_empty() -> None:
    """The rule: unavailable must never look like an empty answer."""
    gateway = gateway_for(NullModelAdapter())

    with pytest.raises(ModelUnavailableError) as excinfo:
        await gateway.generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.NOT_CONFIGURED
    assert excinfo.value.retryable is False


async def test_null_adapter_stream_raises_too() -> None:
    gateway = gateway_for(NullModelAdapter())

    with pytest.raises(ModelUnavailableError):
        async for _ in gateway.stream(request()):
            pass


def test_an_empty_response_is_a_valid_result_not_an_outage() -> None:
    """Empty text is an answer. It must stay distinguishable from failure."""
    response = ModelResponse(text="", model_id="fake-1", finish_reason=FinishReason.COMPLETE)

    assert response.is_empty is True
    assert isinstance(response, ModelResponse)


def test_model_response_has_no_failure_variant() -> None:
    """Structural guard: you cannot build a ModelResponse meaning 'unavailable'."""
    fields = set(ModelResponse.__dataclass_fields__)

    assert not fields.intersection({"error", "failed", "unavailable", "ok", "success"})


def test_every_unavailable_reason_states_retryability() -> None:
    error = ModelUnavailableError.of(UnavailableReason.TIMEOUT, "timed out", retryable=True)

    assert error.retryable is True
    assert error.brain_error_code is ErrorCode.TIMEOUT


def test_unavailability_repr_hides_detail() -> None:
    """Detail can carry endpoints and request ids; repr goes into logs."""
    error = ModelUnavailableError.of(
        UnavailableReason.PROVIDER_ERROR, "key sk-secret at https://internal"
    )

    assert "sk-secret" not in repr(error.unavailability)


# ---------------------------------------------------------------------------
# Hard constraints
# ---------------------------------------------------------------------------
def test_missing_modality_is_a_constraint_violation() -> None:
    capabilities = ModelCapabilities(model_id="text-only", modalities=frozenset({Modality.TEXT}))

    violations = check_constraints(
        request(required_modalities=frozenset({Modality.VISION})), capabilities
    )

    assert [v.constraint for v in violations] == ["modality"]


def test_context_overflow_is_a_constraint_violation() -> None:
    capabilities = ModelCapabilities(model_id="small", max_context_tokens=100)

    violations = check_constraints(request(estimated_context_tokens=500), capabilities)

    assert [v.constraint for v in violations] == ["context"]


def test_all_violations_are_reported_not_just_the_first() -> None:
    capabilities = ModelCapabilities(model_id="basic", max_context_tokens=10)

    violations = check_constraints(
        request(
            required_modalities=frozenset({Modality.VISION}),
            estimated_context_tokens=500,
            requires_tool_calls=True,
        ),
        capabilities,
    )

    assert {v.constraint for v in violations} == {"modality", "context", "tool_calls"}


async def test_an_unservable_request_is_refused_before_calling() -> None:
    """Attempting it would produce a confidently wrong answer."""
    adapter = FakeAdapter(
        capabilities=ModelCapabilities(model_id="text-only", modalities=frozenset({Modality.TEXT}))
    )
    gateway = gateway_for(adapter)

    with pytest.raises(ModelUnavailableError) as excinfo:
        await gateway.generate(request(required_modalities=frozenset({Modality.VISION})))

    assert excinfo.value.unavailability.reason is UnavailableReason.CAPABILITY_UNSUPPORTED
    assert adapter.calls == 0


async def test_a_servable_request_reaches_the_adapter() -> None:
    adapter = FakeAdapter()
    gateway = gateway_for(adapter)

    response = await gateway.generate(request())

    assert response.text == "hi"
    assert adapter.calls == 1


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
async def test_repeated_failures_open_the_circuit() -> None:
    adapter = FakeAdapter(
        fail_with=ModelUnavailableError.of(UnavailableReason.PROVIDER_ERROR, "boom", retryable=True)
    )
    gateway = gateway_for(adapter, failure_threshold=3)

    for _ in range(3):
        with pytest.raises(ModelUnavailableError):
            await gateway.generate(request())

    assert gateway.status().state is HealthState.UNAVAILABLE


async def test_an_open_circuit_refuses_without_calling_the_provider() -> None:
    """Refused fast: a user told immediately beats one waiting out a timeout."""
    adapter = FakeAdapter(
        fail_with=ModelUnavailableError.of(UnavailableReason.PROVIDER_ERROR, "boom")
    )
    gateway = gateway_for(adapter, failure_threshold=2)

    for _ in range(2):
        with pytest.raises(ModelUnavailableError):
            await gateway.generate(request())
    calls_before = adapter.calls

    with pytest.raises(ModelUnavailableError) as excinfo:
        await gateway.generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.CIRCUIT_OPEN
    assert adapter.calls == calls_before


async def test_success_resets_the_failure_count() -> None:
    adapter = FakeAdapter(
        fail_with=ModelUnavailableError.of(UnavailableReason.PROVIDER_ERROR, "boom")
    )
    gateway = gateway_for(adapter, failure_threshold=3)

    with pytest.raises(ModelUnavailableError):
        await gateway.generate(request())

    adapter.fail_with = None
    await gateway.generate(request())

    assert gateway.status().state is not HealthState.UNAVAILABLE


def test_the_circuit_probes_after_the_cooldown() -> None:
    """A real cooldown, not zero.

    With ``cooldown_seconds=0.0`` the breaker moves to probing on the very next
    state read, so the open state would be unobservable and the test would
    assert nothing.
    """
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=0.05)
    breaker.record_failure()
    breaker.record_failure()

    assert _state(breaker) is HealthState.UNAVAILABLE
    assert breaker.allows_request() is False

    time.sleep(0.06)

    assert breaker.allows_request() is True
    assert _state(breaker) is HealthState.DEGRADED


def test_probes_must_succeed_before_traffic_returns() -> None:
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=0.05, probe_successes_required=2)
    breaker.record_failure()
    breaker.record_failure()
    time.sleep(0.06)
    assert breaker.allows_request() is True

    breaker.record_success()
    assert _state(breaker) is HealthState.DEGRADED

    breaker.record_success()
    assert _state(breaker) is HealthState.HEALTHY


def test_a_failed_probe_reopens_the_circuit() -> None:
    """A provider that is still broken must not take the full load again."""
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=0.05)
    breaker.record_failure()
    breaker.record_failure()
    time.sleep(0.06)
    assert breaker.allows_request() is True

    breaker.record_failure()
    breaker.record_failure()

    # Reopened, and the cooldown clock restarted -- so it is observably open.
    assert _state(breaker) is HealthState.UNAVAILABLE


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
def test_status_reports_unconfigured_without_pretending_to_be_a_result() -> None:
    status = gateway_for(NullModelAdapter()).status()

    assert isinstance(status, GatewayStatus)
    assert status.usable is False
    assert status.unavailability is not None
    assert status.unavailability.reason is UnavailableReason.NOT_CONFIGURED


def test_status_is_usable_when_configured_and_healthy() -> None:
    assert gateway_for(FakeAdapter()).status().usable is True


def test_health_snapshot_carries_no_secrets() -> None:
    snapshot = gateway_for(FakeAdapter()).health_snapshot()

    assert set(snapshot) == {
        "provider",
        "state",
        "consecutive_failures",
        "failure_ratio",
        "total_calls",
    }


# ---------------------------------------------------------------------------
# Normalization into Brain events
# ---------------------------------------------------------------------------
async def test_a_stream_becomes_brain_events() -> None:
    gateway = gateway_for(FakeAdapter())

    events = [event async for event in gateway.stream_events(request(), TRACE)]

    assert [event.type for event in events] == [
        EventType.RESPONSE_STARTED,
        EventType.TEXT_DELTA,
        EventType.TEXT_DELTA,
        EventType.RESPONSE_COMPLETED,
    ]
    assert all(event.trace_id == TRACE for event in events)


async def test_text_deltas_preserve_the_content() -> None:
    gateway = gateway_for(FakeAdapter())

    events = [event async for event in gateway.stream_events(request(), TRACE)]
    text = "".join(event.payload["text"] for event in events if event.type is EventType.TEXT_DELTA)

    assert text == "hello"


async def test_a_broken_stream_emits_error_and_never_completion() -> None:
    """A client must not be able to mistake a broken stream for a finished one."""
    adapter = FakeAdapter(
        fail_with=ModelUnavailableError.of(UnavailableReason.TIMEOUT, "timed out", retryable=True)
    )
    gateway = gateway_for(adapter)

    events = [event async for event in gateway.stream_events(request(), TRACE)]

    assert EventType.RESPONSE_COMPLETED not in [event.type for event in events]
    assert events[-1].type is EventType.ERROR
    assert events[-1].payload["code"] == ErrorCode.TIMEOUT.value


class _Records(logging.Handler):
    """Collects what the service logger writes, whatever else is configured."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def _logged_unavailable(adapter: FakeAdapter) -> list[logging.LogRecord]:
    logger = logging.getLogger("pulse-api")
    handler = _Records()
    logger.addHandler(handler)
    try:
        _ = [event async for event in gateway_for(adapter).stream_events(request(), TRACE)]
    finally:
        logger.removeHandler(handler)
    return [r for r in handler.records if r.getMessage() == "model.unavailable"]


async def test_a_failed_stream_is_logged_with_provider_and_reason() -> None:
    """The streaming path must not be the one failure the log cannot see."""
    adapter = FakeAdapter(
        fail_with=ModelUnavailableError.of(UnavailableReason.TIMEOUT, "timed out", retryable=True)
    )

    records = await _logged_unavailable(adapter)

    assert len(records) == 1
    assert records[0].provider == "fake"  # type: ignore[attr-defined]
    assert records[0].reason == UnavailableReason.TIMEOUT.value  # type: ignore[attr-defined]
    assert records[0].retryable is True  # type: ignore[attr-defined]


async def test_an_adapter_exception_mid_stream_is_logged_as_a_provider_error() -> None:
    records = await _logged_unavailable(FakeAdapter(fail_with=RuntimeError("boom")))

    assert len(records) == 1
    assert records[0].reason == UnavailableReason.PROVIDER_ERROR.value  # type: ignore[attr-defined]
    # The adapter's own message never reaches the log line.
    assert "boom" not in records[0].getMessage()


async def test_error_events_carry_a_safe_message() -> None:
    adapter = FakeAdapter(
        fail_with=ModelUnavailableError.of(
            UnavailableReason.PROVIDER_ERROR,
            "api key sk-ant-secret rejected by https://internal.host",
        )
    )
    gateway = gateway_for(adapter)

    events = [event async for event in gateway.stream_events(request(), TRACE)]
    message = events[-1].payload["message"]

    assert "sk-ant-secret" not in message
    assert "internal.host" not in message


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------
def test_a_request_needs_at_least_one_message() -> None:
    with pytest.raises(ValueError):
        ModelRequest(messages=())


def test_max_tokens_must_be_positive() -> None:
    with pytest.raises(ValueError):
        ModelRequest(messages=(Message(role="user", content="x"),), max_tokens=0)


# ---------------------------------------------------------------------------
# Structured output (M2)
# ---------------------------------------------------------------------------
class StructuredAdapter(FakeAdapter):
    """Adapter whose structured_output is programmable."""

    def __init__(
        self,
        *,
        document: dict[str, object] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        super().__init__()
        self.document = document or {"request_types": ["CONVERSATION"]}
        self.structured_failure = fail_with
        self.structured_calls = 0
        self.seen_schema: dict[str, object] | None = None

    async def structured_output(
        self, req: ModelRequest, schema: dict[str, object]
    ) -> dict[str, object]:
        self.structured_calls += 1
        self.seen_schema = schema
        if self.structured_failure is not None:
            raise self.structured_failure
        return self.document


async def test_structured_output_returns_the_providers_document() -> None:
    adapter = StructuredAdapter(document={"request_types": ["INFORMATION"]})
    gateway = gateway_for(adapter)

    document = await gateway.structured_output(
        request(requires_structured_output=True), {"type": "object"}
    )

    assert document == {"request_types": ["INFORMATION"]}
    assert adapter.structured_calls == 1
    assert adapter.seen_schema == {"type": "object"}


async def test_structured_output_raises_rather_than_returning_empty() -> None:
    """The unavailability rule holds here too: an outage must never look like
    a model that returned nothing."""
    gateway = gateway_for(NullModelAdapter(UnavailableReason.NOT_CONFIGURED, "no key"))

    with pytest.raises(ModelUnavailableError):
        await gateway.structured_output(request(), {"type": "object"})


async def test_structured_output_is_refused_while_the_circuit_is_open() -> None:
    adapter = StructuredAdapter(
        fail_with=ModelUnavailableError.of(
            UnavailableReason.PROVIDER_ERROR, "boom", retryable=False
        )
    )
    gateway = gateway_for(adapter, failure_threshold=1)

    with pytest.raises(ModelUnavailableError):
        await gateway.structured_output(request(), {"type": "object"})

    before = adapter.structured_calls
    with pytest.raises(ModelUnavailableError) as refused:
        await gateway.structured_output(request(), {"type": "object"})

    assert refused.value.unavailability.reason is UnavailableReason.CIRCUIT_OPEN
    assert adapter.structured_calls == before


async def test_an_adapter_exception_becomes_a_provider_error() -> None:
    adapter = StructuredAdapter(fail_with=RuntimeError("adapter bug"))
    gateway = gateway_for(adapter)

    with pytest.raises(ModelUnavailableError) as raised:
        await gateway.structured_output(request(), {"type": "object"})

    assert raised.value.unavailability.reason is UnavailableReason.PROVIDER_ERROR
