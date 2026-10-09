"""The adapter interface every provider implements.

Blueprint §12.1. Provider APIs are isolated behind this boundary: nothing above
it may import a provider SDK, mention a provider name, or handle a
provider-shaped payload.

Brain v0.4 §33 is the rule that shapes the signatures -- an unsupported
capability is *reported*, never silently degraded into different behaviour. So
``structured_output`` on a model that cannot do it raises
``CAPABILITY_UNSUPPORTED`` rather than returning free text and hoping.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol, runtime_checkable

from app.model_gateway.contracts import (
    ModelCapabilities,
    ModelChunk,
    ModelRequest,
    ModelResponse,
    UnavailableReason,
)
from app.model_gateway.errors import ModelUnavailableError


@runtime_checkable
class ModelAdapter(Protocol):
    """One provider, translated into Pulse's contracts."""

    @property
    def provider_id(self) -> str: ...

    def capabilities(self) -> ModelCapabilities: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelChunk]: ...

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]: ...

    async def tool_call(
        self, request: ModelRequest, tools: list[dict[str, Any]]
    ) -> ModelResponse: ...

    async def health(self) -> bool: ...


class NullModelAdapter:
    """Stands in when no provider is configured.

    Every method raises. It never returns an empty :class:`ModelResponse`,
    because that would be indistinguishable from a model that genuinely had
    nothing to say -- the exact confusion the unavailability rule exists to
    prevent.
    """

    provider_id = "none"

    def __init__(
        self,
        reason: UnavailableReason = UnavailableReason.NOT_CONFIGURED,
        detail: str = "No model provider is configured.",
    ) -> None:
        self._reason = reason
        self._detail = detail

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(model_id="none")

    def _fail(self) -> ModelUnavailableError:
        return ModelUnavailableError.of(self._reason, self._detail, retryable=False)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise self._fail()

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelChunk]:
        raise self._fail()
        yield  # type: ignore[unreachable]  # pragma: no cover - makes this an async generator

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        raise self._fail()

    async def tool_call(self, request: ModelRequest, tools: list[dict[str, Any]]) -> ModelResponse:
        raise self._fail()

    async def health(self) -> bool:
        return False


__all__ = ["ModelAdapter", "NullModelAdapter"]
