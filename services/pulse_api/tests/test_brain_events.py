"""Streaming event contract tests (TASK 06).

One event set, defined in the Brain, encoded by two transports later. These
assert the contract itself so TASK 08 (SSE) and TASK 09 (WebSocket) have a
fixed target rather than each inventing one.
"""

from __future__ import annotations

import pytest
from app.brain.events import (
    BrainEvent,
    ErrorCode,
    EventType,
    error,
    response_completed,
    response_started,
    text_delta,
    tool_status,
)

TRACE = "11111111-1111-4111-8111-111111111111"


def test_the_contract_is_exactly_the_specified_event_set() -> None:
    """Master §21. Drift here breaks both transports and the client."""
    assert {event.value for event in EventType} == {
        "response_started",
        "text_delta",
        "audio_started",
        "audio_chunk",
        "tool_status",
        "device_action",  # M12.2: a request to the phone, not a server tool
        "response_completed",
        "error",
    }


def test_error_codes_match_the_specified_set() -> None:
    """Master §20."""
    assert {code.value for code in ErrorCode} == {
        "AUTHENTICATION_ERROR",
        "AUTHORIZATION_ERROR",
        "VALIDATION_ERROR",
        "RATE_LIMITED",
        "PROVIDER_UNAVAILABLE",
        "TIMEOUT",
        "TOOL_FAILED",
        "PERMISSION_REQUIRED",
        "INSUFFICIENT_CONFIDENCE",
        "SYNC_CONFLICT",
        "INTERNAL_ERROR",
    }


@pytest.mark.parametrize(
    "event",
    [
        response_started(TRACE, response_mode="TEXT"),
        text_delta(TRACE, "hello"),
        tool_status(TRACE, tool_id="search", status="running"),
        response_completed(TRACE, state="COMPLETE"),
        error(TRACE, ErrorCode.TIMEOUT, "took too long"),
    ],
)
def test_every_event_carries_the_trace_id(event: BrainEvent) -> None:
    """Correlation is what lets a stream be matched to its decision trace."""
    assert event.trace_id == TRACE


def test_a_completion_names_the_missing_permissions_only_when_there_are_any() -> None:
    plain = response_completed(TRACE, state="COMPLETE")
    refused = response_completed(
        TRACE, state="COMPLETE", missing_permissions=["MICROPHONE", "CONTACTS"]
    )

    assert "missing_permissions" not in plain.payload
    assert refused.payload["missing_permissions"] == ["CONTACTS", "MICROPHONE"]
    assert refused.payload["final_state"] == "COMPLETE"


def test_only_completion_and_error_are_terminal() -> None:
    assert response_completed(TRACE, state="COMPLETE").is_terminal() is True
    assert error(TRACE, ErrorCode.TIMEOUT, "x").is_terminal() is True
    assert text_delta(TRACE, "hello").is_terminal() is False
    assert response_started(TRACE, response_mode="VOICE").is_terminal() is False


def test_an_error_event_carries_a_machine_code_and_a_human_message() -> None:
    event = error(TRACE, ErrorCode.PERMISSION_REQUIRED, "I need permission first.")

    assert event.payload["code"] == "PERMISSION_REQUIRED"
    assert event.payload["message"] == "I need permission first."


def test_error_events_accept_extra_context() -> None:
    event = error(TRACE, ErrorCode.PERMISSION_REQUIRED, "need permission", capability="MICROPHONE")

    assert event.payload["capability"] == "MICROPHONE"


def test_events_are_immutable() -> None:
    """A transport must not be able to rewrite an event on its way out."""
    event = text_delta(TRACE, "hello")

    with pytest.raises(AttributeError):  # dataclasses.FrozenInstanceError
        event.type = EventType.ERROR  # type: ignore[misc]
