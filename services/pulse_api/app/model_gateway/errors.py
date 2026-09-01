"""Model gateway errors.

Every failure carries an :class:`Unavailability`, so a caller always knows the
reason and whether retrying could help. There is no bare "model error" that
could be mistaken for an empty answer.
"""

from __future__ import annotations

from app.brain.events import ErrorCode
from app.model_gateway.contracts import Unavailability, UnavailableReason


class ModelGatewayError(Exception):
    """Base class."""


class ModelUnavailableError(ModelGatewayError):
    """A model could not be reached or used.

    Raised rather than returning an empty response, because the two must never
    be confusable: an empty response is an answer, this is the absence of one.
    """

    def __init__(self, unavailability: Unavailability) -> None:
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
        """Map onto the Brain's error contract (Master §20)."""
        return _ERROR_CODES.get(
            self.unavailability.reason, ErrorCode.PROVIDER_UNAVAILABLE
        )

    @classmethod
    def of(
        cls,
        reason: UnavailableReason,
        detail: str,
        *,
        retryable: bool = False,
        user_message: str | None = None,
    ) -> ModelUnavailableError:
        return cls(
            Unavailability(
                reason=reason,
                detail=detail,
                retryable=retryable,
                **({"user_message": user_message} if user_message else {}),
            )
        )


_ERROR_CODES = {
    UnavailableReason.TIMEOUT: ErrorCode.TIMEOUT,
    UnavailableReason.RATE_LIMITED: ErrorCode.RATE_LIMITED,
    UnavailableReason.CAPABILITY_UNSUPPORTED: ErrorCode.PROVIDER_UNAVAILABLE,
    UnavailableReason.NOT_CONFIGURED: ErrorCode.PROVIDER_UNAVAILABLE,
    UnavailableReason.NOT_IMPLEMENTED: ErrorCode.PROVIDER_UNAVAILABLE,
    UnavailableReason.CIRCUIT_OPEN: ErrorCode.PROVIDER_UNAVAILABLE,
    UnavailableReason.PROVIDER_ERROR: ErrorCode.PROVIDER_UNAVAILABLE,
    UnavailableReason.INVALID_RESPONSE: ErrorCode.PROVIDER_UNAVAILABLE,
}


__all__ = ["ModelGatewayError", "ModelUnavailableError"]
