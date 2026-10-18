"""Normalized streaming event contract.

One event set, defined once here, encoded by two transports: SSE for text
(TASK 08) and WebSocket for voice (TASK 09). Defining it in the Brain rather
than in either transport is what stops the client growing two divergent state
machines -- the events are what the Brain produces, and a transport is only a
way of writing them down.

Event names follow MVP Technical Master Specification §21.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class EventType(StrEnum):
    RESPONSE_STARTED = "response_started"
    TEXT_DELTA = "text_delta"
    AUDIO_STARTED = "audio_started"
    AUDIO_CHUNK = "audio_chunk"
    TOOL_STATUS = "tool_status"
    DEVICE_ACTION = "device_action"
    """A request to the person's device (M12.2). The server does not run it
    and does not claim it worked: the client executes and reports locally."""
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
    return BrainEvent(EventType.RESPONSE_STARTED, trace_id, {"response_mode": response_mode})


def text_delta(trace_id: str, text: str) -> BrainEvent:
    return BrainEvent(EventType.TEXT_DELTA, trace_id, {"text": text})


def audio_started(
    trace_id: str, *, encoding: str, sample_rate_hz: int, channels: int = 1
) -> BrainEvent:
    """Announce spoken audio, and say how to decode it.

    Emitted once, immediately before the audio itself. The bytes do not travel
    in an event: on the voice socket they are binary frames, because base64 in
    JSON would add a third to every packet of a latency-sensitive stream. This
    event is what tells the client how to play what arrives next, and the
    session's return to ``LISTENING`` is what tells it the audio has ended.
    """
    return BrainEvent(
        EventType.AUDIO_STARTED,
        trace_id,
        {
            "encoding": encoding,
            "sample_rate_hz": sample_rate_hz,
            "channels": channels,
        },
    )


def tool_status(trace_id: str, *, tool_id: str, status: str) -> BrainEvent:
    return BrainEvent(EventType.TOOL_STATUS, trace_id, {"tool_id": tool_id, "status": status})


def device_action(
    trace_id: str, *, action: str, requires_confirmation: bool = False, **arguments: str
) -> BrainEvent:
    """Ask the device to do something, e.g. ``open_app`` with ``app``.

    ``requires_confirmation`` (M12.3) marks an action the device must put to
    the person before performing -- a call or a message. It is carried only
    when set, so the M12.2 payload is unchanged.
    """
    payload: dict[str, Any] = {"action": action, **arguments}
    if requires_confirmation:
        payload["requires_confirmation"] = True
    return BrainEvent(EventType.DEVICE_ACTION, trace_id, payload)


def response_completed(
    trace_id: str, *, state: str, missing_permissions: Iterable[str] = ()
) -> BrainEvent:
    """The reply is complete.

    ``missing_permissions`` names the Pulse capabilities the request needed and
    did not have. It is carried only when there are any, so every other
    completion keeps its payload, and a client that does not know the field
    ignores it. The explanation itself still travels as ordinary reply text;
    this is what lets the client offer the way to grant it.
    """
    payload: dict[str, Any] = {"final_state": state}
    missing = sorted(missing_permissions)
    if missing:
        payload["missing_permissions"] = missing
    return BrainEvent(EventType.RESPONSE_COMPLETED, trace_id, payload)


def error(trace_id: str, code: ErrorCode, message: str, **extra: Any) -> BrainEvent:
    """Build an error event.

    ``message`` must already be safe to show a user: no secrets, no provider
    detail, no internal paths. Internal diagnostics belong in the trace.
    """
    return BrainEvent(EventType.ERROR, trace_id, {"code": code.value, "message": message, **extra})


__all__ = [
    "BrainEvent",
    "ErrorCode",
    "EventType",
    "audio_started",
    "device_action",
    "error",
    "response_completed",
    "response_started",
    "text_delta",
    "tool_status",
]
