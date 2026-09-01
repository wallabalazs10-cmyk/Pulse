"""Knowledge errors."""

from __future__ import annotations

from app.brain.events import ErrorCode
from app.knowledge.contracts import (
    KnowledgeUnavailability,
    KnowledgeUnavailableReason,
)


class KnowledgeError(Exception):
    """Base class."""


class KnowledgeUnavailableError(KnowledgeError):
    """Live information could not be retrieved.

    Raised rather than returning an empty response. Master §13 requires
    freshness-sensitive requests to use live data; quietly returning nothing
    would let the Brain answer from static model knowledge, which is the exact
    failure the Knowledge layer exists to prevent.
    """

    def __init__(self, unavailability: KnowledgeUnavailability) -> None:
        self.unavailability = unavailability
        super().__init__(f"{unavailability.reason.value}: {unavailability.detail}")

    @property
    def retryable(self) -> bool:
        return self.unavailability.retryable

    @property
    def user_message(self) -> str:
        return self.unavailability.user_message

    @property
    def brain_error_code(self) -> ErrorCode:
        if self.unavailability.reason is KnowledgeUnavailableReason.TIMEOUT:
            return ErrorCode.TIMEOUT
        if self.unavailability.reason is KnowledgeUnavailableReason.RATE_LIMITED:
            return ErrorCode.RATE_LIMITED
        return ErrorCode.PROVIDER_UNAVAILABLE

    @classmethod
    def of(
        cls,
        reason: KnowledgeUnavailableReason,
        detail: str,
        *,
        retryable: bool = False,
        user_message: str | None = None,
    ) -> KnowledgeUnavailableError:
        return cls(
            KnowledgeUnavailability(
                reason=reason,
                detail=detail,
                retryable=retryable,
                **({"user_message": user_message} if user_message else {}),
            )
        )


__all__ = ["KnowledgeError", "KnowledgeUnavailableError"]
