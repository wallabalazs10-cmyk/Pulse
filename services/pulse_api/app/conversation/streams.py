"""Active stream registry.

Master §21: "The server must be able to terminate a stream when the user
interrupts or cancels." A client that simply disconnects is handled by the ASGI
server cancelling the generator, but an explicit cancel -- the user tapping
stop while the connection stays open, which is the normal case for voice --
needs somewhere to send the signal.

Scope, stated plainly: this registry is **per process**. With more than one
replica and no session affinity, a cancel can land on an instance that does not
hold the stream. That is a known limitation of the current deployment shape,
recorded in the verification debt rather than papered over with a broadcast
mechanism nobody has asked for yet.
"""

from __future__ import annotations

import asyncio
from uuid import UUID


class StreamRegistry:
    """Tracks in-flight streams so they can be cancelled by request id.

    Keyed by ``(user_id, request_id)``. Including the user is not redundant:
    without it, knowing a request id would be enough to cancel a stranger's
    stream.
    """

    __slots__ = ("_streams",)

    def __init__(self) -> None:
        self._streams: dict[tuple[UUID, UUID], asyncio.Event] = {}

    def register(self, user_id: UUID, request_id: UUID) -> asyncio.Event:
        event = asyncio.Event()
        self._streams[(user_id, request_id)] = event
        return event

    def release(self, user_id: UUID, request_id: UUID) -> None:
        self._streams.pop((user_id, request_id), None)

    def cancel(self, user_id: UUID, request_id: UUID) -> bool:
        """Signal a stream to stop. Returns whether one was found.

        A miss is reported as a miss rather than a success: telling a client
        the stream stopped when it did not is the same class of untruth as
        reporting a failed action as complete.
        """
        event = self._streams.get((user_id, request_id))
        if event is None:
            return False
        event.set()
        return True

    def is_cancelled(self, user_id: UUID, request_id: UUID) -> bool:
        event = self._streams.get((user_id, request_id))
        return event is not None and event.is_set()

    @property
    def active_count(self) -> int:
        return len(self._streams)


__all__ = ["StreamRegistry"]
