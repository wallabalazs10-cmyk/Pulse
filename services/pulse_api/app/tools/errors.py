"""Tool gateway errors."""

from __future__ import annotations

from app.tools.contracts import ToolOutcome


class ToolError(Exception):
    """Base class. Carries the outcome it maps to and a user-safe message."""

    outcome: ToolOutcome = ToolOutcome.EXECUTION_FAILED
    step: str = "execution"

    def __init__(self, message: str) -> None:
        self.user_message = message
        super().__init__(message)


class ToolNotFoundError(ToolError):
    """The model named a tool that is not registered.

    The acceptance criterion for TASK 18. Generated text naming a plausible
    tool must reach nothing at all.
    """

    outcome = ToolOutcome.NOT_FOUND
    step = "resolution"


class ToolValidationError(ToolError):
    """Arguments did not match the declared schema."""

    outcome = ToolOutcome.VALIDATION_FAILED
    step = "validation"


class ToolPermissionError(ToolError):
    """A required capability is not granted."""

    outcome = ToolOutcome.PERMISSION_DENIED
    step = "permission"


class ConfirmationRequiredError(ToolError):
    """A high-risk or irreversible tool was invoked without confirmation."""

    outcome = ToolOutcome.CONFIRMATION_REQUIRED
    step = "confirmation"


class ToolExecutionError(ToolError):
    """The tool ran and failed."""

    outcome = ToolOutcome.EXECUTION_FAILED
    step = "execution"


class ToolVerificationError(ToolError):
    """It ran, but the result could not be confirmed."""

    outcome = ToolOutcome.VERIFICATION_FAILED
    step = "verification"


__all__ = [
    "ConfirmationRequiredError",
    "ToolError",
    "ToolExecutionError",
    "ToolNotFoundError",
    "ToolPermissionError",
    "ToolValidationError",
    "ToolVerificationError",
]
