"""The adapter interface every embedding provider implements.

Same boundary discipline as the Model Gateway: nothing above this line may
import a provider SDK, name a provider, or handle a provider-shaped payload.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from app.embedding_gateway.contracts import (
    EmbeddingBatch,
    EmbeddingCapabilities,
    EmbeddingUnavailableReason,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError


@runtime_checkable
class EmbeddingAdapter(Protocol):
    """One provider, translated into Pulse's contracts."""

    @property
    def provider_id(self) -> str: ...

    def capabilities(self) -> EmbeddingCapabilities: ...

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch: ...

    async def health(self) -> bool: ...


class NullEmbeddingAdapter:
    """Stands in when no provider is configured.

    Raises on use. It never returns a zero vector or an empty batch: a zero
    vector is a valid embedding, and an empty batch would silently mean "none
    of these memories could be indexed" while looking like success.
    """

    provider_id = "none"

    def __init__(
        self,
        reason: EmbeddingUnavailableReason = EmbeddingUnavailableReason.NOT_CONFIGURED,
        detail: str = "No embedding provider is configured.",
    ) -> None:
        self._reason = reason
        self._detail = detail

    def capabilities(self) -> EmbeddingCapabilities:
        return EmbeddingCapabilities(provider_id="none", model_id="none", dimensions=0)

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        raise EmbeddingUnavailableError.of(self._reason, self._detail, retryable=False)

    async def health(self) -> bool:
        return False


__all__ = ["EmbeddingAdapter", "NullEmbeddingAdapter"]
