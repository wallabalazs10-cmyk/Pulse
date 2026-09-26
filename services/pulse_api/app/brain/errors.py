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


class ToolFailed(BrainError):
    """A tool did not complete, or completed without being verified.

    Raised by the tool layer's Brain port, and by the orchestrator when a
    port's ``verify`` reports ``False``. The message is user-safe -- the
    gateway's ``ToolResult.message``, already stripped of exception detail --
    so the orchestrator can relay it as an ``error`` event carrying
    ``TOOL_FAILED`` rather than letting a tool refusal fall through as
    ``INTERNAL_ERROR``.

    ``tool_id`` and ``failed_step`` are structural (a registered id and a
    pipeline step name such as ``"execution"`` or ``"verification"``), not user
    content, so they are safe to log and to assert on.
    """

    code = ErrorCode.TOOL_FAILED

    def __init__(self, message: str, *, tool_id: str, failed_step: str | None = None) -> None:
        super().__init__(message)
        self.tool_id = tool_id
        self.failed_step = failed_step


__all__ = [
    "BrainError",
    "CapabilityUnavailable",
    "ConfirmationRequired",
    "InsufficientConfidence",
    "PermissionRequired",
    "ToolFailed",
]
