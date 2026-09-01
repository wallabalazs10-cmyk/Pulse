"""The source adapter interface.

Blueprint §16.1: ``search``, ``fetch``, ``validate``, ``metadata``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.knowledge.contracts import (
    KnowledgeDomain,
    KnowledgeQuery,
    KnowledgeResponse,
    KnowledgeResult,
    KnowledgeUnavailableReason,
    SourceCapabilities,
)
from app.knowledge.errors import KnowledgeUnavailableError


@runtime_checkable
class KnowledgeSource(Protocol):
    """One live-information provider, behind Pulse's contracts."""

    @property
    def source_id(self) -> str: ...

    def metadata(self) -> SourceCapabilities: ...

    async def search(self, query: KnowledgeQuery) -> KnowledgeResponse: ...

    async def fetch(self, resource: str) -> KnowledgeResult: ...

    def validate(self, result: KnowledgeResult, query: KnowledgeQuery) -> bool: ...

    async def health(self) -> bool: ...


class NullKnowledgeSource:
    """Stands in when no provider is configured.

    Raises on use. It never returns an empty response, because an empty
    response is a valid answer -- "I searched and found nothing" -- and an
    unconfigured provider has searched nothing at all.
    """

    source_id = "none"

    def __init__(
        self,
        reason: KnowledgeUnavailableReason = KnowledgeUnavailableReason.NOT_CONFIGURED,
        detail: str = "No knowledge provider is configured.",
    ) -> None:
        self._reason = reason
        self._detail = detail

    def metadata(self) -> SourceCapabilities:
        return SourceCapabilities(
            source_id="none", domains=frozenset(), supports_freshness=frozenset()
        )

    def _fail(self) -> KnowledgeUnavailableError:
        return KnowledgeUnavailableError.of(self._reason, self._detail, retryable=False)

    async def search(self, query: KnowledgeQuery) -> KnowledgeResponse:
        raise self._fail()

    async def fetch(self, resource: str) -> KnowledgeResult:
        raise self._fail()

    def validate(self, result: KnowledgeResult, query: KnowledgeQuery) -> bool:
        return False

    async def health(self) -> bool:
        return False


__all__ = ["KnowledgeSource", "NullKnowledgeSource"]
