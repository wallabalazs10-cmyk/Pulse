"""Request correlation.

The acceptance criterion is that **one request can be traced across the Brain,
model and tool layers**. Those layers do not share a call signature, and
threading an id through every function that might one day log would couple
unrelated modules to observability.

A context variable carries it instead. It is set once per request and read
wherever a log record is written, so a tool executor three layers down emits the
same ``request_id`` as the HTTP handler without knowing one exists.

``contextvars`` rather than a thread-local: the service is async, and a
thread-local would leak between concurrently-running requests on one thread --
which is the normal case here, not an edge case.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import UUID, uuid4

_request_id: ContextVar[str | None] = ContextVar("pulse_request_id", default=None)
_trace_id: ContextVar[str | None] = ContextVar("pulse_trace_id", default=None)
_user_id: ContextVar[str | None] = ContextVar("pulse_user_id", default=None)


@dataclass(frozen=True, slots=True)
class CorrelationTokens:
    """Handles for restoring the previous context."""

    request: Token[str | None]
    trace: Token[str | None]
    user: Token[str | None]


def bind(
    *,
    request_id: str | UUID | None = None,
    trace_id: str | UUID | None = None,
    user_id: str | UUID | None = None,
) -> CorrelationTokens:
    """Attach correlation ids to the current context.

    A missing ``request_id`` is generated rather than left empty: an
    uncorrelated log line is nearly useless, and the cost of a UUID is nothing.
    """
    return CorrelationTokens(
        request=_request_id.set(str(request_id) if request_id else str(uuid4())),
        trace=_trace_id.set(str(trace_id) if trace_id else None),
        user=_user_id.set(str(user_id) if user_id else None),
    )


def release(tokens: CorrelationTokens) -> None:
    """Restore the previous context.

    Reset rather than cleared, so a nested bind -- a background task inside a
    request, say -- does not wipe the outer request's ids when it finishes.
    """
    _request_id.reset(tokens.request)
    _trace_id.reset(tokens.trace)
    _user_id.reset(tokens.user)


def current() -> dict[str, str]:
    """The correlation ids for the current context, omitting any unset.

    ``user_id`` is an opaque identifier, not personal content: it says *which*
    account, never anything about them. It is included because a support
    question is almost always "what happened for this user", and without it
    every investigation starts by guessing.
    """
    fields: dict[str, str] = {}
    request = _request_id.get()
    trace = _trace_id.get()
    user = _user_id.get()
    if request:
        fields["request_id"] = request
    if trace:
        fields["trace_id"] = trace
    if user:
        fields["user_id"] = user
    return fields


def current_request_id() -> str | None:
    return _request_id.get()


__all__ = [
    "CorrelationTokens",
    "bind",
    "current",
    "current_request_id",
    "release",
]
