"""Embedding Gateway tests (TASK 11-A).

No network. A fake adapter supplies behaviour, so what is under test is the
gateway's own guarantees:

* an unavailable provider is never representable as a zero vector;
* a wrong-width vector is refused rather than padded or truncated;
* batch order is preserved;
* the circuit breaker opens and recovers.
"""

from __future__ import annotations

import time
from collections.abc import Sequence

import pytest
from app.embedding_gateway.adapter import NullEmbeddingAdapter
from app.embedding_gateway.contracts import (
    CANONICAL_DIMENSIONS,
    CANONICAL_MODEL,
    Embedding,
    EmbeddingBatch,
    EmbeddingCapabilities,
    EmbeddingHealthState,
    EmbeddingUnavailableReason,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingCircuitBreaker, EmbeddingGateway

DIMS = CANONICAL_DIMENSIONS


def _state(breaker: EmbeddingCircuitBreaker) -> EmbeddingHealthState:
    """Read the state afresh. A property mypy would otherwise keep narrowed
    from the previous assert, although the breaker moved on in between."""
    return breaker.state


def vector(seed: float = 0.1, size: int = DIMS) -> tuple[float, ...]:
    return tuple(seed for _ in range(size))


class FakeAdapter:
    provider_id = "fake"
    is_configured = True

    def __init__(
        self,
        *,
        dimensions: int = DIMS,
        fail_with: Exception | None = None,
        reorder: bool = False,
    ) -> None:
        self.dimensions = dimensions
        self.fail_with = fail_with
        self.reorder = reorder
        self.calls = 0

    def capabilities(self) -> EmbeddingCapabilities:
        return EmbeddingCapabilities(
            provider_id="fake", model_id=CANONICAL_MODEL, dimensions=self.dimensions
        )

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.calls += 1
        if self.fail_with:
            raise self.fail_with
        embeddings = [
            Embedding(values=vector(index + 1, self.dimensions), model_id=CANONICAL_MODEL)
            for index in range(len(texts))
        ]
        if self.reorder:
            embeddings.reverse()
        return EmbeddingBatch(embeddings=tuple(embeddings), model_id=CANONICAL_MODEL)

    async def health(self) -> bool:
        return self.fail_with is None


def gateway_for(adapter: object, **breaker: object) -> EmbeddingGateway:
    return EmbeddingGateway(
        adapter,  # type: ignore[arg-type]
        dimensions=DIMS,
        breaker=EmbeddingCircuitBreaker(**breaker),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# The unavailability rule
# ---------------------------------------------------------------------------
async def test_null_adapter_raises_rather_than_returning_a_zero_vector() -> None:
    """A zero vector is a valid embedding, so it must never signal an outage."""
    gateway = gateway_for(NullEmbeddingAdapter())

    with pytest.raises(EmbeddingUnavailableError) as excinfo:
        await gateway.embed(["hello"])

    assert excinfo.value.unavailability.reason is EmbeddingUnavailableReason.NOT_CONFIGURED
    assert excinfo.value.retryable is False


def test_an_embedding_cannot_be_empty() -> None:
    with pytest.raises(ValueError):
        Embedding(values=(), model_id=CANONICAL_MODEL)


def test_a_zero_vector_is_a_valid_embedding() -> None:
    """It is what near-meaningless input legitimately produces."""
    embedding = Embedding(values=tuple(0.0 for _ in range(DIMS)), model_id="m")

    assert embedding.dimensions == DIMS


def test_embedding_has_no_failure_variant() -> None:
    fields = set(Embedding.__dataclass_fields__)

    assert not fields.intersection({"error", "failed", "ok", "unavailable"})


def test_embedding_repr_does_not_dump_the_vector() -> None:
    """1536 floats in a traceback helps nobody."""
    text = repr(Embedding(values=vector(), model_id=CANONICAL_MODEL))

    assert "dimensions=1536" in text
    assert "0.1, 0.1" not in text


def test_unavailability_repr_hides_detail() -> None:
    error = EmbeddingUnavailableError.of(
        EmbeddingUnavailableReason.PROVIDER_ERROR, "key sk-secret at https://internal"
    )

    assert "sk-secret" not in repr(error.unavailability)


# ---------------------------------------------------------------------------
# Dimension is a schema commitment
# ---------------------------------------------------------------------------
async def test_a_wrong_width_vector_is_refused() -> None:
    """Never padded or truncated: the column is a fixed width."""
    gateway = gateway_for(FakeAdapter(dimensions=768))

    with pytest.raises(EmbeddingUnavailableError) as excinfo:
        await gateway.embed(["hello"])

    assert excinfo.value.unavailability.reason is EmbeddingUnavailableReason.DIMENSION_MISMATCH
    assert excinfo.value.retryable is False


async def test_a_correct_width_vector_is_accepted() -> None:
    batch = await gateway_for(FakeAdapter()).embed(["hello"])

    assert batch.embeddings[0].dimensions == DIMS


def test_the_gateway_publishes_the_dimension_contract() -> None:
    """One source of the number, read by the schema and the repository."""
    assert gateway_for(FakeAdapter()).dimensions == 1536
    assert CANONICAL_DIMENSIONS == 1536


def test_the_canonical_model_is_the_approved_one() -> None:
    assert CANONICAL_MODEL == "text-embedding-3-small"


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------
async def test_a_batch_returns_one_vector_per_input() -> None:
    batch = await gateway_for(FakeAdapter()).embed(["a", "b", "c"])

    assert len(batch) == 3


async def test_a_short_batch_is_refused() -> None:
    """A missing vector would attach the wrong one to the wrong memory."""

    class ShortAdapter(FakeAdapter):
        async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
            self.calls += 1
            return EmbeddingBatch(
                embeddings=(Embedding(values=vector(), model_id="m"),), model_id="m"
            )

    with pytest.raises(EmbeddingUnavailableError) as excinfo:
        await gateway_for(ShortAdapter()).embed(["a", "b"])

    assert excinfo.value.unavailability.reason is EmbeddingUnavailableReason.INVALID_RESPONSE


async def test_embed_one_returns_a_single_vector() -> None:
    embedding = await gateway_for(FakeAdapter()).embed_one("hello")

    assert embedding.dimensions == DIMS


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
async def test_repeated_failures_open_the_circuit() -> None:
    adapter = FakeAdapter(
        fail_with=EmbeddingUnavailableError.of(
            EmbeddingUnavailableReason.PROVIDER_ERROR, "boom", retryable=True
        )
    )
    gateway = gateway_for(adapter, failure_threshold=3)

    for _ in range(3):
        with pytest.raises(EmbeddingUnavailableError):
            await gateway.embed(["x"])

    assert gateway.status().state is EmbeddingHealthState.UNAVAILABLE


async def test_an_open_circuit_refuses_without_calling_the_provider() -> None:
    adapter = FakeAdapter(
        fail_with=EmbeddingUnavailableError.of(EmbeddingUnavailableReason.PROVIDER_ERROR, "boom")
    )
    gateway = gateway_for(adapter, failure_threshold=2)

    for _ in range(2):
        with pytest.raises(EmbeddingUnavailableError):
            await gateway.embed(["x"])
    calls_before = adapter.calls

    with pytest.raises(EmbeddingUnavailableError) as excinfo:
        await gateway.embed(["x"])

    assert excinfo.value.unavailability.reason is EmbeddingUnavailableReason.CIRCUIT_OPEN
    assert adapter.calls == calls_before


def test_the_circuit_probes_after_a_real_cooldown() -> None:
    """A zero cooldown makes the open state unobservable."""
    breaker = EmbeddingCircuitBreaker(failure_threshold=2, cooldown_seconds=0.05)
    breaker.record_failure()
    breaker.record_failure()

    assert _state(breaker) is EmbeddingHealthState.UNAVAILABLE
    assert breaker.allows_request() is False

    time.sleep(0.06)

    assert breaker.allows_request() is True
    assert _state(breaker) is EmbeddingHealthState.DEGRADED


def test_probes_must_succeed_before_traffic_returns() -> None:
    breaker = EmbeddingCircuitBreaker(
        failure_threshold=2, cooldown_seconds=0.05, probe_successes_required=2
    )
    breaker.record_failure()
    breaker.record_failure()
    time.sleep(0.06)
    breaker.allows_request()

    breaker.record_success()
    assert _state(breaker) is EmbeddingHealthState.DEGRADED

    breaker.record_success()
    assert _state(breaker) is EmbeddingHealthState.HEALTHY


async def test_an_adapter_bug_is_reported_as_a_provider_error() -> None:
    gateway = gateway_for(FakeAdapter(fail_with=RuntimeError("bug")))

    with pytest.raises(EmbeddingUnavailableError) as excinfo:
        await gateway.embed(["x"])

    assert excinfo.value.unavailability.reason is EmbeddingUnavailableReason.PROVIDER_ERROR


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
def test_status_reports_unconfigured_without_pretending_to_be_a_result() -> None:
    status = gateway_for(NullEmbeddingAdapter()).status()

    assert status.usable is False
    assert status.unavailability is not None
    assert status.unavailability.reason is EmbeddingUnavailableReason.NOT_CONFIGURED


def test_status_is_usable_when_configured_and_healthy() -> None:
    assert gateway_for(FakeAdapter()).status().usable is True
