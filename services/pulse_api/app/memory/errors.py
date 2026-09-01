"""Memory errors."""

from __future__ import annotations


class MemoryError_(Exception):
    """Base class."""


class MemoryNotFoundError(MemoryError_):
    """The memory does not exist, or belongs to someone else.

    One error for both. Row level security makes them the same query result and
    they must stay the same answer, or the lookup becomes a way to probe for
    other people's memory ids.
    """


class MemoryPermissionError(MemoryError_):
    """Long-term memory is not permitted.

    Maps to HTTP 403. Carries the permission decision reason so the client can
    tell the user *why* -- never granted, denied, or paused -- rather than
    failing with an unexplained refusal.
    """

    def __init__(self, reason: object, message: str) -> None:
        self.reason = reason
        super().__init__(message)


__all__ = ["MemoryError_", "MemoryNotFoundError", "MemoryPermissionError"]
