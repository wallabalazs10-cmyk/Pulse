"""The Embedding Gateway.

What Memory talks to. It owns the circuit breaker and the dimension contract;
the adapter owns the wire format.

**Why a breaker here as well.** Embedding is not on the conversational latency
path, but it is on the *memory write* path: without one, a provider outage
turns every save into a slow timeout, and a user watching a spinner while their
memory silently fails to index is worse served than one told immediately.

The breaker is deliberately a small local implementation rather than an import
from the Model Gateway. Sharing it would drag ``model_gateway`` types into
embedding contracts and couple two gateways that should be independently
replaceable. Extracting a shared reliability helper is worth doing once a third
gateway needs one -- not before.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.common.config import Settings
from app.embedding_gateway.adapter import EmbeddingAdapter, NullEmbeddingAdapter
from app.embedding_gateway.contracts import (
    Embedding,
    EmbeddingBatch,
    EmbeddingGatewayStatus,
    EmbeddingHealthState,
    EmbeddingUnavailability,
    EmbeddingUnavailableReason,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError

DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_COOLDOWN_SECONDS = 30.0
DEFAULT_PROBE_SUCCESSES = 2


@dataclass(slots=True)
class EmbeddingCircuitBreaker:
    """Opens after repeated failures and probes after a cooldown."""

    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS
    probe_successes_required: int = DEFAULT_PROBE_SUCCESSES

    _state: EmbeddingHealthState = field(
        default=EmbeddingHealthState.HEALTHY, init=False
    )
    _failures: int = field(default=0, init=False)
    _probes: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)

    @property
    def state(self) -> EmbeddingHealthState:
        if self._state is EmbeddingHealthState.UNAVAILABLE and self._cooldown_elapsed():
            self._state = EmbeddingHealthState.DEGRADED
            self._probes = 0
        return self._state

    def allows_request(self) -> bool:
        return self.state is not EmbeddingHealthState.UNAVAILABLE

    def record_success(self) -> None:
        self._failures = 0
        if self._state is EmbeddingHealthState.DEGRADED:
            self._probes += 1
            if self._probes >= self.probe_successes_required:
                self._reset()
            return
        self._state = EmbeddingHealthState.HEALTHY

    def record_failure(self) -> None:
        self._failures += 1
        self._probes = 0
        if self._failures >= self.failure_threshold:
            self._state = EmbeddingHealthState.UNAVAILABLE
            self._opened_at = time.monotonic()

    def _reset(self) -> None:
        self._state = EmbeddingHealthState.HEALTHY
        self._failures = 0
        self._probes = 0
        self._opened_at = None

    def _cooldown_elapsed(self) -> bool:
        if self._opened_at is None:
            return True
        return (time.monotonic() - self._opened_at) >= self.cooldown_seconds


class EmbeddingGateway:
    """Provider-agnostic entry point for embedding."""

    __slots__ = ("_adapter", "_breaker", "_dimensions")

    def __init__(
        self,
        adapter: EmbeddingAdapter,
        *,
        dimensions: int,
        breaker: EmbeddingCircuitBreaker | None = None,
    ) -> None:
        self._adapter = adapter
        self._dimensions = dimensions
        self._breaker = breaker or EmbeddingCircuitBreaker()

    # ------------------------------------------------------------------
    @property
    def dimensions(self) -> int:
        """The width the schema expects. One source, read by everyone."""
        return self._dimensions

    def status(self) -> EmbeddingGatewayStatus:
        capabilities = self._adapter.capabilities()
        configured = bool(getattr(self._adapter, "is_configured", False))
        state = self._breaker.state

        unavailability: EmbeddingUnavailability | None = None
        if not configured:
            unavailability = EmbeddingUnavailability(
                reason=EmbeddingUnavailableReason.NOT_CONFIGURED,
                detail="Embedding provider is not configured.",
                retryable=False,
            )
        elif state is EmbeddingHealthState.UNAVAILABLE:
            unavailability = EmbeddingUnavailability(
                reason=EmbeddingUnavailableReason.CIRCUIT_OPEN,
                detail="Circuit is open after repeated failures.",
                retryable=True,
            )

        return EmbeddingGatewayStatus(
            model_id=capabilities.model_id,
            dimensions=capabilities.dimensions,
            state=state,
            configured=configured,
            unavailability=unavailability,
        )

    # ------------------------------------------------------------------
    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        """Embed a batch. Raises on any failure; never returns zero vectors."""
        self._guard()
        try:
            batch = await self._adapter.embed(texts)
        except EmbeddingUnavailableError:
            self._breaker.record_failure()
            raise
        except Exception as exc:
            self._breaker.record_failure()
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.PROVIDER_ERROR,
                f"Adapter raised {type(exc).__name__}.",
                retryable=True,
            ) from exc

        self._verify(batch, expected=len(texts))
        self._breaker.record_success()
        return batch

    async def embed_one(self, text: str) -> Embedding:
        """Embed a single text."""
        return (await self.embed([text])).embeddings[0]

    def _verify(self, batch: EmbeddingBatch, *, expected: int) -> None:
        """Re-check the contract at the gateway boundary.

        The adapter already checks width, but this is the last point before a
        vector reaches the database. A wrong-width vector is a corrupted column
        rather than a bad row, so it is worth checking twice.
        """
        if len(batch) != expected:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.INVALID_RESPONSE,
                f"Expected {expected} embeddings, received {len(batch)}.",
                retryable=True,
            )
        for embedding in batch.embeddings:
            if embedding.dimensions != self._dimensions:
                raise EmbeddingUnavailableError.of(
                    EmbeddingUnavailableReason.DIMENSION_MISMATCH,
                    f"Vector width {embedding.dimensions} does not match the "
                    f"configured {self._dimensions}.",
                    retryable=False,
                )

    def _guard(self) -> None:
        if not self._breaker.allows_request():
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.CIRCUIT_OPEN,
                "Circuit is open after repeated provider failures.",
                retryable=True,
            )


def build_embedding_gateway(settings: Settings) -> EmbeddingGateway:
    """Construct the gateway from configuration.

    The only place an embedding provider is chosen by name. An unconfigured or
    unknown provider yields the null adapter, which raises on every call.
    """
    provider = settings.embedding_provider.strip().lower()

    adapter: EmbeddingAdapter
    if provider == "openai":
        from app.embedding_gateway.providers.openai_embeddings import (
            OpenAIEmbeddingAdapter,
        )

        candidate = OpenAIEmbeddingAdapter(settings)
        adapter = candidate if candidate.is_configured else NullEmbeddingAdapter()
    else:
        adapter = NullEmbeddingAdapter(
            EmbeddingUnavailableReason.NOT_CONFIGURED,
            f"Unknown embedding provider: {provider or '(unset)'}",
        )

    return EmbeddingGateway(adapter, dimensions=int(settings.embedding_dimensions))


__all__ = [
    "EmbeddingCircuitBreaker",
    "EmbeddingGateway",
    "build_embedding_gateway",
]
