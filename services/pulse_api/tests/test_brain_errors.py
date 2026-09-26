"""Brain errors: each expected failure carries the code the orchestrator reports.

The orchestrator catches ``BrainError`` and yields ``error(exc.code,
exc.user_message)``. Anything that is not a ``BrainError`` falls through to
``INTERNAL_ERROR``, so a failure class that should be named must be one.
"""

from __future__ import annotations

from app.brain.errors import (
    BrainError,
    CapabilityUnavailable,
    ConfirmationRequired,
    InsufficientConfidence,
    PermissionRequired,
    ToolFailed,
)
from app.brain.events import ErrorCode


def test_tool_failed_is_a_brain_error_carrying_tool_failed() -> None:
    failed = ToolFailed("That didn't work.", tool_id="memory.save", failed_step="execution")

    assert isinstance(failed, BrainError)
    assert failed.code is ErrorCode.TOOL_FAILED
    assert failed.user_message == "That didn't work."
    assert str(failed) == "That didn't work."
    assert failed.tool_id == "memory.save"
    assert failed.failed_step == "execution"


def test_tool_failed_step_is_optional() -> None:
    assert ToolFailed("No.", tool_id="memory.save").failed_step is None


def test_every_named_failure_has_its_own_code() -> None:
    """No two expected failures may collapse into the same code, and none may
    report the catch-all ``INTERNAL_ERROR`` that means "unexpected"."""
    named = (CapabilityUnavailable, PermissionRequired, InsufficientConfidence, ToolFailed)
    codes = [cls.code for cls in named]

    assert len(set(codes)) == len(codes)
    assert ErrorCode.INTERNAL_ERROR not in codes
    assert ConfirmationRequired.code is ErrorCode.VALIDATION_ERROR
    assert BrainError.code is ErrorCode.INTERNAL_ERROR
