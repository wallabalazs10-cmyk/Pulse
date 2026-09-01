"""Brain errors."""

from __future__ import annotations

from app.brain.events import ErrorCode


class BrainError(Exception):
    """Base class. Carries a machine-readable code and a user-safe message."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR

    def __init__(self, message: str) -> None:
        self.user_message = message
        super().__init__(message)


class CapabilityUnavailable(BrainError):
    """A required capability has no implementation in this build."""

    code = ErrorCode.PROVIDER_UNAVAILABLE


class PermissionRequired(BrainError):
    """A required Pulse permission is not granted."""

    code = ErrorCode.PERMISSION_REQUIRED


class InsufficientConfidence(BrainError):
    """Confidence too low to act. Brain v0.1 §8: refuse rather than fabricate."""

    code = ErrorCode.INSUFFICIENT_CONFIDENCE


class ConfirmationRequired(BrainError):
    """A high-risk or irreversible action needs explicit user confirmation."""

    code = ErrorCode.VALIDATION_ERROR


__all__ = [
    "BrainError",
    "CapabilityUnavailable",
    "ConfirmationRequired",
    "InsufficientConfidence",
    "PermissionRequired",
]
