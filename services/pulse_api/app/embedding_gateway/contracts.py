"""Provider-neutral embedding contracts.

Mirrors the Model Gateway's shape deliberately: same adapter boundary, same
explicit-unavailability rule, same isolation guarantees. A reader who
understands one understands the other.

**The unavailability rule, in embedding form.** A zero vector is a *valid*
embedding — it is what an all-stopwords input can legitimately produce. So an
unreachable provider must never be represented as a zero vector, an empty list,
or a `None` that a caller might store. Failures raise; readiness is reported
separately.

**Dimension is a schema commitment.** ``memories.embedding`` is ``vector(1536)``
and a future HNSW index is built for that width. A vector of the wrong length is
therefore not a soft mismatch to be padded or truncated — it is a corruption of
the column, and the gateway refuses it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

#: Canonical width. Written here once so the migration, the gateway and the
#: repository all read the same number rather than three copies of it.
CANONICAL_DIMENSIONS: Final = 1536

#: Canonical model. Chosen in the canonicalization report; changing it requires
#: re-embedding every stored memory and rebuilding the index.
CANONICAL_MODEL: Final = "text-embedding-3-small"


class EmbeddingUnavailableReason(StrEnum):
    """Why an embedding could not be produced.

    Separate values because the caller's correct response differs: a missing
    credential will never succeed on retry, a rate limit will, and a dimension
    mismatch means the configuration is wrong rather than the request.
    """

    NOT_CONFIGURED = "NOT_CONFIGURED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    """Too many requests. A retry after a pause can succeed."""

    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"
    """The account has no credit or hit a spend limit. No retry will succeed."""
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    DIMENSION_MISMATCH = "DIMENSION_MISMATCH"
    """The provider returned a vector of the wrong width for the column."""

    INPUT_TOO_LARGE = "INPUT_TOO_LARGE"


@dataclass(frozen=True, slots=True)
class EmbeddingUnavailability:
    """Structured explanation. ``user_message`` is always safe to show."""

    reason: EmbeddingUnavailableReason
    detail: str
    retryable: bool
    user_message: str = "I couldn't index that just now."

    def __repr__(self) -> str:
        # `detail` can carry an endpoint or a model id; a repr reaches logs.
        return (
            f"EmbeddingUnavailability(reason={self.reason.value}, "
            f"retryable={self.retryable})"
        )


@dataclass(frozen=True, slots=True)
class EmbeddingCapabilities:
    """What an adapter can do."""

    provider_id: str
    model_id: str
    dimensions: int
    max_batch_size: int = 1
    max_input_characters: int = 0


@dataclass(frozen=True, slots=True)
class Embedding:
    """One vector.

    Holding one means the call succeeded and the width was checked. There is no
    failed variant, so a caller cannot mistake an outage for a vector.
    """

    values: tuple[float, ...]
    model_id: str

    def __post_init__(self) -> None:
        if not self.values:
            raise ValueError("An embedding cannot be empty.")

    @property
    def dimensions(self) -> int:
        return len(self.values)

    def __repr__(self) -> str:
        # 1536 floats in a traceback helps nobody.
        return f"Embedding(dimensions={self.dimensions}, model={self.model_id!r})"


@dataclass(frozen=True, slots=True)
class EmbeddingBatch:
    """Vectors for a batch, in the order the inputs were given.

    Order is part of the contract: the caller matches vectors back to memories
    positionally, so a provider reordering them would silently attach the wrong
    vector to the wrong memory.
    """

    embeddings: tuple[Embedding, ...]
    model_id: str
    input_tokens: int = 0

    def __len__(self) -> int:
        return len(self.embeddings)


class EmbeddingHealthState(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class EmbeddingGatewayStatus:
    """Readiness, reported without pretending to be a result."""

    model_id: str
    dimensions: int
    state: EmbeddingHealthState
    configured: bool
    unavailability: EmbeddingUnavailability | None = None

    @property
    def usable(self) -> bool:
        return self.configured and self.state is not EmbeddingHealthState.UNAVAILABLE


__all__ = [
    "CANONICAL_DIMENSIONS",
    "CANONICAL_MODEL",
    "Embedding",
    "EmbeddingBatch",
    "EmbeddingCapabilities",
    "EmbeddingGatewayStatus",
    "EmbeddingHealthState",
    "EmbeddingUnavailability",
    "EmbeddingUnavailableReason",
]
