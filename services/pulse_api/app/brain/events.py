"""Normalized streaming event contract.

One event set, defined once here, encoded by two transports: SSE for text
(TASK 08) and WebSocket for voice (TASK 09). Defining it in the Brain rather
than in either transport is what stops the client growing two divergent state
machines -- the events are what the Brain produces, and a transport is only a
way of writing them down.

Event names follow MVP Technical Master Specification §21.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class EventType(StrEnum):
    RESPONSE_STARTED = "response_started"
    TEXT_DELTA = "text_delta"
    AUDIO_STARTED = "audio_started"
    AUDIO_CHUNK = "audio_chunk"
    TOOL_STATUS = "tool_status"
    RESPONSE_COMPLETED = "response_completed"
    ERROR = "error"


class ErrorCode(StrEnum):
    """Master §20. Machine-readable, paired with a safe human message."""

    AUTHENTICATION_ERROR = "AUTHENTICATION_ERROR"
    AUTHORIZATION_ERROR = "AUTHORIZATION_ERROR"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    TOOL_FAILED = "TOOL_FAILED"
    PERMISSION_REQUIRED = "PERMISSION_REQUIRED"
    INSUFFICIENT_CONFIDENCE = "INSUFFICIENT_CONFIDENCE"
    SYNC_CONFLICT = "SYNC_CONFLICT"
    INTERNAL_ERROR = "INTERNAL_ERROR"


@dataclass(frozen=True, slots=True)
class BrainEvent:
    """One streamed event.

    Every event carries ``trace_id`` so a stream can be correlated with the
    decision trace and the logs it produced.
    """

    type: EventType
    trace_id: str
    payload: dict[str, Any] = field(default_factory=dict)

    def is_terminal(self) -> bool:
        return self.type in (EventType.RESPONSE_COMPLETED, EventType.ERROR)


def response_started(trace_id: str, *, response_mode: str) -> BrainEvent:
    return BrainEvent(
        EventType.RESPONSE_STARTED, trace_id, {"response_mode": response_mode}
    )


def text_delta(trace_id: str, text: str) -> BrainEvent:
    return BrainEvent(EventType.TEXT_DELTA, trace_id, {"text": text})


def tool_status(trace_id: str, *, tool_id: str, status: str) -> BrainEvent:
    return BrainEvent(
        EventType.TOOL_STATUS, trace_id, {"tool_id": tool_id, "status": status}
    )


def response_completed(trace_id: str, *, state: str) -> BrainEvent:
    return BrainEvent(EventType.RESPONSE_COMPLETED, trace_id, {"final_state": state})


def error(trace_id: str, code: ErrorCode, message: str, **extra: Any) -> BrainEvent:
    """Build an error event.

    ``message`` must already be safe to show a user: no secrets, no provider
    detail, no internal paths. Internal diagnostics belong in the trace.
    """
    return BrainEvent(
        EventType.ERROR, trace_id, {"code": code.value, "message": message, **extra}
    )


__all__ = [
    "BrainEvent",
    "ErrorCode",
    "EventType",
    "error",
    "response_completed",
    "response_started",
    "text_delta",
    "tool_status",
]
