"""Embedding gateway errors."""

from __future__ import annotations

from app.embedding_gateway.contracts import (
    EmbeddingUnavailability,
    EmbeddingUnavailableReason,
)


class EmbeddingGatewayError(Exception):
    """Base class."""


class EmbeddingUnavailableError(EmbeddingGatewayError):
    """An embedding could not be produced.

    Raised rather than returning a zero vector. A zero vector is a legitimate
    embedding of near-meaningless input, so the two must never be confusable --
    storing one for the other would put a silently wrong row in the index.
    """

    def __init__(self, unavailability: EmbeddingUnavailability) -> None:
        self.unavailability = unavailability
        super().__init__(f"{unavailability.reason.value}: {unavailability.detail}")

    @property
    def retryable(self) -> bool:
        return self.unavailability.retryable

    @property
    def user_message(self) -> str:
        return self.unavailability.user_message

    @classmethod
    def of(
        cls,
        reason: EmbeddingUnavailableReason,
        detail: str,
        *,
        retryable: bool = False,
        user_message: str | None = None,
    ) -> EmbeddingUnavailableError:
        return cls(
            EmbeddingUnavailability(
                reason=reason,
                detail=detail,
                retryable=retryable,
                **({"user_message": user_message} if user_message else {}),
            )
        )


__all__ = ["EmbeddingGatewayError", "EmbeddingUnavailableError"]
